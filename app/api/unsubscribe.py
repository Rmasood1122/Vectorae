"""Unsubscribe endpoint — CAN-SPAM one-click, no login.

Two behaviours, chosen by the system setting `unsubscribe_confirm_page_enabled`:

OFF (the default). GET (the footer link) and POST (RFC 8058) both suppress at
once and hard-stop every sequence for that lead.

ON. GET changes nothing: mail scanners open every link, and they were
unsubscribing people who never asked. It shows a page whose button is pressed
and held, which posts to /confirm (app/services/unsubscribe_page.py); so do its
ordinary button, for people who cannot hold one, and its plain form, for a
browser without JavaScript. An RFC 8058 POST from a mail app is still honoured at
once, with no confirmation.

Either way the opt-out is committed BEFORE anything about it is recorded, no
opt-out is ever rate limited, and invalid or tampered tokens are rejected
safely with no information leak. A link that a mail program damaged is repaired
when it can be, and a database that does not answer is asked once more before
the reader is told, in words, that nothing has changed yet.
"""

import json
import logging
import re
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TypeVar
from urllib.parse import parse_qs, unquote_plus

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.base import get_db
from app.db.models import (
    EnrollmentStatus,
    Lead,
    Message,
    Outcome,
    OutcomeEvent,
    SequenceEnrollment,
    SuppressionEntry,
    UnsubscribeEvent,
)
from app.services import sequence_engine as engine
from app.services import system_settings
from app.services import unsubscribe_events as events
from app.services import unsubscribe_page as page

logger = logging.getLogger(__name__)

router = APIRouter(tags=["unsubscribe"])

_CONFIRM_HTML = """<!doctype html>
<html><head><title>Unsubscribed</title></head>
<body style="font-family: sans-serif; max-width: 480px; margin: 80px auto;">
<h2>You're unsubscribed.</h2>
<p>You will not receive any further emails from this sender. This took
effect immediately.</p>
</body></html>"""

_INVALID_HTML = """<!doctype html>
<html><head><title>Invalid link</title></head>
<body style="font-family: sans-serif; max-width: 480px; margin: 80px auto;">
<h2>This unsubscribe link is not valid.</h2>
<p>The link may be incomplete. If you keep receiving unwanted email,
reply with "unsubscribe" and you will be removed immediately.</p>
</body></html>"""

_UNAVAILABLE_HTML = """<!doctype html>
<html><head><title>Please try again</title></head>
<body style="font-family: sans-serif; max-width: 480px; margin: 80px auto;">
<h2>You have not been unsubscribed yet.</h2>
<p>We could not save your request just now. Please open this link again in a few
minutes, or reply with "unsubscribe" to the email and you will be removed.</p>
</body></html>"""
_UNAVAILABLE_MESSAGE = ("We could not save your request just now, so nothing has changed. Please "
                        "wait a minute and try again, or reply to the email with the word "
                        '"unsubscribe".')
#: Seconds. A mail app's one-click POST may be sent again by the mail service.
_RETRY_AFTER = {"Retry-After": "60"}

_T = TypeVar("_T")

# What mail programs do to a link: quoted-printable that was never decoded
# ("=3D", and "=" at the end of a line), and the punctuation or bracket that
# followed it in the text. A changed letter or a missing end cannot be repaired.
_SOFT_BREAK = re.compile(r"=?\s+")
_UP_TO_THE_END = re.compile(r".*[\w=-]", re.ASCII | re.DOTALL)


def _read_link(token: str) -> tuple[str, uuid.UUID, str | None]:
    """(token as it was sent, lead id, address). ValueError when it is no link
    of ours, also after undoing what mail programs do to one. Undoing it can
    never open a link that was not sealed by us: the seal is checked again."""
    if len(token) > page.MAX_TOKEN:
        raise ValueError("longer than any link of ours")
    link = _UP_TO_THE_END.match(_SOFT_BREAK.sub("", token))
    repaired = link.group().replace("=3D", "=") if link else ""
    body = repaired.replace("=", "")
    for candidate in dict.fromkeys((token, repaired, body + "=" * (-len(body) % 4))):
        try:
            return candidate, *engine.parse_unsubscribe_payload(candidate)
        except Exception:  # noqa: BLE001 -- whatever is wrong with it, it is not a link
            continue
    raise ValueError("not an unsubscribe link")


class _Unavailable(Exception):
    """The database failed twice."""


def _with_database(db: Session, act: Callable[[], _T]) -> _T:
    """Run `act`, and once more when the database fails: a connection that a
    restart closed is replaced by the pool, so the second try has a live one.
    Every `act` here may run twice; an opt-out already saved is saved once.
    Logs the kind of failure only, because its text can quote the reader."""
    for attempt in (1, 2):
        try:
            return act()
        except SQLAlchemyError as exc:
            logger.error("unsubscribe: database error on attempt %d: %s", attempt,
                         type(exc).__name__)
            try:
                db.rollback()
            except SQLAlchemyError as undo:
                logger.error("unsubscribe: rollback failed: %s", type(undo).__name__)
    raise _Unavailable


def _page_or_sorry(db: Session, act: Callable[[], HTMLResponse]) -> HTMLResponse:
    try:
        return _with_database(db, act)
    except _Unavailable:
        return HTMLResponse(_UNAVAILABLE_HTML, status_code=503,
                            headers={**_RETRY_AFTER, "Cache-Control": "no-store"})


_ERASED = "unsubscribed via link after the sender's records were erased"
_CHANGED = "unsubscribed via link sent to this address, which the lead record has since changed"


def _suppress_address(db: Session, email: str, detail: str = _ERASED) -> bool:
    """Honour an unsubscribe whose lead record no longer holds the address --
    the lead was GDPR-erased, its address was changed after the email went out,
    or the sending account was deleted. CAN-SPAM
    (15 U.S.C. 7704(a)(4)) and CASL require the request to be honoured; the
    address travels in the (encrypted) token for exactly this case. Global
    suppression + a consent-ledger event with no lead and no account. False when
    the address was suppressed already."""
    from app.services import consent  # noqa: PLC0415
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415

    address = email.strip().lower()
    new = not is_suppressed(db, email=address) and consent.insert_suppression(
        db, SuppressionEntry.email, address, reason="unsubscribed_link")
    consent.record(db, lead=None, kind=consent.SUPPRESSED, channel=consent.EMAIL,
                   source="unsubscribe_link", identifier=address, detail=detail, commit=False)
    db.commit()
    from app.services import email_network  # noqa: PLC0415

    email_network.purge_address(db, address)    # never raises
    return new


def _unsubscribe(db: Session, lead: Lead) -> None:
    """Honour a link for this lead. The first time is one UNSUBSCRIBED outcome;
    every later one is still applied to the whole person (a lead that came back
    into a sequence is stopped again) and is not a second opt-out."""
    from app.services import consent, email_network  # noqa: PLC0415

    if db.execute(select(Outcome.id).where(
            Outcome.lead_id == lead.id, Outcome.event == OutcomeEvent.UNSUBSCRIBED)
            .limit(1)).first() is None:
        engine.unsubscribe_lead(db, lead, source="link")
        return
    consent.suppress_everywhere(db, lead, source="link", reason="unsubscribed_link",
                                detail="unsubscribed via link again")
    for enrollment in db.execute(select(SequenceEnrollment).where(
            SequenceEnrollment.lead_id == lead.id,
            SequenceEnrollment.status != EnrollmentStatus.STOPPED)).scalars().all():
        engine.stop_enrollment(db, enrollment, reason="unsubscribed")
    db.commit()
    email_network.purge_address(db, lead.email)    # never raises


def _opt_out(db: Session, lead_id: uuid.UUID, email: str | None, token: str, *,
             verdict: str, method: str, reasons: list[str] | None = None,
             agent_family: str | None = None) -> None:
    """Honour one opt-out, commit it, then record who made it."""
    lead = db.get(Lead, lead_id)
    new = True
    if lead is not None and lead.email:
        current = lead.email.strip().lower()
        _unsubscribe(db, lead)
        if email and email.strip().lower() != current:
            # The person who asked is the one at the address that got the email.
            _suppress_address(db, email, _CHANGED)
    elif email:
        # The lead is gone (account deleted) or a GDPR tombstone: the address
        # in the token is the only copy left -- suppress it.
        new = _suppress_address(db, email)
    elif lead is not None:
        _unsubscribe(db, lead)
    else:
        # A token minted before the address was carried, whose lead is gone.
        # Nothing can be recorded; the account that sent it no longer exists and
        # can send nothing more through Vectorae.
        return
    if new:
        _record(db, lead, token, verdict=verdict, method=method, reasons=reasons,
                agent_family=agent_family)


#: The same thing happening to the same lead again within this time is one event.
_REPEAT_WINDOW = timedelta(hours=1)


def _record(db: Session, lead: Lead | None, token: str, *, verdict: str, method: str,
            reasons: list[str] | None = None, agent_family: str | None = None) -> None:
    """Record the event once per lead and window, so a program that repeats
    itself cannot fill the table. Only the RECORD is limited: the opt-out was
    committed before this. Never raises."""
    try:
        message_id = None
        if lead is not None:
            since = datetime.now(timezone.utc) - _REPEAT_WINDOW
            if db.execute(select(UnsubscribeEvent.id).where(
                    UnsubscribeEvent.lead_id == lead.id, UnsubscribeEvent.verdict == verdict,
                    UnsubscribeEvent.method == method,
                    UnsubscribeEvent.created_at > since).limit(1)).first() is not None:
                return
            message_id = db.execute(select(Message.id).where(
                Message.lead_id == lead.id, Message.unsubscribe_token == token)
                .limit(1)).scalar()
        events.record(db, lead=lead, message_id=message_id, verdict=verdict, method=method,
                      reasons=reasons or (), agent_family=agent_family, commit=True)
    except Exception as exc:  # noqa: BLE001 -- the opt-out stands whatever happens here
        db.rollback()
        logger.error("unsubscribe event not recorded: %s", type(exc).__name__)


def _record_blocked(db: Session, lead_id: uuid.UUID, token: str, *, method: str,
                    reasons: list[str], agent_family: str | None) -> None:
    """A refused attempt. With no lead there is nobody to show it to, and no way
    to tell a repeat, so nothing is stored."""
    lead = db.get(Lead, lead_id)
    if lead is not None:
        _record(db, lead, token, verdict=events.AUTOMATION_BLOCKED, method=method,
                reasons=reasons, agent_family=agent_family)


#: Far more than a one-click body or the page's report needs.
_MAX_BODY = 16 * 1024


async def _raw_body(request: Request) -> bytes:
    """The start of the body, read by hand so that a malformed one can never
    turn an opt-out into a validation error."""
    body = b""
    try:
        async for chunk in request.stream():
            body += chunk
            if len(body) >= _MAX_BODY:
                break
    except Exception:  # noqa: BLE001 -- the client hung up; decide on what arrived
        pass
    return body[:_MAX_BODY]


def _names_the_field(line: str) -> bool:
    return 'name="list-unsubscribe' in line or "name=list-unsubscribe" in line


def _is_one_click(body: bytes) -> bool:
    """RFC 8058 section 3.2: List-Unsubscribe=One-Click, form-encoded or
    multipart. Read whatever the content type says, because reading it
    generously only ever honours an opt-out."""
    text = body.decode("latin-1").lower()
    if "list-unsubscribe=one-click" in unquote_plus(text):
        return True
    # Multipart: the part that names the field, a blank line, then its value.
    in_headers = in_value = False
    for line in text.splitlines():
        if in_value and line.strip():
            if line.lstrip().startswith("one-click"):
                return True
            in_value = False
        if _names_the_field(line):
            in_headers = True
        elif in_headers and not line:
            in_headers, in_value = False, True
    return False


def _agent(request: Request) -> tuple[str | None, str | None]:
    # Cut to a length no real browser reaches: these are matched with patterns.
    agent, hints = request.headers.get("user-agent"), request.headers.get("sec-ch-ua")
    return agent and agent[:1000], hints and hints[:1000]


def _page_on(db: Session) -> bool:
    return bool(system_settings.get(db, "unsubscribe_confirm_page_enabled"))


def _hold_page(token: str, status_code: int = 200, *, action: str | None = None,
               message: str = "") -> HTMLResponse:
    nonce = page.new_nonce()
    return HTMLResponse(page.render(page.make_challenge(token), nonce, message=message,
                                    action=action or f"{token}/confirm"),
                        status_code=status_code, headers=page.headers(nonce))


@router.get("/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe_get(token: str, request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    """The footer link. With the page on, this NEVER unsubscribes."""
    try:
        token, lead_id, email = _read_link(token)
    except ValueError:
        return HTMLResponse(_INVALID_HTML, status_code=400)
    family = page.agent_family(*_agent(request))

    def act() -> HTMLResponse:
        if _page_on(db):
            events.record(db, lead=db.get(Lead, lead_id), verdict=events.PAGE_VIEWED,
                          method=events.PAGE, agent_family=family, commit=True)
            return _hold_page(token)
        _opt_out(db, lead_id, email, token, verdict=events.UNVERIFIED,
                 method=events.LEGACY_LINK, agent_family=family)
        return HTMLResponse(_CONFIRM_HTML, status_code=200)

    return _page_or_sorry(db, act)


@router.head("/unsubscribe/{token}", include_in_schema=False)
def unsubscribe_head(token: str) -> HTMLResponse:
    """A link checker asking whether the link works. It does, and asking changes
    nothing, whatever the setting: only GET, POST and the page unsubscribe."""
    try:
        token, _, _ = _read_link(token)
    except ValueError:
        return HTMLResponse(_INVALID_HTML, status_code=400)
    return _hold_page(token)


@router.post("/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe_post(token: str, request: Request, body: bytes = Depends(_raw_body),
                     db: Session = Depends(get_db)) -> HTMLResponse:
    """RFC 8058 one-click target (mail clients POST here)."""
    try:
        token, lead_id, email = _read_link(token)
    except ValueError:
        return HTMLResponse(_INVALID_HTML, status_code=400)
    family = page.agent_family(*_agent(request))

    def act() -> HTMLResponse:
        if _is_one_click(body):
            # Whatever sent it: this is the mail app's own button, and RFC 8058
            # allows no further question.
            _opt_out(db, lead_id, email, token, verdict=events.MAIL_APP,
                     method=events.ONE_CLICK, agent_family=family)
        elif _page_on(db):
            # Not a mail app's one-click. 400, so no caller reads it as done, with
            # the button for a person who somehow got here.
            _record_blocked(db, lead_id, token, method=events.ONE_CLICK,
                            reasons=["one_click_body_missing"], agent_family=family)
            return _hold_page(token, status_code=400)
        else:
            _opt_out(db, lead_id, email, token, verdict=events.UNVERIFIED,
                     method=events.LEGACY_LINK, agent_family=family)
        return HTMLResponse(_CONFIRM_HTML, status_code=200)

    return _page_or_sorry(db, act)


def _report(body: bytes) -> dict:
    try:
        report = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    return report if isinstance(report, dict) else {}


def _form_challenge(body: bytes) -> str | None:
    values = parse_qs(body.decode("latin-1"), max_num_fields=20).get("challenge")
    return values[0] if values else None


@router.post("/unsubscribe/{token}/confirm")
def unsubscribe_confirm(token: str, request: Request, body: bytes = Depends(_raw_body),
                        db: Session = Depends(get_db)) -> Response:
    """The page's own answer: the held button, the ordinary one, or (as a form,
    answered with a page) the one shown without JavaScript. Works whatever the
    setting says, so a page opened before it was switched off can be finished."""
    form = request.headers.get("content-type", "").lower().startswith(
        "application/x-www-form-urlencoded")
    no_store = {"Cache-Control": "no-store"}
    try:
        token, lead_id, email = _read_link(token)
    except ValueError:
        if form:
            return HTMLResponse(_INVALID_HTML, status_code=400, headers=no_store)
        return JSONResponse({"unsubscribed": False, "message": page.INVALID_MESSAGE},
                            status_code=400, headers=no_store)
    try:
        return _with_database(
            db, lambda: _answer_confirm(db, request, body, token, lead_id, email, form=form))
    except _Unavailable:
        if form:
            return HTMLResponse(_UNAVAILABLE_HTML, status_code=503,
                                headers={**_RETRY_AFTER, **no_store})
        return JSONResponse({"unsubscribed": False, "message": _UNAVAILABLE_MESSAGE},
                            status_code=503, headers={**_RETRY_AFTER, **no_store})


def _answer_confirm(db: Session, request: Request, body: bytes, token: str, lead_id: uuid.UUID,
                    email: str | None, *, form: bool) -> Response:
    """Decide one confirmation, honour it, and answer as a page or as JSON."""
    no_store = {"Cache-Control": "no-store"}
    if form:
        how = page.NO_SCRIPT
        try:
            report = {"challenge": _form_challenge(body)}
        except ValueError:                      # more fields than any form of ours
            report = {}
    else:
        report = _report(body)
        how = page.CLICK if report.get("how") == page.CLICK else page.HOLD
    state, age_ms = page.read_challenge(report.get("challenge"), token)
    user_agent, hints = _agent(request)
    verdict, reasons = page.classify(report, challenge_state=state, age_ms=age_ms,
                                     user_agent=user_agent, client_hints=hints, how=how)
    family = page.agent_family(user_agent, hints)
    if verdict == events.AUTOMATION_BLOCKED:
        _record_blocked(db, lead_id, token, method=events.PAGE, reasons=reasons,
                        agent_family=family)
        message = page.refusal(state, how)
        if form:
            # 400, so no caller reads it as done. This page is already at
            # .../confirm, so its form posts to the same address.
            return _hold_page(token, 400, action="confirm", message=message)
        answer = {"unsubscribed": False, "message": message}
        if state != page.OK:
            # Expired, or sealed under a key that has since been changed: with a
            # new one the open tab can finish.
            answer["challenge"] = page.make_challenge(token)
        return JSONResponse(answer, headers=no_store)
    _opt_out(db, lead_id, email, token, verdict=verdict, method=events.PAGE, reasons=reasons,
             agent_family=family)
    if form:
        nonce = page.new_nonce()
        return HTMLResponse(page.render_done(nonce), headers=page.headers(nonce))
    return JSONResponse({"unsubscribed": True}, headers=no_store)
