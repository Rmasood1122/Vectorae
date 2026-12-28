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
safely with no information leak.
"""

import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote_plus

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import get_db
from app.db.models import Lead, Message, SuppressionEntry, UnsubscribeEvent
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
    new = not is_suppressed(db, email=address)
    if new:
        db.add(SuppressionEntry(email=address, reason="unsubscribed_link"))
    consent.record(db, lead=None, kind=consent.SUPPRESSED, channel=consent.EMAIL,
                   source="unsubscribe_link", identifier=address, detail=detail, commit=False)
    db.commit()
    from app.services import email_network  # noqa: PLC0415

    email_network.purge_address(db, address)    # never raises
    return new


def _opt_out(db: Session, lead_id: uuid.UUID, email: str | None, token: str, *,
             verdict: str, method: str, reasons: list[str] | None = None,
             agent_family: str | None = None) -> None:
    """Honour one opt-out, commit it, then record who made it."""
    lead = db.get(Lead, lead_id)
    new = True
    if lead is not None and lead.email:
        current = lead.email.strip().lower()
        engine.unsubscribe_lead(db, lead, source="link")
        if email and email.strip().lower() != current:
            # The person who asked is the one at the address that got the email.
            _suppress_address(db, email, _CHANGED)
    elif email:
        # The lead is gone (account deleted) or a GDPR tombstone: the address
        # in the token is the only copy left -- suppress it.
        new = _suppress_address(db, email)
    elif lead is not None:
        engine.unsubscribe_lead(db, lead, source="link")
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


_ONE_CLICK_PART = re.compile(
    r'name="?list-unsubscribe"?[^\n]*\r?\n(?:[^\r\n]+\r?\n)*\r?\n\s*one-click')


def _is_one_click(body: bytes) -> bool:
    """RFC 8058 section 3.2: List-Unsubscribe=One-Click, form-encoded or
    multipart. Read whatever the content type says, because reading it
    generously only ever honours an opt-out."""
    text = body.decode("latin-1").lower()
    return ("list-unsubscribe=one-click" in unquote_plus(text)
            or _ONE_CLICK_PART.search(text) is not None)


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
        lead_id, email = engine.parse_unsubscribe_payload(token)
    except Exception:
        return HTMLResponse(_INVALID_HTML, status_code=400)
    family = page.agent_family(*_agent(request))
    if _page_on(db):
        events.record(db, lead=db.get(Lead, lead_id), verdict=events.PAGE_VIEWED,
                      method=events.PAGE, agent_family=family, commit=True)
        return _hold_page(token)
    _opt_out(db, lead_id, email, token, verdict=events.UNVERIFIED, method=events.LEGACY_LINK,
             agent_family=family)
    return HTMLResponse(_CONFIRM_HTML, status_code=200)


@router.head("/unsubscribe/{token}", include_in_schema=False)
def unsubscribe_head(token: str, db: Session = Depends(get_db)) -> HTMLResponse:
    """A link checker asking whether the page is there. Changes nothing. With the
    page off it is refused, as it always was."""
    if not _page_on(db):
        raise HTTPException(status_code=405, detail="Method Not Allowed",
                            headers={"Allow": "GET, POST"})
    try:
        engine.parse_unsubscribe_payload(token)
    except Exception:
        return HTMLResponse(_INVALID_HTML, status_code=400)
    return _hold_page(token)


@router.post("/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe_post(token: str, request: Request, body: bytes = Depends(_raw_body),
                     db: Session = Depends(get_db)) -> HTMLResponse:
    """RFC 8058 one-click target (mail clients POST here)."""
    try:
        lead_id, email = engine.parse_unsubscribe_payload(token)
    except Exception:
        return HTMLResponse(_INVALID_HTML, status_code=400)
    family = page.agent_family(*_agent(request))
    if _is_one_click(body):
        # Whatever sent it: this is the mail app's own button, and RFC 8058
        # allows no further question.
        _opt_out(db, lead_id, email, token, verdict=events.MAIL_APP, method=events.ONE_CLICK,
                 agent_family=family)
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
        lead_id, email = engine.parse_unsubscribe_payload(token)
    except Exception:
        if form:
            return HTMLResponse(_INVALID_HTML, status_code=400, headers=no_store)
        return JSONResponse({"unsubscribed": False, "message": page.INVALID_MESSAGE},
                            status_code=400, headers=no_store)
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
