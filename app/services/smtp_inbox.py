"""Reading a custom SMTP mailbox's inbox over IMAP (GAP-OUT-19).

WHY THIS EXISTS. Custom SMTP mailboxes are the FIRST-CHOICE sender (M-70) --
Gmail is used only when the user has no active one -- and nothing read their
inboxes: `SmtpChannel.fetch_replies` returned `[]` and the beat poll iterated
`GmailAccount` only. So a prospect who replied kept getting follow-ups, a
prospect who replied "stop" was invisible (a CAN-SPAM exposure, R-L2), and a
bounce was never recorded, so the bounce-rate auto-pause could not fire.

WHAT IT DOES NOT DO. It decides nothing. Every inbound message is handed to
`outreach_tasks.route_inbound_impl`, the SAME router the Gmail poll uses, so
the stop, the suppression, the out-of-office hold and the bounce outcome are
the existing ones (R-L1): there is no second way to stop a sequence here.
The classifier it reaches already wraps the body in `prompt_safety` (R-L5).

WHAT IT READS (privacy policy section 3: "We do not read, store or use other
email in your mailbox"). The mailbox is SELECTed read-only, so nothing is
marked \\Seen and nothing in the user's mailbox changes. For each candidate UID
only the HEADERS are fetched (BODY.PEEK[HEADER]), and the full message is
downloaded only when those headers show it is ours:

  * its References / In-Reply-To name an email Vectorae sent for this
    mailbox's owner (`messages.rfc_message_id`); or
  * it is FROM an address of a lead this owner has emailed; or
  * it is a delivery-status notification from a mail daemon -- fetched
    because the recipient it is about is only in the body, and DISCARDED
    without being stored when that recipient is not one of the owner's leads.

Every other message is never downloaded, so it can never be stored, counted
or sent to a model.

CREDENTIALS. IMAP logs in with the SMTP username and password: there is no
second credential column (see `CustomSmtpAccount`). The password is read
through `app.core.crypto.decrypt`, held in a local, and never logged.

Spec: docs/features/smtp-inbox-reading.md
"""

from __future__ import annotations

import email
import imaplib
import re
from datetime import datetime, timedelta, timezone
from email.message import Message as EmailMessageType
from email.utils import parsedate_to_datetime, parseaddr

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import (
    ChannelType,
    CustomSmtpAccount,
    Lead,
    Message,
    Product,
    Strategy,
)
from app.integrations.outreach_base import InboundMessage

logger = get_logger(__name__)

#: Implicit-TLS IMAP. Used unless `imap_port` says otherwise.
IMAP_SSL_PORT = 993
#: Cleartext IMAP, upgraded with STARTTLS. Never used without the upgrade.
IMAP_STARTTLS_PORT = 143
MAILBOX = "INBOX"
CONNECT_TIMEOUT = 30

#: SMTP host -> IMAP host, for providers whose IMAP endpoint is NOT the
#: `smtp.` -> `imap.` substitution below. Microsoft is the one that matters
#: here: `smtp.office365.com` would derive `imap.office365.com`, which is not
#: a Microsoft endpoint at all, so the poll could never connect. Its real
#: IMAP host is `outlook.office365.com` -- which only accepts OAuth, basic
#: authentication for IMAP having been off since 2022, so a mailbox added as
#: custom SMTP still cannot be read; connecting it through Microsoft 365
#: (app/integrations/microsoft365.py) is the only route that can.
#: Namecheap Private Email is listed to pin the measured value: its IMAP and
#: SMTP host are the same name, which the derivation already leaves alone.
KNOWN_IMAP_HOSTS = {
    "smtp.office365.com": "outlook.office365.com",
    "smtp-mail.outlook.com": "outlook.office365.com",
    "mail.privateemail.com": "mail.privateemail.com",
}

#: At most this many UIDs are considered in one poll. A mailbox with more
#: waiting is caught up over the following polls: the watermark advances per
#: message, so nothing is re-read and nothing is skipped (M-92's shape).
MAX_UIDS_PER_POLL = 200
#: Body text kept per message. The classifier reads the first 4,000
#: characters; this bounds what is STORED on `inbound_replies.body`.
MAX_BODY_CHARS = 20_000
#: How far back a first poll (no watermark, or a reset UIDVALIDITY) looks.
FIRST_POLL_DAYS = 2

#: Coarse failure reasons written to `imap_last_error`. A server's own reply
#: is never stored or logged: it names the mailbox and can quote the message
#: (R-S5).
ERROR_NO_PASSWORD = "no stored password"
ERROR_NO_HOST = "no IMAP host could be determined"
ERROR_DECRYPT = "credential decrypt failed"
ERROR_LOGIN = "IMAP login rejected"
ERROR_CONNECT = "IMAP connection failed"
ERROR_SELECT = "INBOX could not be opened"
ERRORS = (ERROR_NO_PASSWORD, ERROR_NO_HOST, ERROR_DECRYPT, ERROR_LOGIN,
          ERROR_CONNECT, ERROR_SELECT)

_MAILER_DAEMON = re.compile(
    r"^(?:mailer-daemon|postmaster|mail-daemon|mdaemon|bounces?|"
    r"no-?reply-bounce)@", re.I)
_MSG_ID = re.compile(r"<[^<>\s]{1,500}>")


class ImapUnavailable(Exception):
    """The mailbox could not be read. `reason` is one of ERRORS -- a coarse
    string, never the server's own text."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --------------------------------------------------------------------------
# Endpoint and credentials
# --------------------------------------------------------------------------


def imap_endpoint(account: CustomSmtpAccount) -> tuple[str, int]:
    """(host, port) for this mailbox's IMAP server.

    `imap_host` wins when it is set. Otherwise the host comes from
    KNOWN_IMAP_HOSTS when the SMTP host is one this product has verified, and
    is otherwise DERIVED from `smtp_host` by the one substitution that is
    right for essentially every provider -- a leading `smtp.` becomes
    `imap.` -- and left alone when that prefix is absent. A wrong guess costs
    a failed connection and an `imap_last_error`, never a wrong mailbox: the
    credentials are the user's own and the server either answers or does not.
    An operator sets `imap_host` explicitly when the derivation is wrong.
    """
    host = (account.imap_host or "").strip()
    if not host:
        smtp_host = (account.smtp_host or "").strip()
        known = KNOWN_IMAP_HOSTS.get(smtp_host.lower())
        if known:
            host = known
        else:
            host = ("imap." + smtp_host[len("smtp."):]
                    if smtp_host.lower().startswith("smtp.") else smtp_host)
    if not host:
        raise ImapUnavailable(ERROR_NO_HOST)
    return host, int(account.imap_port or IMAP_SSL_PORT)


def login(account: CustomSmtpAccount, *, timeout: int | None = None):
    """Log in, returning a connection in the AUTHENTICATED state -- no folder
    selected.

    Split out of `connect` so filing a sent copy (`smtp_sent_folder`) can LIST
    and APPEND without SELECTing anything: APPEND is legal in the
    authenticated state (RFC 3501 6.3.11), and selecting a folder to write to
    it would be an extra round trip against the user's real mailbox.
    """
    from app.core.crypto import decrypt  # noqa: PLC0415

    if not account.smtp_password_ciphertext:
        raise ImapUnavailable(ERROR_NO_PASSWORD)
    host, port = imap_endpoint(account)
    try:
        password = decrypt(account.smtp_password_ciphertext)
    except Exception:
        logger.error("smtp_inbox: credential decrypt failed",
                     account_id=str(account.id))
        raise ImapUnavailable(ERROR_DECRYPT) from None
    seconds = CONNECT_TIMEOUT if timeout is None else timeout
    try:
        if port == IMAP_STARTTLS_PORT:
            conn = imaplib.IMAP4(host, port, timeout=seconds)
            conn.starttls()
        else:
            conn = imaplib.IMAP4_SSL(host, port, timeout=seconds)
    except Exception:
        raise ImapUnavailable(ERROR_CONNECT) from None
    try:
        conn.login(account.smtp_username, password)
    except Exception:
        _close(conn)
        raise ImapUnavailable(ERROR_LOGIN) from None
    return conn


def connect(account: CustomSmtpAccount):
    """Log in and SELECT INBOX **read-only**, returning the live connection.

    Read-only is load-bearing: this is the user's real mailbox, so the poll
    must not mark their mail \\Seen or move it. Tests replace this function.
    """
    conn = login(account)
    try:
        status, _ = conn.select(MAILBOX, readonly=True)
        if status != "OK":
            raise ImapUnavailable(ERROR_SELECT)
    except ImapUnavailable:
        _close(conn)
        raise
    except Exception:
        _close(conn)
        raise ImapUnavailable(ERROR_SELECT) from None
    return conn


def _close(conn) -> None:
    for step in ("close", "logout"):
        try:
            getattr(conn, step)()
        except Exception:  # noqa: BLE001,S110 - teardown, nothing to decide
            pass


# --------------------------------------------------------------------------
# What belongs to this owner
# --------------------------------------------------------------------------


def _owned_lead_ids(account: CustomSmtpAccount):
    """The owner's leads. The SAME ownership join `_route_inbound` and the
    Gmail channel use (R-C4)."""
    return (
        select(Lead.id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == account.user_id)
    )


def _emailed_addresses(session: Session, account: CustomSmtpAccount) -> set[str]:
    """Lowercased addresses of the owner's leads Vectorae has emailed."""
    rows = session.execute(
        select(Lead.email).join(Message, Message.lead_id == Lead.id)
        .where(Lead.id.in_(_owned_lead_ids(account)), Lead.email.isnot(None),
               Message.channel == ChannelType.EMAIL, Message.sent_at.isnot(None))
    ).scalars()
    return {e.strip().lower() for e in rows if e and e.strip()}


def _our_message_ids(session: Session, account: CustomSmtpAccount,
                     candidates: set[str]) -> set[str]:
    """Those of `candidates` that are the Message-ID of an email Vectorae
    sent for a lead this owner owns."""
    if not candidates:
        return set()
    return set(session.execute(
        select(Message.rfc_message_id)
        .where(Message.rfc_message_id.in_(candidates),
               Message.lead_id.in_(_owned_lead_ids(account)))
    ).scalars())


# --------------------------------------------------------------------------
# Header-only triage, then the body
# --------------------------------------------------------------------------


def _referenced_ids(headers: EmailMessageType) -> set[str]:
    raw = " ".join(filter(None, (headers.get("In-Reply-To"), headers.get("References"))))
    return set(_MSG_ID.findall(raw))


def is_mailer_daemon(address: str | None) -> bool:
    _, addr = parseaddr(address or "")
    return bool(_MAILER_DAEMON.match((addr or "").strip()))


def _is_dsn(headers: EmailMessageType) -> bool:
    """A delivery-status notification, by RFC 3464's own content type or by a
    daemon sender. Either is enough to FETCH it; keeping it still depends on
    the recipient it names being one of the owner's leads."""
    content_type = (headers.get("Content-Type") or "").lower()
    if "multipart/report" in content_type and "delivery-status" in content_type:
        return True
    return is_mailer_daemon(headers.get("From"))


def _dsn_details(msg: EmailMessageType) -> dict:
    """What a bounce notice says: the recipient it is about and, when the
    notice embeds the original message, that message's own Message-ID.

    Reads RFC 3464's `message/delivery-status` part (Final-Recipient /
    Original-Recipient, `rfc822; <addr>`) and falls back to the embedded
    `message/rfc822` part's To -- which many servers send instead.

    The delivery-status part's per-recipient blocks are HEADER blocks, so
    Python's email parser hands them back as sub-Messages with empty bodies
    (`get_payload()` is a list, `get_payload(decode=True)` is None): the
    fields are read off those headers, and off the part's own text when a
    server sends it unstructured.
    """
    recipients: list[str] = []
    status = action = None
    original_id: str | None = None
    for part in msg.walk():
        ctype = (part.get_content_type() or "").lower()
        if ctype == "message/delivery-status":
            blocks = [b for b in (part.get_payload() or [])
                      if isinstance(b, EmailMessageType)]
            for block in blocks:
                for field in ("Original-Recipient", "Final-Recipient"):
                    value = block.get(field)
                    if value:
                        _, parsed = parseaddr(value.split(";", 1)[-1].strip().strip("<>"))
                        if parsed:
                            recipients.append(parsed.strip().lower())
                status = status or block.get("Status")
                action = action or block.get("Action")
            text = "" if blocks else _part_text(part)
            if text:
                for field in ("Original-Recipient", "Final-Recipient"):
                    for value in re.findall(rf"^{field}:\s*(.+)$", text, re.I | re.M):
                        _, parsed = parseaddr(value.split(";", 1)[-1].strip().strip("<>"))
                        if parsed:
                            recipients.append(parsed.strip().lower())
                status = status or _first(re.findall(r"^Status:\s*(\d\.\d+\.\d+)",
                                                    text, re.I | re.M))
                action = action or _first(re.findall(r"^Action:\s*(\w+)",
                                                     text, re.I | re.M))
        elif ctype == "message/rfc822":
            for inner in part.get_payload():
                if not isinstance(inner, EmailMessageType):
                    continue
                original_id = original_id or _first(_MSG_ID.findall(
                    inner.get("Message-ID") or ""))
                _, parsed = parseaddr(inner.get("To") or "")
                if parsed:
                    recipients.append(parsed.strip().lower())
    out: dict = {"recipient": _first(recipients), "recipients": recipients}
    if status:
        out["status"] = status.strip()
    if action:
        out["action"] = action.strip()
    if original_id:
        out["original_message_id"] = original_id
    return out


def _first(values) -> str | None:
    for value in values:
        if value:
            return value
    return None


def _part_text(part: EmailMessageType) -> str:
    try:
        payload = part.get_payload(decode=True)
    except Exception:  # noqa: BLE001
        payload = None
    if payload is None:
        payload = part.get_payload()
        return payload if isinstance(payload, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, AttributeError):
        return payload.decode("utf-8", errors="replace")


def _body_text(msg: EmailMessageType) -> str:
    """The message's text, preferring text/plain. An attachment is never
    decoded: only inline text parts are read."""
    if not msg.is_multipart():
        return _part_text(msg) if (msg.get_content_type() or "").startswith("text/") else ""
    plain = html = ""
    for part in msg.walk():
        if part.is_multipart() or (part.get_filename() or ""):
            continue
        ctype = (part.get_content_type() or "").lower()
        if ctype == "text/plain" and not plain:
            plain = _part_text(part)
        elif ctype == "text/html" and not html:
            html = _part_text(part)
        elif ctype == "message/delivery-status" and not plain:
            plain = _part_text(part)
    return plain or html


_AUTO_REPLY_HEADERS = ("auto-submitted", "x-autoreply", "x-autorespond",
                       "x-auto-response-suppress", "precedence", "x-mailer")


def _received_at(headers: EmailMessageType) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(headers.get("Date") or "")
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def to_inbound(uid: int, uidvalidity: int | None, msg: EmailMessageType,
               bounce: dict | None = None, *,
               provider_message_id: str | None = None,
               thread_ref: str | None = None) -> InboundMessage:
    """One parsed message as the shared InboundMessage.

    `thread_ref` defaults to None: an IMAP mailbox has no provider thread id,
    so the router threads on References (`rfc_references`) instead -- which
    is what the SMTP send path records (`SendResult.rfc_message_id`).

    The two keyword overrides exist for `ms365_inbox`, which reads the same
    MIME over Graph and has a provider id and a conversation id of its own.
    Omitted, the result is byte-identical to the IMAP-only version: every
    MIME decision below is made once, for both channels.
    """
    from app.services import email_threading  # noqa: PLC0415

    _, from_addr = parseaddr(msg.get("From") or "")
    _, to_addr = parseaddr(msg.get("To") or "")
    raw: dict = {"imap_uid": uid, "imap_uidvalidity": uidvalidity}
    auto = {name: msg[name] for name in _AUTO_REPLY_HEADERS if msg.get(name)}
    if auto:
        raw["headers"] = auto
    references = msg.get("References")
    in_reply_to = msg.get("In-Reply-To")
    if bounce:
        raw["bounce"] = bounce
        # A DSN carries no In-Reply-To of its own, so the original message's
        # own id -- taken from the message the notice embeds -- is what lets
        # the router find the send that bounced and mark it BOUNCED.
        in_reply_to = in_reply_to or bounce.get("original_message_id")
    return InboundMessage(
        provider_message_id=provider_message_id or f"imap:{uidvalidity or 0}:{uid}",
        thread_ref=thread_ref,
        from_address=from_addr or (msg.get("From") or ""),
        to_address=to_addr or None,
        subject=msg.get("Subject"),
        body=(_body_text(msg) or "")[:MAX_BODY_CHARS],
        received_at=_received_at(msg),
        raw=raw,
        rfc_message_id=email_threading.clean_message_id(msg.get("Message-ID")),
        rfc_references=email_threading.clean_references(references, in_reply_to),
    )


# --------------------------------------------------------------------------
# Shared, channel-agnostic parsing
# --------------------------------------------------------------------------
#
# `ms365_inbox` reads a Microsoft mailbox over Graph and reaches these SAME
# functions: a Graph mailbox's bounce must be matched to a lead by exactly
# the rule an IMAP mailbox's is, or the two channels disagree about which
# send bounced. Public names, so that sharing is a stated interface rather
# than one module reaching into another's privates.
is_delivery_notice = _is_dsn
delivery_notice_details = _dsn_details
referenced_message_ids = _referenced_ids
emailed_addresses = _emailed_addresses
our_message_ids = _our_message_ids


# --------------------------------------------------------------------------
# The poll
# --------------------------------------------------------------------------


def _uidvalidity(conn) -> int | None:
    try:
        _, data = conn.response("UIDVALIDITY")
    except Exception:  # noqa: BLE001
        return None
    for value in data or []:
        try:
            return int(value if isinstance(value, (bytes, str)) else value[0])
        except (TypeError, ValueError):
            continue
    return None


def _search_uids(conn, account: CustomSmtpAccount, uidvalidity: int | None,
                 since: datetime) -> list[int]:
    """The UIDs to consider.

    The watermark is used only when the server's UIDVALIDITY still matches the
    one it was taken under (RFC 3501 2.3.1.1); otherwise every UID the server
    holds has been renumbered and the poll falls back to a date window.
    """
    fresh = (account.imap_last_uid is None or uidvalidity is None
             or account.imap_uidvalidity != uidvalidity)
    criteria = (["SINCE", since.strftime("%d-%b-%Y")] if fresh
                else ["UID", f"{int(account.imap_last_uid) + 1}:*"])
    status, data = conn.uid("SEARCH", None, *criteria)
    if status != "OK":
        return []
    uids: list[int] = []
    for chunk in data or []:
        for token in (chunk.decode() if isinstance(chunk, bytes) else str(chunk)).split():
            try:
                uids.append(int(token))
            except ValueError:
                continue
    floor = 0 if fresh else int(account.imap_last_uid)
    # `UID n:*` always returns at least one UID even when none is above n.
    return sorted(u for u in set(uids) if u > floor)[:MAX_UIDS_PER_POLL]


def _fetch(conn, uid: int, section: str) -> bytes | None:
    status, data = conn.uid("FETCH", str(uid), f"(BODY.PEEK[{section}])")
    if status != "OK":
        return None
    for item in data or []:
        if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes):
            return item[1]
    return None


def fetch_replies(session: Session, account: CustomSmtpAccount, *,
                  since: datetime | None = None,
                  connect_fn=None) -> list[InboundMessage]:
    """The mailbox's inbound messages that belong to this owner, oldest first.

    Stateless: reads the watermark, changes nothing. `poll_account` is what
    advances it. Raises `ImapUnavailable` when the mailbox cannot be read.
    """
    conn = (connect_fn or connect)(account)
    try:
        uidvalidity = _uidvalidity(conn)
        window = since or (datetime.now(timezone.utc) - timedelta(days=FIRST_POLL_DAYS))
        uids = _search_uids(conn, account, uidvalidity, window)
        if not uids:
            return []
        addresses = _emailed_addresses(session, account)
        out: list[InboundMessage] = []
        for uid in uids:
            header_bytes = _fetch(conn, uid, "HEADER")
            if not header_bytes:
                continue
            headers = email.message_from_bytes(header_bytes)
            _, sender = parseaddr(headers.get("From") or "")
            sender = (sender or "").strip().lower()
            dsn = _is_dsn(headers)
            ours = bool(sender and sender in addresses) or bool(
                _our_message_ids(session, account, _referenced_ids(headers)))
            if not (ours or dsn):
                continue      # never downloaded, so never stored or classified
            full = _fetch(conn, uid, "")
            if not full:
                continue
            msg = email.message_from_bytes(full)
            bounce = _dsn_details(msg) if dsn else None
            if dsn and not ours:
                # Fetched only to read the recipient it is about. If that is
                # not one of this owner's leads the notice is not ours and is
                # dropped here, unstored and unclassified.
                named = {a for a in (bounce or {}).get("recipients") or [] if a}
                if not named & addresses:
                    logger.info("smtp_inbox: delivery notice names no lead of "
                                "this owner; discarded",
                                account_id=str(account.id), uid=uid)
                    continue
            out.append(to_inbound(uid, uidvalidity, msg, bounce=bounce))
        return out
    finally:
        _close(conn)


def poll_account(session: Session, account: CustomSmtpAccount, *,
                 now: datetime | None = None, connect_fn=None) -> int:
    """Read one mailbox and route everything it holds. Returns how many
    messages were routed.

    The watermark advances per message, after that message is routed and
    committed, so a failure part-way through loses nothing and re-reads
    nothing (M-92). A mailbox that cannot be read records a COARSE reason on
    the row and returns 0 -- it is never deactivated: a send failure is what
    retires a mailbox (M-71), and an IMAP host that is wrong or unreachable
    must not stop that mailbox sending.
    """
    from app.workers.outreach_tasks import route_inbound_impl  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    account.last_poll_at = now
    try:
        inbound = fetch_replies(session, account,
                               since=account.last_read_at
                               or (now - timedelta(days=FIRST_POLL_DAYS)),
                               connect_fn=connect_fn)
    except ImapUnavailable as exc:
        account.imap_last_error = exc.reason[:200]
        session.commit()
        logger.warning("smtp_inbox: mailbox could not be read",
                       account_id=str(account.id), reason=exc.reason)
        return 0
    account.imap_last_error = None
    session.commit()

    handled = 0
    for msg in inbound:
        route_inbound_impl(session, msg, account)
        uid = (msg.raw or {}).get("imap_uid")
        validity = (msg.raw or {}).get("imap_uidvalidity")
        if isinstance(uid, int):
            account.imap_last_uid = uid
            account.imap_uidvalidity = validity
        account.last_read_at = now
        session.commit()
        handled += 1
    return handled


def pollable(session: Session) -> list[CustomSmtpAccount]:
    """Every mailbox the poll may read: active, not removed, still holding a
    credential. A removed mailbox has no password (migration 0122) and must
    never be connected to again."""
    return list(session.execute(
        select(CustomSmtpAccount).where(
            CustomSmtpAccount.is_active == True,  # noqa: E712
            CustomSmtpAccount.removed_at.is_(None),
            CustomSmtpAccount.smtp_password_ciphertext.isnot(None),
        ).order_by(CustomSmtpAccount.created_at)
    ).scalars())
