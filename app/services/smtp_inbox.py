"""Read the inbox of a custom SMTP mailbox over IMAP, so a reply, a bounce, an
out-of-office and an opt-out reach the SAME router Gmail replies use
(`outreach_tasks.route_inbound_impl`). Spec: docs/features/smtp-inbox-reading.md.

READ-ONLY. INBOX is opened with EXAMINE (`readonly=True`) and every fetch is
`BODY.PEEK`: nothing is flagged, moved, copied or deleted.

PRIVACY. Of each new message only a handful of header fields are read. A body is
fetched only for a reply to one of this owner's sends, mail from a lead this
owner has emailed, or a delivery report -- and a report is stored only when it
resolves to one of this owner's sends. Nothing else is stored, logged or classified.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import imaplib
import logging
import re
import ssl
import time
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from html.parser import HTMLParser

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.crypto import decrypt
from app.db.models import (ChannelType, CustomSmtpAccount, GmailAccount, InboundReply, Lead,
                           Message, Product, Strategy)
from app.integrations.gmail import GmailChannel
from app.integrations.outreach_base import InboundMessage
from app.services import email_threading, system_settings

logger = logging.getLogger(__name__)

FLAG = "smtp_inbox_reading_enabled"
RUN_BUDGET_SECONDS = 200            # the beat burst is 4 minutes; dispatch follows it
CLAIM = timedelta(minutes=10)       # one worker per mailbox (concurrency 2, overlapping beats)
LOOKBACK = timedelta(days=14)
MAX_HEADERS, MAX_ROUTED, HEADER_BATCH, BODY_CAP = 200, 25, 50, 262144
_HEADER_SPEC = ("(RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID IN-REPLY-TO "
                "REFERENCES CONTENT-TYPE AUTO-SUBMITTED X-FAILED-RECIPIENTS)])")
_AUTO_REPLY_HEADERS = GmailChannel._AUTO_REPLY_HEADERS   # what reply_authenticity reads
#: The Message-ID SmtpChannel.send writes: <messages.id@smtp_host>.
_OURS = re.compile(r"^<([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})@[^<>\s]+>$", re.I)
_DAEMONS = {"mailer-daemon", "postmaster", "mail-daemon"}
_IMAP_HOSTS = {"smtp.office365.com": "outlook.office365.com",
               "smtp-mail.outlook.com": "outlook.office365.com"}
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


class _Failed(Exception):
    """A poll failed for a reason safe to store: a coarse code, never server text."""


def imap_endpoint(account) -> tuple[str, int]:
    host = (account.imap_host or "").strip().lower()
    if not host:
        smtp = account.smtp_host.strip().lower()
        host = _IMAP_HOSTS.get(smtp) or ("imap." + smtp[5:] if smtp.startswith("smtp.") else smtp)
    return host, account.imap_port or 993


def poll_all(session: Session, now: datetime | None = None, *, clock=time.monotonic,
             budget: float = RUN_BUDGET_SECONDS) -> int:
    """Poll every active mailbox, longest-unpolled first; returns the replies newly
    routed. A failing mailbox never stops the next and never changes `is_active`."""
    now = now or datetime.now(timezone.utc)
    if not system_settings.get(session, FLAG):
        return 0
    deadline = clock() + budget
    box = CustomSmtpAccount
    due = (box.is_active.is_(True),
           or_(box.last_poll_at.is_(None), box.last_poll_at < now - CLAIM))
    ids = session.execute(select(box.id).where(*due).order_by(
        box.last_poll_at.asc().nulls_first(), box.created_at, box.id)).scalars().all()
    routed = 0
    for account_id in ids:
        if clock() >= deadline:
            break
        # Atomic claim: the UPDATE matches for exactly one of two racing workers.
        claimed = session.execute(
            update(box).where(box.id == account_id, *due).values(last_poll_at=now)
            .execution_options(synchronize_session=False)).rowcount
        session.commit()
        if claimed != 1:
            continue                                   # another worker has this mailbox
        try:
            account = session.get(box, account_id)
            new, done = _poll_mailbox(session, account, now, lambda: clock() >= deadline)
            account.imap_last_error, account.last_read_at = None, now
            session.commit()
        except Exception as exc:  # noqa: BLE001 -- fault isolation per mailbox
            session.rollback()
            code = _code(exc)
            session.execute(update(box).where(box.id == account_id).values(imap_last_error=code)
                            .execution_options(synchronize_session=False))
            session.commit()
            logger.warning("smtp_inbox_poll_failed mailbox_id=%s reason=%s error_type=%s",
                           account_id, code, type(exc).__name__)
            continue
        routed += done
        logger.info("smtp_inbox_poll mailbox_id=%s outcome=ok new=%s routed=%s",
                    account_id, new, done)
    return routed


def _code(exc: Exception) -> str:
    if isinstance(exc, _Failed):
        return str(exc)
    for kind, code in ((ssl.SSLError, "tls_failed"), (TimeoutError, "timeout"),
                       (OSError, "connect_failed"), (imaplib.IMAP4.error, "protocol_error")):
        if isinstance(exc, kind):
            return code
    return "internal_error"


def _ok(result) -> list:
    status, data = result
    if status != "OK":
        raise _Failed("protocol_error")
    return data or []


def _poll_mailbox(session: Session, account: CustomSmtpAccount, now: datetime,
                  expired) -> tuple[int, int]:
    try:
        password = decrypt(account.smtp_password_ciphertext)
    except Exception:  # noqa: BLE001
        raise _Failed("credential_decrypt_failed") from None
    host, port = imap_endpoint(account)
    conn = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=15)
    try:
        try:
            conn.login(account.smtp_username, password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise _Failed("auth_failed") from None
        _ok(conn.select("INBOX", readonly=True))
        return _read(session, conn, account, now, expired)
    finally:
        with contextlib.suppress(Exception):   # the work is already committed or rolled back
            conn.logout()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _number(response) -> int | None:
    value = (response[1] or [None])[0]
    return int(value) if value and value.strip().isdigit() else None


def _uids(conn, *criteria) -> list[int]:
    data = _ok(conn.uid("SEARCH", None, *criteria))
    return sorted(int(u) for u in (data[0] or b"").split()) if data else []


def _literals(data):
    """(uid, line, literal) per fetched message; `line` is what precedes AND follows the literal."""
    items = list(data or [])
    for i, item in enumerate(items):
        if isinstance(item, tuple):
            tail = items[i + 1] if i + 1 < len(items) and isinstance(items[i + 1], bytes) else b""
            line = item[0] + b" " + tail
            found = re.search(rb"UID (\d+)", line)
            if found:
                yield int(found.group(1)), line, item[1] or b""


def _read(session: Session, conn, account: CustomSmtpAccount, now: datetime,
          expired) -> tuple[int, int]:
    validity = _number(conn.response("UIDVALIDITY"))
    if validity is None:
        raise _Failed("protocol_error")                 # no watermark is safe without it
    if validity != account.imap_uidvalidity:
        # First poll, or the server renumbered the mailbox: start from a date.
        if account.imap_uidvalidity is None:
            first = session.execute(select(func.min(Message.sent_at)).where(
                Message.sender_ref == f"smtp:{account.id}")).scalar()
            since = max(_aware(first), now - LOOKBACK) if first else None
        else:
            since = _aware(account.last_read_at or now) - timedelta(days=1)
        uids = []
        if since is not None:
            day = since - timedelta(days=1)             # SINCE ignores time and zone
            uids = _uids(conn, "SINCE", f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}")
        if uids:
            last = uids[0] - 1
        else:                                           # nothing to read: start after the newest
            top = _number(conn.response("UIDNEXT"))
            last = top - 1 if top else max(_uids(conn, "ALL"), default=0)
        account.imap_uidvalidity, account.imap_last_uid = validity, last
        session.commit()
    else:
        last = account.imap_last_uid or 0
        uids = [u for u in _uids(conn, "UID", f"{last + 1}:*") if u > last]

    owned = (select(Lead.id).join(Strategy, Strategy.id == Lead.strategy_id)
             .join(Product, Product.id == Strategy.product_id)
             .where(Product.user_id == account.user_id))
    mailboxes = session.execute(select(CustomSmtpAccount.id, CustomSmtpAccount.email_address)
                                .where(CustomSmtpAccount.user_id == account.user_id)).all()
    gmail = session.execute(select(GmailAccount.email_address).where(
        GmailAccount.user_id == account.user_id)).scalars().all()
    own = {a.lower() for a in [*(a for _, a in mailboxes), *gmail] if a}
    refs = [f"smtp:{i}" for i, _ in mailboxes]
    new = handled = routed = 0
    uids = uids[:MAX_HEADERS]
    for start in range(0, len(uids), HEADER_BATCH):
        batch = ",".join(map(str, uids[start:start + HEADER_BATCH]))
        for uid, line, raw in sorted(_literals(_ok(conn.uid("FETCH", batch, _HEADER_SPEC)))):
            if expired() or handled >= MAX_ROUTED:
                session.commit()
                return new, routed
            new += 1
            headers = email.message_from_bytes(raw, policy=email.policy.default)
            match = _candidate(session, owned, own, headers)
            if match is not None:
                handled += 1
                routed += _ingest(session, conn, account, owned, refs, uid, line, match, now)
            account.imap_last_uid = uid     # only now: routed, or judged not ours
            if match is not None:
                session.commit()
        session.commit()
    return new, routed


def _h(msg, name: str) -> str:
    try:
        return str(msg.get(name) or "")
    except Exception:  # noqa: BLE001 -- a malformed header is an absent header
        return ""


def _our_message(session: Session, owned, message_id: str) -> Message | None:
    found = _OURS.match(message_id or "")
    if not found:
        return None
    return session.execute(select(Message).where(
        Message.id == uuid.UUID(found.group(1)), Message.rfc_message_id == message_id,
        Message.lead_id.in_(owned))).scalars().first()


def _candidate(session: Session, owned, own: set[str], headers):
    """Why this message may be opened -- ("dsn" | "message" | "address", send) -- or None."""
    raw_sender = parseaddr(_h(headers, "From"))[1].strip()
    sender = raw_sender.lower()
    if sender in own:
        return None
    if ("multipart/report" in _h(headers, "Content-Type").lower()
            or sender.split("@")[0] in _DAEMONS or _h(headers, "X-Failed-Recipients")):
        return "dsn", None
    ids = email_threading.message_ids(_h(headers, "In-Reply-To") + " " + _h(headers, "References"))
    for message_id in ids:
        message = _our_message(session, owned, message_id)
        if message is not None:
            return "message", message
    if sender and session.execute(
            select(Lead.id).join(Message, Message.lead_id == Lead.id)
            .where(Lead.email.in_({sender, raw_sender}), Lead.id.in_(owned),
                   Message.channel == ChannelType.EMAIL, Message.sent_at.isnot(None))).first():
        return "address", None
    return None


def _ingest(session: Session, conn, account: CustomSmtpAccount, owned, refs: list[str], uid: int,
            line: bytes, match: tuple[str, Message | None], now: datetime) -> int:
    from app.workers import outreach_tasks  # noqa: PLC0415 -- the router lives with the tasks

    kind, message = match
    data = _ok(conn.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{BODY_CAP}>)"))
    raw = next((literal for _, _, literal in _literals(data)), b"")
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    if kind == "dsn":
        message = _dsn_message(session, account, owned, msg, raw, now)
        if message is None:
            return 0                                    # not provably ours: never stored
    stamp = imaplib.Internaldate2tuple(line)
    auto = {name: _h(msg, name) for name in _AUTO_REPLY_HEADERS if _h(msg, name)}
    sender = parseaddr(_h(msg, "From"))[1].strip() or _h(msg, "From")
    inbound = InboundMessage(
        provider_message_id=f"imap:{uid}", thread_ref=None,
        from_address=sender.replace("\x00", "")[:320], to_address=account.email_address,
        subject=_h(msg, "Subject").replace("\x00", "")[:500], body=_text(msg),
        received_at=datetime.fromtimestamp(time.mktime(stamp), timezone.utc) if stamp else now,
        raw={"headers": auto} if auto else {},
        rfc_message_id=email_threading.clean_message_id(_h(msg, "Message-ID")),
        rfc_references=email_threading.clean_references(_h(msg, "References"),
                                                        _h(msg, "In-Reply-To")))
    stored = _stored(session, refs, inbound)
    outreach_tasks.route_inbound_impl(session, inbound, account, matched_message=message,
                                      stored=stored)
    row = stored or _stored(session, refs, inbound)
    logger.info("smtp_inbox_reply_routed mailbox_id=%s reply_id=%s classification=%s "
                "matched_by=%s resumed=%s", account.id, row.id if row else None,
                row.classification if row else None, kind, stored is not None)
    return 0 if stored else 1


def _stored(session: Session, refs: list[str], inbound: InboundMessage) -> InboundReply | None:
    """The reply row an earlier run already committed for this message, if any."""
    query = select(InboundReply).where(InboundReply.account_ref.in_(refs))
    if inbound.rfc_message_id:
        query = query.where(InboundReply.rfc_message_id == inbound.rfc_message_id)
    else:
        query = query.where(InboundReply.from_address == inbound.from_address,
                            InboundReply.received_at == inbound.received_at)
    return session.execute(query.order_by(InboundReply.created_at)).scalars().first()


def _dsn_message(session: Session, account: CustomSmtpAccount, owned, msg, raw: bytes,
                 now: datetime) -> Message | None:
    """The send a delivery report is about, or None when that cannot be shown."""
    fields: dict[str, str] = {}
    for part in msg.walk():
        if part.get_content_type() == "message/delivery-status" and part.is_multipart():
            for block in part.get_payload():
                for name in ("Action", "Final-Recipient", "Original-Recipient"):
                    if _h(block, name):
                        fields.setdefault(name, _h(block, name))
    action = fields.get("Action", "").strip().lower()
    listed = _h(msg, "X-Failed-Recipients")
    if action != "failed" and (action or not listed):
        return None                                     # delayed, relayed, or no failure stated
    body = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[-1]
    original = re.search(rb"(?im)^message-id:\s*(<[^<>\s]+>)", body)
    if original:                                        # ours, or somebody else's bounce
        return _our_message(session, owned, original.group(1).decode("ascii", "replace"))
    recipient = parseaddr((fields.get("Final-Recipient") or fields.get("Original-Recipient")
                           or listed).split(";")[-1])[1].strip()
    if not recipient:
        return None
    return session.execute(
        select(Message).join(Lead, Lead.id == Message.lead_id)
        .where(Lead.email.in_({recipient, recipient.lower()}), Lead.id.in_(owned),
               Message.sender_ref == f"smtp:{account.id}", Message.sent_at >= now - LOOKBACK)
        .order_by(Message.sent_at.desc())).scalars().first()


class _HtmlText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in ("script", "style")

    def handle_endtag(self, tag):
        self.hidden -= tag in ("script", "style") and self.hidden > 0

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(data)


def _text(msg) -> str:
    """The human-readable first part as text. Never raises on a bad charset or broken MIME."""
    try:
        part = msg.get_body(preferencelist=("plain", "html")) or msg
    except Exception:  # noqa: BLE001
        part = msg
    try:
        text = part.get_content()
    except Exception:  # noqa: BLE001
        payload = None if part.is_multipart() else part.get_payload(decode=True)
        text = (payload or b"").decode("utf-8", "replace")
    if not isinstance(text, str):
        text = ""
    if part.get_content_type() == "text/html":
        parser = _HtmlText()
        with contextlib.suppress(Exception):
            parser.feed(text)
        text = "".join(parser.out)
    return text.replace("\x00", "").strip()[:BODY_CAP]
