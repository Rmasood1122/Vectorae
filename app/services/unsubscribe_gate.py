"""No commercial email leaves without an unsubscribe link that works.

R-L2 says every one carries a visible link and the RFC 8058 headers. Nothing
checked that the link WORKS, or that it was still there when the bytes left: a
reviewer could delete the footer, a mailbox could be moved to a host with no
certificate, and an API holding other keys than the worker answers "this link is
not valid" to every recipient while every send reads as sent (GAP-SEC-09).

Three moments, in the order a send meets them:

  preflight    before the message is claimed and before a model writes it. Mints
               the token this email will carry, picks its host and OPENS it: GET
               {host}/unsubscribe-check/{token}. An outage therefore costs no
               model call and never strands a row in SENDING.
  arm          after the last edit. Points any older link to this same lead at
               the checked one (approved text may carry one on a host or under a
               key that has since gone), adds our footer to approved text that
               lost it, repeats the live check if it has gone stale, and hands
               the channel what to look for.
  check_wire   in the channel, on the exact bytes about to be transmitted.

ALL THREE raise UnsubscribeCheckFailed, and the send path HOLDS the message for
it: status back to SCHEDULED, a later time, the reason on the row. Never sent,
never failed for good. There is no switch for the content checks; the live check
alone has one (`unsubscribe_live_check_enabled`, on by default).

A yes is only ever reused for the identical token, and only for
LIVE_MAX_AGE_SECONDS. A page that is DOWN is remembered for DOWN_FOR_SECONDS,
which can only hold an email, never release one.

When it is OUR page that fails, every email waits: `outage` is set on the
exception and unsubscribe_outage keeps the one record of it.
"""

from __future__ import annotations

import email
import email.policy
import html
import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from email.message import EmailMessage
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session, object_session

from app.config import settings
from app.core.exceptions import ComplianceError
from app.core.logging import get_logger
from app.core.mime_policy import raw_header_value
from app.db.models import Lead, Message, MessageStatus
from app.services import link_domains, safe_fetch, system_settings, unsubscribe_outage
from app.services.link_domains import LinkContext, host_of, normalise_address
from app.services.visible_links import visible_links

logger = get_logger("services.unsubscribe_gate")

CHECK_PATH = "/unsubscribe-check"
LIVE_CHECK_SETTING = "unsubscribe_live_check_enabled"
#: `messages.error` starts with this while a message is held. Stable: the
#: dispatcher orders by it and reports read it.
ERROR_PREFIX = "unsubscribe_check_failed: "
#: What send_message_impl returns and audits (String(30), MEMORY M-100).
HELD = "held_unsubscribe_check"
#: OutboundMessage.metadata key.
CLEARANCE_KEY = "unsubscribe_clearance"
ONE_CLICK = "List-Unsubscribe=One-Click"

LIVE_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
LIVE_DEADLINE_SECONDS = 8.0
LIVE_ATTEMPTS = 2
LIVE_MAX_BYTES = 1024
#: Long enough for a model to write the email, short enough to mean "now".
LIVE_MAX_AGE_SECONDS = 180.0

#: After the deployment's own page did not answer, later emails are held without
#: asking again for this long. There is one worker slot, and a slow outage would
#: otherwise take seconds of it for every due email.
DOWN_FOR_SECONDS = 60.0

#: Backoff of a hold that may clear by itself (an outage, a deploy)...
RETRY_FIRST = timedelta(minutes=15)
RETRY_MAX = timedelta(hours=6)
#: ...and of one that needs a person to change the email.
RETRY_CONTENT = timedelta(hours=24)


#: A link in the text is another contact's.
WRONG_LEAD = "wrong_lead"


class UnsubscribeCheckFailed(ComplianceError):
    """The email may not leave. `reason` is a plain sentence, safe to show and
    free of any address or token."""

    def __init__(self, code: str, reason: str, *, transient: bool = False):
        super().__init__(reason, rule="unsubscribe_check",
                         compliance_code="UNSUBSCRIBE_CHECK_FAILED")
        self.code = code
        self.reason = reason
        self.transient = transient
        #: The deployment's own page is what failed, so all email waits.
        self.outage = False


class _NoCheckedLinks(logging.Filter):
    """Drop httpx's line for a checked link. It prints the whole URL, and the
    token in it unsubscribes the lead for whoever holds it. (The server's own
    line for the request shows the route: app/core/request_paths.py.)"""

    def filter(self, record: logging.LogRecord) -> bool:
        return f"{CHECK_PATH}/" not in record.getMessage()


logging.getLogger("httpx").addFilter(_NoCheckedLinks())


# --------------------------------------------------------------------------
# The live check
# --------------------------------------------------------------------------


def http_get(url: str, *, public_only: bool) -> tuple[int, bytes]:
    """(status, first bytes) of one GET. THE one function here that touches the
    network: tests/conftest.py replaces it for the whole suite.

    `public_only` for a host a user typed (R-L7): https on 443, and every
    address it resolves to must be public. The deployment's own host is the
    operator's configuration, so it may be local. Never follows a redirect."""
    if public_only:
        url = safe_fetch.validate_url(url)
        safe_fetch.check_destination(url)
    deadline = time.monotonic() + LIVE_DEADLINE_SECONDS
    body = b""
    with safe_fetch._http() as client:
        with client.stream("GET", url, timeout=LIVE_TIMEOUT,
                           headers={"Accept": "application/json",
                                    "Cache-Control": "no-cache"}) as response:
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > LIVE_MAX_BYTES or time.monotonic() > deadline:
                    break
            return response.status_code, body[:LIVE_MAX_BYTES + 1]


def _is_yes(status: int, body: bytes) -> bool:
    if status != 200:
        return False
    try:
        return json.loads(body) == {"ok": True}
    except ValueError:
        return False


def live_check(base: str, token: str, *, public_only: bool) -> None:
    """Raise unless {base}/unsubscribe-check/{token} answers {"ok": true}. The
    code says what to repair:

      page_down        nothing working answered at all
      api_outdated     404 from our own API: it is older than this worker
      key_mismatch     400: it answered and could not read the token
      live_check_failed  anything else that is not our unsubscribe page"""
    host = host_of(base) or "the unsubscribe address"
    code, problem = "page_down", ""
    for _attempt in range(LIVE_ATTEMPTS):
        try:
            status, body = http_get(f"{base}{CHECK_PATH}/{token}", public_only=public_only)
        except (httpx.HTTPError, httpx.InvalidURL, safe_fetch.FetchFailed,
                ValueError, OSError) as exc:        # UnsafeURL is a ValueError
            # The class name only: the text can carry the URL, and so the token.
            logger.warning("unsubscribe_check_unreachable", host=host,
                           error_type=type(exc).__name__)
            problem = f"the unsubscribe page at {host} could not be reached over https"
            continue
        if _is_yes(status, body):
            return
        logger.warning("unsubscribe_check_refused", host=host, status=status)
        if status >= 500:
            problem = f"the unsubscribe page at {host} is not working (HTTP {status})"
            continue
        code = "live_check_failed"
        if 300 <= status < 400:
            problem = f"{host} redirects somewhere else instead of answering for this link"
        elif status == 404 and not public_only:
            code = "api_outdated"
            problem = (f"the API at {host} has not been updated: it does not know the "
                       "unsubscribe check yet (HTTP 404). Deploy the API, then the worker")
        elif status == 404:
            problem = f"{host} does not lead to this service (HTTP 404)"
        elif status == 400:
            code = "key_mismatch"
            problem = (f"{host} could not read this email's unsubscribe link. The API and the "
                       "worker may hold different encryption keys")
        elif status > 400:
            problem = f"{host} refused to answer for this link (HTTP {status})"
        else:
            problem = f"{host} answered, but not as the unsubscribe page does"
        break
    raise UnsubscribeCheckFailed(code, problem, transient=True)


#: (time.monotonic() to ask again at, what was wrong) for the deployment's page.
_down: tuple[float, str] | None = None


def _refuse_while_down() -> None:
    if _down is not None and time.monotonic() < _down[0]:
        exc = UnsubscribeCheckFailed("page_down", _down[1], transient=True)
        exc.outage = True
        raise exc


def _check_own_page(token: str, *, live: bool = True) -> None:
    """Open the link on the deployment's own page. Its failure is an outage.
    `live=False` (the operator's switch) looks at the address alone."""
    global _down
    try:
        _require_https(settings.recipient_link_base)
        if live:
            live_check(settings.recipient_link_base, token, public_only=False)
    except UnsubscribeCheckFailed as exc:
        _down = ((time.monotonic() + DOWN_FOR_SECONDS, exc.reason)
                 if exc.code == "page_down" else None)
        exc.outage = True
        unsubscribe_outage.record(exc.code, exc.reason)
        raise
    _down = None
    unsubscribe_outage.clear()


def recheck_outage(session: Session) -> None:
    """Ask again while an outage is on record, and only then. A held email waits
    up to RETRY_MAX, and the record and /health should not outlast the fault."""
    from app.services import sequence_engine  # noqa: PLC0415

    if unsubscribe_outage.current() is None:
        return
    live = bool(system_settings.get(session, LIVE_CHECK_SETTING))
    session.commit()                    # no transaction is open across the HTTP call
    try:
        # A link of the real shape for a lead that does not exist.
        _check_own_page(sequence_engine.make_unsubscribe_token(uuid.uuid4()), live=live)
    except UnsubscribeCheckFailed as exc:
        logger.warning("unsubscribe_page_still_down", code=exc.code)


# --------------------------------------------------------------------------
# Before the claim: mint the token, choose the host, open the link
# --------------------------------------------------------------------------


def _require_https(base: str) -> None:
    """https, except a development or test deployment on a local host."""
    parsed = urlparse(base or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return
    local = host in ("127.0.0.1", "::1") or (host and "." not in host)
    if parsed.scheme == "http" and local and not settings.is_production:
        return
    raise UnsubscribeCheckFailed(
        "not_https", "the unsubscribe link is not a public https address. Set "
        "PUBLIC_BASE_URL (or LINK_BASE_URL) to one", transient=True)


def _open_link(session: Session, context: LinkContext) -> LinkContext:
    """The context, stamped, once its link has answered."""
    if not system_settings.get(session, LIVE_CHECK_SETTING):
        if context.link_domain_id is None:
            _check_own_page(context.token, live=False)
        return replace(context, checked_at=None)
    _refuse_while_down()
    session.commit()                # no transaction is open across the HTTP call
    if context.link_domain_id is None:
        _check_own_page(context.token)
        return replace(context, checked_at=time.monotonic())
    try:
        live_check(context.base, context.token, public_only=True)
    except UnsubscribeCheckFailed as exc:
        _check_own_page(context.token)      # raises when it is our API that is down
        # Our API is fine, so this host is what broke. After a few of these in a
        # row the next email falls back to the deployment's own.
        link_domains.mark_failed(session, context.link_domain_id, exc.reason)
        raise
    link_domains.mark_working(session, context.link_domain_id)
    return replace(context, checked_at=time.monotonic())


def preflight(session: Session, lead: Lead, *, user_id: uuid.UUID | None,
              sender_address: str | None, approved_text: str | None = None) -> LinkContext:
    """The link this email will carry, already opened once. COMMITS the session
    before the HTTP call. Raises UnsubscribeCheckFailed.

    `approved_text`: words a person approved. A good link in them is kept, so
    what they saw is what sends; it is then the one that is opened and put in
    the header."""
    from app.services import sequence_engine  # noqa: PLC0415

    row = link_domains.verified_for_sender(session, user_id, sender_address)
    base = f"https://{row.link_host}" if row is not None else settings.recipient_link_base
    address = normalise_address(lead.email)
    token = next((match.group(2) for match in _LINK.finditer(approved_text or "")
                  if match.group(1) == base
                  and _read_token(match.group(2)) == (lead.id, address)), None)
    return _open_link(session, LinkContext(
        base=base, token=token or sequence_engine.make_unsubscribe_token(lead.id, lead.email),
        lead_id=lead.id, address=address,
        link_domain_id=row.id if row is not None else None))


# --------------------------------------------------------------------------
# After the last edit
# --------------------------------------------------------------------------

_LINK = re.compile(r"(https?://[^\s<>\"']*?)/unsubscribe/([A-Za-z0-9_=-]+)", re.IGNORECASE)


def _read_token(token: str) -> tuple[uuid.UUID, str | None] | None:
    from app.services import sequence_engine  # noqa: PLC0415

    try:
        return sequence_engine.parse_unsubscribe_payload(token)
    except Exception:  # noqa: BLE001 -- an unreadable token is an answer
        return None


def _refuse_other_lead(token: str, lead_id: uuid.UUID) -> None:
    read = _read_token(token)
    if read is not None and read[0] != lead_id:
        raise UnsubscribeCheckFailed(
            WRONG_LEAD, "the unsubscribe link in this email belongs to another contact")


def refresh_links(text: str, context: LinkContext, own_hosts: set[str]) -> str:
    """`text` with every unsubscribe link of OURS replaced by the checked one.

    A link is ours when we can read its token or it is on one of our hosts;
    anybody else's page is left alone."""
    def _swap(match: re.Match) -> str:
        _refuse_other_lead(match.group(2), context.lead_id)
        ours = host_of(match.group(1)) in own_hosts or _read_token(match.group(2)) is not None
        return context.url if ours else match.group(0)

    return _LINK.sub(_swap, text or "")


def own_hosts(session: Session, user_id: uuid.UUID | None) -> set[str]:
    hosts = {settings.recipient_link_host, host_of(settings.public_base_url),
             *link_domains.link_hosts(session, user_id)}
    return {host for host in hosts if host}


@dataclass(frozen=True)
class Clearance:
    """What the bytes must contain."""

    context: LinkContext
    #: False only when the operator switched the live check off.
    live_required: bool


def clearance(session: Session, context: LinkContext) -> Clearance:
    return Clearance(context=context,
                     live_required=bool(system_settings.get(session, LIVE_CHECK_SETTING)))


def arm(session: Session, outbound, message: Message, lead: Lead, *,
        user_id: uuid.UUID | None, sender_address: str | None,
        footer: Callable[[], str] | None = None, html_twin=None) -> None:
    """Prepare `outbound` for the channel's check. The last thing done to an
    email before it is handed over; nothing may change its text afterwards.

    `footer`, for words a person approved: builds our compliance footer, with
    the active link, for text whose link they deleted, in place of what is left
    of the old one. The reviewer did nothing wrong, so it is repaired and not
    sent back to them. A fresh render never
    gets one here: losing its link is a defect of ours, and is refused.

    `html_twin(body) -> metadata` rebuilds the HTML part when the text changed,
    so the two parts never carry different links."""
    context = link_domains.active()
    if context is None or context.lead_id != lead.id:
        context = preflight(session, lead, user_id=user_id, sender_address=sender_address)
    elif (context.checked_at is not None
            and time.monotonic() - context.checked_at > LIVE_MAX_AGE_SECONDS):
        context = _open_link(session, context)
    link_domains.activate(context)

    hosts = own_hosts(session, user_id)
    body = refresh_links(outbound.body, context, hosts)
    if footer is not None and context.url not in _links_in(body):
        ours = footer()
        body = _without_cut_footer(body, ours, context.url) + ours
    header = (outbound.headers or {}).get("List-Unsubscribe")
    if header:
        outbound.headers["List-Unsubscribe"] = refresh_links(header, context, hosts)
    if body != outbound.body:
        outbound.body = message.body = body
        message.unsubscribe_token = context.token
        if html_twin is not None and outbound.metadata.get("html_body"):
            outbound.metadata.update(html_twin(body))
        session.commit()
    outbound.metadata[CLEARANCE_KEY] = clearance(session, context)


# --------------------------------------------------------------------------
# On the bytes
# --------------------------------------------------------------------------


def _bodies(message: EmailMessage) -> Iterator[EmailMessage]:
    """The parts a mail app shows as the email itself: not the attachments, and
    nothing inside an email that is attached."""
    if message.is_attachment() or message.get_content_maintype() == "message":
        return
    if message.is_multipart():
        for part in message.iter_parts():
            yield from _bodies(part)
    elif message.get_content_type() in ("text/plain", "text/html"):
        yield message


def _parts(raw: bytes, subtype: str) -> list[str]:
    parsed: EmailMessage = email.message_from_bytes(raw, policy=email.policy.default)
    return [part.get_content() for part in _bodies(parsed)
            if part.get_content_type() == f"text/{subtype}"]


def _links_in(text: str) -> set[str]:
    return {match.group(0) for match in _LINK.finditer(text)}


def check_bytes(raw: bytes, need: Clearance) -> None:
    """Raise UnsubscribeCheckFailed unless these exact bytes may be sent."""
    context = need.context
    url = context.url
    _require_https(url)
    if need.live_required and context.checked_at is None:
        raise UnsubscribeCheckFailed(
            "live_check_failed", "the unsubscribe link was not checked before sending",
            transient=True)

    texts, htmls = _parts(raw, "plain"), _parts(raw, "html")
    for part in (*texts, *htmls):
        for match in _LINK.finditer(part):
            _refuse_other_lead(match.group(2), context.lead_id)
    if not texts or not all(url in _links_in(text) for text in texts):
        raise UnsubscribeCheckFailed(
            "link_missing", "the text of this email has no working unsubscribe link")
    for markup in htmls:
        if url not in visible_links(markup):
            raise UnsubscribeCheckFailed(
                "html_link_missing", "the HTML part of this email has no unsubscribe link "
                "that a reader can see and press")

    # The RAW header lines: a value that was folded or RFC 2047 encoded is on
    # the wire and no mail app can use it.
    if raw_header_value(raw, "List-Unsubscribe-Post") != ONE_CLICK:
        raise UnsubscribeCheckFailed(
            "header_missing", "this email has no one-click unsubscribe header")
    if raw_header_value(raw, "List-Unsubscribe") != f"<{url}>":
        raise UnsubscribeCheckFailed(
            "header_mismatch", "the unsubscribe header is missing or is not the same link "
            "as the one in the text")

    read = _read_token(context.token)
    if read is None:
        raise UnsubscribeCheckFailed(
            "token_unreadable", "the unsubscribe link of this email cannot be read",
            transient=True)
    if read[0] != context.lead_id or (read[1] or "") != context.address:
        raise UnsubscribeCheckFailed(
            WRONG_LEAD, "the unsubscribe link in this email belongs to another contact")


def check_wire(raw: bytes, outbound) -> None:
    """Called by every email channel on the bytes it is about to transmit.

    An outbound with no clearance never went through `arm`, so nothing about it
    is known and it is refused. tests/conftest.py lets a named few tests of a
    channel's transport send a bare message; app/ has no such exception."""
    need = (outbound.metadata or {}).get(CLEARANCE_KEY)
    if need is None:
        raise UnsubscribeCheckFailed(
            "not_cleared", "the unsubscribe link of this email was never checked",
            transient=True)
    check_bytes(raw, need)


# --------------------------------------------------------------------------
# An email the user wrote in their own mail app (meeting follow-up drafts)
# --------------------------------------------------------------------------


def complete_draft(mime: EmailMessage, footer: str, context: LinkContext,
                   hosts: set[str]) -> None:
    """Give a draft its link and headers in place, keeping everything else the
    person did to it (their wording, formatting, attachments). `footer` is the
    compliance footer as text, carrying `context.url`; it is added only to a
    part that has no link of ours a reader can use. A draft with HTML only gets
    a text part, made from it."""
    parts = list(_bodies(mime))
    has_text = any(part.get_content_type() == "text/plain" for part in parts)
    for part in parts:
        content = refresh_links(part.get_content(), context, hosts)
        if part.get_content_type() == "text/plain":
            part.set_content(_with_footer(content, footer, context.url), subtype="plain")
            continue
        content = _with_html_footer(content, footer, context.url)
        part.set_content(content, subtype="html")
        if not has_text:
            _add_text_part(part, _with_footer(
                safe_fetch.html_to_text(content)[1], footer, context.url))
            has_text = True
    for name, value in (("List-Unsubscribe", f"<{context.url}>"),
                        ("List-Unsubscribe-Post", ONE_CLICK)):
        del mime[name]
        mime[name] = value


def _without_cut_footer(text: str, footer: str, url: str) -> str:
    """`text` without the end of it that is our own footer less its link, so the
    postal address is not printed twice."""
    def _words(line: str) -> str:
        return " ".join(line.replace(url, "").split())

    ours = {_words(line) for line in footer.splitlines()} - {""}
    lines = text.rstrip().splitlines()
    while lines and (not lines[-1].strip() or _words(lines[-1]) in ours):
        lines.pop()
    return "\n".join(lines)


def _with_footer(text: str, footer: str, url: str) -> str:
    if url in _links_in(text):
        return text
    return _without_cut_footer(text, footer, url) + footer + "\n"


_BODY_END = re.compile(r"</body\s*>", re.IGNORECASE)


def _with_html_footer(markup: str, footer: str, url: str) -> str:
    if url in visible_links(markup):
        return markup
    link = f'<a href="{html.escape(url)}">{html.escape(url)}</a>'
    # Written out as plain text: make THAT the link. (Not inside a tag, where
    # it follows a quote or "=".)
    pressed = re.sub(rf"(?<![\"'=\w/]){re.escape(html.escape(url))}(?![\w=-])",
                     lambda _match: link, markup, count=1)
    if url in visible_links(pressed):
        return pressed
    addition = "<div>" + html.escape(footer).replace(html.escape(url), link).replace(
        "\n", "<br>") + "</div>"
    ends = list(_BODY_END.finditer(markup))
    at = ends[-1].start() if ends else len(markup)
    return markup[:at] + addition + markup[at:]


def _add_text_part(part: EmailMessage, text: str) -> None:
    """Turn an HTML part into text + HTML, the text first (RFC 2046: best last)."""
    part.make_alternative()
    part.add_alternative(text, subtype="plain")
    both = part.get_payload()
    both.insert(0, both.pop())


# --------------------------------------------------------------------------
# The hold
# --------------------------------------------------------------------------

_ATTEMPT = re.compile(r"\(attempt (\d+)\)$")


def is_held(message: Message) -> bool:
    return (message.error or "").startswith(ERROR_PREFIX)


def hold(message: Message, exc: UnsubscribeCheckFailed, now: datetime) -> None:
    """Back in the queue with a later time and the reason. Status is set too:
    send_message_impl claims a row as SENDING before it renders, and a hold that
    moved only the time would strand it there for ever (MEMORY M-85)."""
    earlier = _ATTEMPT.search(message.error or "") if is_held(message) else None
    attempt = int(earlier.group(1)) + 1 if earlier else 1
    delay = (min(RETRY_FIRST * 2 ** min(attempt - 1, 10), RETRY_MAX) if exc.transient
             else RETRY_CONTENT)
    message.status = MessageStatus.SCHEDULED
    message.scheduled_at = now + delay
    message.error = f"{ERROR_PREFIX}{exc.reason} (attempt {attempt})"
    if exc.code == WRONG_LEAD:
        # No outage and no retry repairs it: only new words do. Text a person
        # approved goes back to them; a fresh render is simply written again.
        from app.services import send_review  # noqa: PLC0415

        send_review.reopen(object_session(message), message, code=WRONG_LEAD,
                           label="The unsubscribe link belongs to another contact",
                           detail="Delete that link and approve again. The right one is "
                                  "added by itself.")


def clear_hold(message: Message) -> None:
    """The email went out: an earlier hold's reason no longer applies."""
    if is_held(message):
        message.error = None
