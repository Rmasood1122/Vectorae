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
    because the email it is about is only named in the body, and DISCARDED
    without being stored when that is not one Vectorae sent for this owner.

Every other message is never downloaded, so it can never be stored, counted
or sent to a model.

CREDENTIALS. IMAP logs in with the SMTP username and password: there is no
second credential column (see `CustomSmtpAccount`). The password is read
through `app.core.crypto.decrypt`, held in a local, and never logged.

Spec: docs/features/smtp-inbox-reading.md, docs/features/reply-and-bounce-reading.md
"""

from __future__ import annotations

import email
import imaplib
import re
import time
from datetime import datetime, timedelta, timezone
from email.message import Message as EmailMessageType
from email.utils import parsedate_to_datetime, parseaddr

from celery.exceptions import SoftTimeLimitExceeded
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
from app.services import delivery_status
from app.services.delivery_status import header, part_text
from app.services.delivery_status import is_mail_system as is_mailer_daemon
from app.services.delivery_status import read as _dsn_details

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

#: At most this many UIDs, and this many seconds, for one mailbox in one poll.
#: The rest is read by the next poll: every message that was LOOKED AT moves the
#: cursor, wanted or not, so unrelated mail is passed once and never hides what
#: is behind it.
MAX_UIDS_PER_POLL = 1000
POLL_SECONDS = 60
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

_MSG_ID = re.compile(r"<[^<>\s]{1,500}>")
#: RFC 5530 response codes for a server that cannot answer just now.
_TRY_LATER = re.compile(r"\[(?:UNAVAILABLE|INUSE|LIMIT|SERVERBUG)\]", re.I)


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
    except Exception as exc:
        _close(conn)
        # A dropped connection or "try again later" is not a refused password,
        # and the owner must not be told to change one.
        busy = isinstance(exc, (OSError, imaplib.IMAP4.abort)) or _TRY_LATER.search(str(exc))
        raise ImapUnavailable(ERROR_CONNECT if busy else ERROR_LOGIN) from None
    return conn


def connect(account: CustomSmtpAccount):
    """Log in and SELECT INBOX **read-only**, returning the live connection.

    Read-only is load-bearing: this is the user's real mailbox, so the poll
    must not mark their mail \\Seen or move it. Tests replace this function.
    """
    try:
        conn = login(account)
    except ImapUnavailable as exc:
        # The task ran out of time while connecting: that says nothing about
        # this server. (`login` itself stays as it is: a send files its copy
        # through it, and must not fail for it.)
        if isinstance(exc.__context__, SoftTimeLimitExceeded):
            raise exc.__context__ from None
        raise
    try:
        status, _ = conn.select(MAILBOX, readonly=True)
        if status != "OK":
            raise ImapUnavailable(ERROR_SELECT)
    except (ImapUnavailable, SoftTimeLimitExceeded):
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
    return set(_MSG_ID.findall(f"{header(headers, 'In-Reply-To')} "
                               f"{header(headers, 'References')}"))


def _is_dsn(headers: EmailMessageType) -> bool:
    """A delivery-status notification, by RFC 3464's own content type or by a
    daemon sender. Either is enough to FETCH it; keeping it still depends on
    the email or the recipient it names being one of the owner's."""
    content_type = header(headers, "Content-Type").lower()
    if "multipart/report" in content_type and "delivery-status" in content_type:
        return True
    return is_mailer_daemon(header(headers, "From"))


def notice_is_ours(session: Session, account, bounce: dict | None,
                   addresses: set[str]) -> bool:
    """Whether a delivery notice is about an email Vectorae sent for this owner:
    it names a lead's address, or it returns an email with our own Message-ID
    (an address that forwards is reported under the address it forwards to)."""
    named = {a for a in (bounce or {}).get("recipients") or [] if a}
    original = (bounce or {}).get("original_message_id")
    return bool(named & addresses) or bool(
        _our_message_ids(session, account, {original} if original else set()))


def _body_text(msg: EmailMessageType) -> str:
    """The message's text, preferring text/plain; an email that is only HTML is
    turned into text, or a one-word "stop" would be lost among its tags. An
    attachment is never decoded, an attached email included: only the sender's
    own inline text is read."""
    plain = html = ""
    for part in delivery_status.own_parts(msg):
        if part is not msg and part.get_filename():
            continue
        ctype = part.get_content_type()
        if ctype == "text/plain" and not plain:
            plain = part_text(part)
        elif ctype == "text/html" and not html:
            html = part_text(part)
        elif ctype == "message/delivery-status" and not plain:
            plain = part_text(part)
    if plain.strip() or not html:
        return plain
    from app.services.safe_fetch import html_to_text  # noqa: PLC0415

    return html_to_text(html)[1] or html


_AUTO_REPLY_HEADERS = ("auto-submitted", "x-autoreply", "x-autorespond",
                       "x-auto-response-suppress", "precedence", "x-mailer")


def _received_at(headers: EmailMessageType) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(header(headers, "Date"))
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

    _, from_addr = parseaddr(header(msg, "From"))
    _, to_addr = parseaddr(header(msg, "To"))
    raw: dict = {"imap_uid": uid, "imap_uidvalidity": uidvalidity}
    auto = {name: header(msg, name) for name in _AUTO_REPLY_HEADERS if msg.get(name)}
    if auto:
        raw["headers"] = auto
    references = header(msg, "References") or None
    in_reply_to = header(msg, "In-Reply-To") or None
    if bounce:
        raw["bounce"] = bounce
        # A DSN carries no In-Reply-To of its own, so the original message's
        # own id -- taken from the message the notice embeds -- is what lets
        # the router find the send that bounced and mark it BOUNCED.
        in_reply_to = in_reply_to or bounce.get("original_message_id")
    return InboundMessage(
        provider_message_id=provider_message_id or f"imap:{uidvalidity or 0}:{uid}",
        thread_ref=thread_ref,
        from_address=from_addr or header(msg, "From"),
        to_address=to_addr or None,
        subject=header(msg, "Subject") or None,
        body=(_body_text(msg) or "")[:MAX_BODY_CHARS],
        received_at=_received_at(msg),
        raw=raw,
        rfc_message_id=email_threading.clean_message_id(header(msg, "Message-ID")),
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
delivery_notice_details = delivery_status.read
referenced_message_ids = _referenced_ids
emailed_addresses = _emailed_addresses
our_message_ids = _our_message_ids
body_text = _body_text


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


def _command(conn, reason: str, *args) -> list:
    """One UID command. A server that drops the line or refuses is a mailbox we
    cannot read now, never a message to pass over."""
    try:
        status, data = conn.uid(*args)
    except (OSError, imaplib.IMAP4.error):
        raise ImapUnavailable(ERROR_CONNECT) from None
    if status != "OK":
        raise ImapUnavailable(reason)
    return data or []


def _search_uids(conn, account: CustomSmtpAccount, uidvalidity: int | None,
                 since: datetime) -> list[int]:
    """The UIDs to consider, oldest first.

    The watermark is used only when the server's UIDVALIDITY still matches the
    one it was taken under (RFC 3501 2.3.1.1); otherwise every UID the server
    holds has been renumbered and the poll falls back to a date window. The
    router drops what was handled before, so a window that overlaps is safe.
    """
    fresh = (account.imap_last_uid is None or uidvalidity is None
             or account.imap_uidvalidity != uidvalidity)
    criteria = (["SINCE", since.strftime("%d-%b-%Y")] if fresh
                else ["UID", f"{int(account.imap_last_uid) + 1}:*"])
    data = _command(conn, ERROR_SELECT, "SEARCH", None, *criteria)
    uids: list[int] = []
    for chunk in data:
        for token in (chunk.decode() if isinstance(chunk, bytes) else str(chunk)).split():
            try:
                uids.append(int(token))
            except ValueError:
                continue
    floor = 0 if fresh else int(account.imap_last_uid)
    # `UID n:*` always returns at least one UID even when none is above n.
    return sorted(u for u in set(uids) if u > floor)


def _fetch(conn, uid: int, section: str) -> bytes | None:
    """The bytes, or None when the message is no longer there."""
    for item in _command(conn, ERROR_CONNECT, "FETCH", str(uid), f"(BODY.PEEK[{section}])"):
        if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes):
            return item[1]
    return None


def _read_one(session: Session, account: CustomSmtpAccount, conn, uid: int,
              uidvalidity: int | None, addresses: set[str]) -> InboundMessage | None:
    """One message, or None when it is not this owner's business."""
    header_bytes = _fetch(conn, uid, "HEADER")
    if not header_bytes:
        return None
    headers = email.message_from_bytes(header_bytes)
    _, sender = parseaddr(header(headers, "From"))
    sender = (sender or "").strip().lower()
    dsn = _is_dsn(headers)
    ours = bool(sender and sender in addresses) or bool(
        _our_message_ids(session, account, _referenced_ids(headers)))
    if not (ours or dsn):
        return None           # never downloaded, so never stored or classified
    full = _fetch(conn, uid, "")
    if not full:
        return None
    msg = email.message_from_bytes(full)
    bounce = _dsn_details(msg) if dsn else None
    if dsn and not ours and not notice_is_ours(session, account, bounce, addresses):
        # Fetched only to read which email it is about. Not one of ours, so it
        # is dropped here, unstored and unclassified.
        logger.info("smtp_inbox: delivery notice is not about an email of this owner; "
                    "discarded", account_id=str(account.id), uid=uid)
        return None
    return to_inbound(uid, uidvalidity, msg, bounce=bounce)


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
        uids = _search_uids(conn, account, uidvalidity, window)[:MAX_UIDS_PER_POLL]
        addresses = _emailed_addresses(session, account) if uids else set()
        found = (_read_one(session, account, conn, uid, uidvalidity, addresses)
                 for uid in uids)
        return [inbound for inbound in found if inbound is not None]
    finally:
        _close(conn)


def find_test_reply(account: CustomSmtpAccount, *, sender: str, token: str,
                    connect_fn=None) -> dict | None:
    """The mailbox-test reply from `sender` with `token` in its subject, or None
    while it is not in the inbox (app/services/mailbox_round_trip.py).

    Same login, same folder and same readers as the poll, so a yes means the
    poll can read this mailbox too. The watermark is not touched. Raises
    ImapUnavailable when the mailbox cannot be read."""
    conn = (connect_fn or connect)(account)
    try:
        found = _command(conn, ERROR_SELECT, "SEARCH", None, "HEADER", "SUBJECT", token)
        uids = [int(u) for chunk in found
                for u in (chunk.decode() if isinstance(chunk, bytes) else str(chunk)).split()
                if u.isdigit()]
        for uid in sorted(uids, reverse=True)[:5]:
            headers = email.message_from_bytes(_fetch(conn, uid, "HEADER") or b"")
            if (token not in header(headers, "Subject")
                    or parseaddr(header(headers, "From"))[1].lower() != sender.lower()):
                continue
            msg = email.message_from_bytes(_fetch(conn, uid, "") or b"")
            if token in _body_text(msg):
                return {"message_id": header(msg, "Message-ID"),
                        "references": header(msg, "References")}
        return None
    finally:
        _close(conn)


def _window_start(account: CustomSmtpAccount, now: datetime) -> datetime:
    """Where a poll without a usable watermark starts. A day before the last
    complete read: SINCE compares calendar dates in the SERVER's time zone."""
    if account.last_read_at is None:
        return now - timedelta(days=FIRST_POLL_DAYS)
    return account.last_read_at - timedelta(days=1)


def poll_account(session: Session, account: CustomSmtpAccount, *,
                 now: datetime | None = None, connect_fn=None) -> int:
    """Read one mailbox and route what it holds. Returns how many messages were
    routed.

    One message at a time: read, route, move the watermark, commit. Mail that is
    not ours moves it too, so a busy inbox cannot hide a reply. A poll that dies
    half-way has lost nothing and repeats nothing. A single message that fails
    keeps the watermark in front of itself while the ones behind it are still
    handled; the router recognises those when they are read again.

    A mailbox that cannot be read records a COARSE reason on the row and tells
    its owner -- it is never deactivated: a send failure is what retires a
    mailbox (M-71), and an IMAP host that is wrong or unreachable must not stop
    that mailbox sending.
    """
    from app.services import mailbox_unreadable  # noqa: PLC0415
    from app.workers import outreach_tasks  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    account_id = account.id
    since = _window_start(account, now)
    account.last_poll_at = now
    account.last_read_at = account.last_read_at or since
    session.commit()          # first, so a mailbox that hangs is not first again
    deadline = time.monotonic() + POLL_SECONDS
    handled = 0
    conn = None
    try:
        conn = (connect_fn or connect)(account)
        uidvalidity = _uidvalidity(conn)
        uids = _search_uids(conn, account, uidvalidity, since)
        # Without a UIDVALIDITY no cursor survives the session: read it all.
        batch = uids if uidvalidity is None else uids[:MAX_UIDS_PER_POLL]
        addresses = _emailed_addresses(session, account) if uids else set()
        held = False
        for uid in batch:
            if uidvalidity is not None and time.monotonic() > deadline:
                break
            try:
                inbound = _read_one(session, account, conn, uid, uidvalidity, addresses)
                if inbound is not None and outreach_tasks.route_inbound_impl(
                        session, inbound, account) != outreach_tasks.ALREADY_ROUTED:
                    handled += 1
            except (ImapUnavailable, SoftTimeLimitExceeded):
                raise
            except Exception as exc:  # noqa: BLE001 -- one message, not the mailbox
                session.rollback()
                logger.error("smtp_inbox: message could not be handled",
                             account_id=str(account_id), uid=uid,
                             error_type=type(exc).__name__)
                if not mailbox_unreadable.give_up("smtp", account, uid):
                    held = True
            if not held:
                account.imap_last_uid, account.imap_uidvalidity = uid, uidvalidity
                session.commit()
        else:
            if not held and len(batch) == len(uids):
                account.last_read_at = now
    except ImapUnavailable as exc:
        session.rollback()
        account.imap_last_error = exc.reason[:200]
        session.commit()
        logger.warning("smtp_inbox: mailbox could not be read",
                       account_id=str(account_id), reason=exc.reason)
        mailbox_unreadable.failed("smtp", account, exc.reason)
        return handled
    finally:
        if conn is not None:
            _close(conn)
    account.imap_last_error = None
    session.commit()
    mailbox_unreadable.recovered("smtp", account_id)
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
