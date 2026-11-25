"""Read the inbox of a custom SMTP mailbox over IMAP, so a reply, a bounce, an
out-of-office and an opt-out reach the SAME router Gmail replies use
(`outreach_tasks.route_inbound_impl`). Spec: docs/features/smtp-inbox-reading.md.

READ-ONLY. INBOX is opened with EXAMINE (`readonly=True`) and every fetch is
`BODY.PEEK`: nothing is flagged, moved, copied or deleted.

PRIVACY. Of each new message only a handful of header fields are read. A body is
fetched only for a reply to one of this owner's sends, mail from a lead this
owner has emailed, or a delivery report -- and a report is stored only when it
resolves to one of this owner's sends. Nothing else is stored, logged or classified.

HOSTILE INPUT. Sign-up is open and the IMAP host is the user's, so the server is
untrusted and so is every message. The host must resolve to public addresses
only; what is read is capped in bytes and in wall-clock time (_Guard); a message
that cannot be parsed is skipped, not retried for ever; and a delivery report is
believed only for its structure -- its text never chooses an outcome.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import imaplib
import ipaddress
import logging
import re
import socket
import ssl
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from html.parser import HTMLParser

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.crypto import decrypt
from app.db.models import (ChannelType, CustomSmtpAccount, GmailAccount, InboundReply, Lead,
                           Message, Outcome, OutcomeEvent, Product, Strategy)
from app.integrations.gmail import GmailChannel
from app.integrations.outreach_base import InboundMessage
from app.services import email_threading, system_settings

logger = logging.getLogger(__name__)

FLAG = "smtp_inbox_reading_enabled"
RUN_BUDGET_SECONDS = 200            # the beat burst is 4 minutes; dispatch follows it
CLAIM = timedelta(minutes=10)       # one worker per mailbox (concurrency 2, overlapping beats)
LOOKBACK = timedelta(days=14)
MAX_HEADERS, MAX_ROUTED, HEADER_BATCH, BODY_CAP = 200, 25, 50, 262144
MAX_DSN_FETCHES = 25                # delivery-report bodies opened per mailbox per run
HEADER_CAP = 65536                  # one message's header literal, on the wire
HEADER_PARSE_CAP = 8192             # ...and how much of it is ever looked at
VALUE_CAP = 1024                    # characters kept of any one header value
MAX_UNPROVEN_BOUNCES = 3            # recipient-only bounces accepted per mailbox per run
MAX_CONNECTION_BYTES = 24 * 1024 * 1024   # everything one connection may send us
MAX_MESSAGE_BYTES = 25 * 1024 * 1024      # RFC822.SIZE above this: never opened
MAILBOX_SOFT_SECONDS, MAILBOX_SECONDS = 45, 60   # stop between messages / cut the socket
MAX_ATTEMPTS = 3                    # sweeps a message may fail to route before it is skipped
BACKOFF = timedelta(hours=24)       # a refused login is not retried every sweep (lockout)
_BACKOFF_CODES = ("auth_failed", "host_not_allowed", "no_inbox")
_HEADER_SPEC = ("(RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID IN-REPLY-TO "
                "REFERENCES CONTENT-TYPE AUTO-SUBMITTED)])")
_AUTO_REPLY_HEADERS = GmailChannel._AUTO_REPLY_HEADERS   # what reply_authenticity reads
#: The Message-ID SmtpChannel.send writes: <messages.id@smtp_host>.
_OURS = re.compile(r"^<([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})@[^<>\s]+>$", re.I)
_DAEMONS = {"mailer-daemon", "postmaster", "mail-daemon"}
#: The ONLY SMTP hosts whose IMAP host is derived; any other host is read where it sends.
_IMAP_HOSTS = {"smtp.office365.com": "outlook.office365.com",
               "smtp-mail.outlook.com": "outlook.office365.com",
               "smtp.gmail.com": "imap.gmail.com",
               **{f"smtp{pro}.zoho.{tld}": f"imap{pro}.zoho.{tld}"
                  for pro, tld in (("", "com"), ("pro", "com"), ("", "eu"), ("pro", "eu"),
                                   ("", "in"), ("pro", "in"), ("", "com.au"))}}
_NO_INBOX = {"smtp-relay.gmail.com"}            # a relay: there is no mailbox to read
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_FACT_HEADERS = ("from", "content-type", "in-reply-to", "references", "message-id")
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


class _Failed(Exception):
    """A poll failed for a reason safe to store: a coarse code, never server text."""


class _Skip(Exception):
    """This message cannot be parsed. Deterministic, so it is skipped for good."""


class _MessageFailed(Exception):
    """This message could not be routed (or broke the connection). Retried on
    the next sweep, MAX_ATTEMPTS times, then skipped."""

    def __init__(self, uid: int, code: str) -> None:
        super().__init__(code)
        self.uid, self.code = uid, code


class _Deferred(Exception):
    """Over this run's allowance of recipient-only bounces: left where it is, for the next."""


class _Stats:
    def __init__(self) -> None:
        self.new = self.routed = self.skipped = self.dsn = self.dsn_skipped = self.unproven = 0
        self.failed: tuple[int, str] | None = None


def imap_endpoint(account) -> tuple[str, int]:
    """Where to read: the `imap_host` the user named, else the IMAP host of a provider
    known by name, else the SMTP host itself. `smtp.<x>` is never guessed into
    `imap.<x>`: under a suffix anyone can register (herokuapp.com, github.io, uk.com)
    that host is a stranger's, and it would be handed the mailbox's password."""
    host = (account.imap_host or "").strip().lower().rstrip(".")
    if not host:
        host = account.smtp_host.strip().lower().rstrip(".")
        if host in _NO_INBOX:
            raise _Failed("no_inbox")
        host = _IMAP_HOSTS.get(host, host)
    return host, account.imap_port or 993


def _safe_address(host: str, port: int) -> str:
    """The address to connect to, once EVERY address the name resolves to is
    public. The caller connects to this address, not to the name, so a second
    DNS answer cannot differ from the one that was checked."""
    try:
        found = [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        raise _Failed("connect_failed") from None
    for address in found:
        ip = ipaddress.ip_address(address.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        # is_global alone is not enough: Python calls 224.0.0.1 global.
        if (not ip.is_global or ip.is_multicast or ip.is_loopback or ip.is_link_local
                or ip.is_private or ip.is_unspecified or ip.is_reserved):
            raise _Failed("host_not_allowed")
    if not found:
        raise _Failed("connect_failed")
    return found[0]


class _Guard:
    """Bounds what a server can make this process read. The size asked for in
    a FETCH is only a request: imaplib allocates whatever literal the server
    announces. Mixed in ahead of the imaplib class."""

    max_literal = HEADER_CAP
    timed_out = False
    _left = MAX_CONNECTION_BYTES
    _timer: threading.Timer | None = None

    def _spend(self, size: int) -> None:
        self._left -= size
        if self._left < 0:
            raise _Failed("response_too_large")

    def read(self, size):
        if size > self.max_literal:               # refused BEFORE anything is allocated
            raise _Failed("response_too_large")
        self._spend(size)
        return super().read(size)

    def readline(self):
        line = super().readline()
        self._spend(len(line))
        return line

    def shutdown(self):
        if self._timer is not None:
            self._timer.cancel()
        super().shutdown()


def _watchdog(conn, sock, seconds: float) -> threading.Timer:
    """Cut the socket after `seconds` of wall clock. A socket timeout is per
    recv, so a server dripping one byte at a time would otherwise hold the task."""
    def fire() -> None:
        conn.timed_out = True
        with contextlib.suppress(OSError):
            socket.socket.shutdown(sock, socket.SHUT_RDWR)   # below TLS: the reader sees EOF

    timer = threading.Timer(seconds, fire)
    timer.daemon = True
    timer.start()
    return timer


class _GuardedImap(_Guard, imaplib.IMAP4_SSL):
    def __init__(self, host: str, address: str, port: int, seconds: float) -> None:
        self._address, self._seconds = address, seconds
        try:
            super().__init__(host, port, ssl_context=ssl.create_default_context(), timeout=15)
        except BaseException:
            if self._timer is not None:
                self._timer.cancel()
            if self.timed_out:                  # cut by the watchdog, whatever the socket said
                raise _Failed("timeout") from None
            raise

    def _create_socket(self, timeout):
        # TCP to the address that was validated; TLS (SNI, certificate) for the name.
        raw = socket.create_connection((self._address, self.port), timeout)
        sock = self.ssl_context.wrap_socket(raw, server_hostname=self.host,
                                            do_handshake_on_connect=False)
        self._timer = _watchdog(self, sock, self._seconds)
        try:
            sock.do_handshake()
        except BaseException:
            self._timer.cancel()
            sock.close()
            raise
        return sock


@contextlib.contextmanager
def _tolerate():
    """Swallow what a hostile server or message can raise -- never the task's time limit."""
    try:
        yield
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001, S110
        pass


def _connect(host: str, address: str, port: int, seconds: float):
    return _GuardedImap(host, address, port, seconds)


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
           or_(box.last_poll_at.is_(None), box.last_poll_at < now - CLAIM),
           # A refused login or host waits a day: retrying every sweep risks a
           # provider lockout, which would stop SENDING from that mailbox too.
           or_(box.imap_last_error.is_(None), box.imap_last_error.notin_(_BACKOFF_CODES),
               box.last_poll_at < now - BACKOFF))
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
        prior = _prior(session.get(box, account_id))
        try:
            account = session.get(box, account_id)
            stop_at = min(deadline, clock() + MAILBOX_SOFT_SECONDS)
            stats = _poll_mailbox(session, account, now, lambda: clock() >= stop_at, prior)
            account.last_read_at = now
            account.imap_last_error = (_attempt(prior, *stats.failed) if stats.failed
                                       else "message_skipped" if stats.skipped else None)
            session.commit()
        except SoftTimeLimitExceeded:
            session.rollback()         # the TASK is out of time: not this mailbox's fault
            raise
        except Exception as exc:  # noqa: BLE001 -- fault isolation per mailbox
            session.rollback()
            code = _code(exc)
            stored = _attempt(prior, exc.uid, code) if isinstance(exc, _MessageFailed) else code
            session.execute(update(box).where(box.id == account_id).values(imap_last_error=stored)
                            .execution_options(synchronize_session=False))
            session.commit()
            logger.warning("smtp_inbox_poll_failed mailbox_id=%s reason=%s error_type=%s",
                           account_id, code, type(exc).__name__)
            continue
        routed += stats.routed
        logger.info("smtp_inbox_poll mailbox_id=%s outcome=ok new=%s routed=%s skipped=%s "
                    "dsn_skipped=%s", account_id, stats.new, stats.routed, stats.skipped,
                    stats.dsn_skipped)
    return routed


def _prior(account) -> tuple[int, int] | None:
    """(uid, attempts) of the message that failed on the last sweep. Kept in
    `imap_last_error` ("<code> uid=<n> attempt=<k>"): there is no column for it."""
    text = (account and account.imap_last_error) or ""
    found = re.fullmatch(r"\w+ uid=(\d+) attempt=(\d+)", text)
    return (int(found.group(1)), int(found.group(2))) if found else None


def _attempt(prior: tuple[int, int] | None, uid: int, code: str) -> str:
    return f"{code} uid={uid} attempt={prior[1] + 1 if prior and prior[0] == uid else 1}"


def _code(exc: Exception) -> str:
    if isinstance(exc, _Failed):
        return str(exc)
    if isinstance(exc, _MessageFailed):
        return exc.code.removesuffix("_fatal")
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


def _poll_mailbox(session: Session, account: CustomSmtpAccount, now: datetime, expired,
                  prior: tuple[int, int] | None = None) -> _Stats:
    try:
        password = decrypt(account.smtp_password_ciphertext)
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001
        raise _Failed("credential_decrypt_failed") from None
    host, port = imap_endpoint(account)
    conn = _connect(host, _safe_address(host, port), port, MAILBOX_SECONDS)
    try:
        try:
            conn.login(account.smtp_username, password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise _Failed("auth_failed") from None
        _ok(conn.select("INBOX", readonly=True))
        stats = _read(session, conn, account, now, expired, prior)
        try:
            conn.logout()                       # the work is already committed
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # noqa: BLE001 -- a goodbye that failed must still release
            with _tolerate():                   # the watchdog timer and the socket
                conn.shutdown()
        return stats
    except BaseException as exc:
        # No LOGOUT: after a refused literal the stream is out of step, and a
        # polite goodbye would read whatever the server chose to send next.
        with _tolerate():
            conn.shutdown()
        if conn.timed_out and not isinstance(exc, (_Failed, _MessageFailed)):
            raise _Failed("timeout") from None
        raise


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _number(response) -> int | None:
    value = (response[1] or [None])[0]
    return int(value) if value and value.strip().isdigit() else None


def _uids(conn, *criteria) -> list[int]:
    data = _ok(conn.uid("SEARCH", None, *criteria))
    return sorted(int(u) for u in (data[0] or b"").split()) if data else []


def _literals(data):
    """(uid, line, literal) per fetched message; `line` is what precedes AND follows the
    literal. The literal is None when the server answered without one (NIL, a quoted
    string). A UID that has left the mailbox is answered with nothing at all: imaplib
    returns `[None]`, which yields nothing here."""
    items = list(data or [])
    for i, item in enumerate(items):
        if isinstance(item, tuple):
            tail = items[i + 1] if i + 1 < len(items) and isinstance(items[i + 1], bytes) else b""
            line, literal = item[0] + b" " + tail, item[1] or b""
        elif isinstance(item, bytes) and not (i and isinstance(items[i - 1], tuple)):
            line, literal = item, None                  # not the tail of the literal before it
        else:
            continue
        found = re.search(rb"UID (\d+)", line)
        if found:
            yield int(found.group(1)), line, literal


def _read(session: Session, conn, account: CustomSmtpAccount, now: datetime, expired,
          prior: tuple[int, int] | None) -> _Stats:
    stats = _Stats()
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
    uids = uids[:MAX_HEADERS]
    done: set[int] = set()

    def advance() -> None:
        """The watermark passes a message only once it and every one before
        it is routed or positively judged -- never one that is merely skipped over."""
        for uid in uids:
            if uid not in done:
                break
            if uid > (account.imap_last_uid or 0):
                account.imap_last_uid = uid
        session.commit()

    def skip(uid: int, why: str) -> None:
        stats.skipped += 1
        done.add(uid)
        logger.warning("smtp_inbox_message_skipped mailbox_id=%s uid=%s error_type=%s",
                       account.id, uid, why)

    def failed(exc: _MessageFailed) -> None:
        """Retried next sweep (MAX_ATTEMPTS times); the messages behind it go on."""
        session.rollback()
        if stats.failed or exc.code == "response_too_large_fatal":
            raise exc                                   # a second one: not this message's fault
        stats.failed = (exc.uid, exc.code)
        logger.warning("smtp_inbox_message_failed mailbox_id=%s uid=%s reason=%s",
                       account.id, exc.uid, exc.code)

    for start in range(0, len(uids), HEADER_BATCH):
        chunk = uids[start:start + HEADER_BATCH]
        conn.max_literal = HEADER_CAP
        fetched = _literals(_ok(conn.uid("FETCH", ",".join(map(str, chunk)), _HEADER_SPEC)))
        plan = []
        seen = set()
        for uid, line, raw in sorted(fetched, key=lambda item: item[0]):
            if uid not in chunk or uid in seen:
                continue                                # not asked for: the server's invention
            if expired():
                advance()                               # what was judged is never re-read
                return stats
            seen.add(uid)
            stats.new += 1
            match = facts = None
            if not raw:
                # Answered, but with no header to judge (NIL, "", {0}). It cannot be
                # judged later either, so it is passed -- counted and logged, not silent.
                skip(uid, "no_header")
            elif prior and prior[0] == uid and prior[1] >= MAX_ATTEMPTS:
                skip(uid, "attempts_exhausted")
            else:
                try:
                    facts = _header_facts(raw)
                except SoftTimeLimitExceeded:
                    raise
                except Exception as exc:  # noqa: BLE001 -- deterministic: skipped for good
                    skip(uid, type(exc).__name__)
            try:
                match = facts and _candidate(session, owned, own, facts)
                if facts and match is None:
                    done.add(uid)                       # positively judged not ours
            except SoftTimeLimitExceeded:
                raise
            except Exception:  # noqa: BLE001 -- the database refusing a value, an outage
                failed(_MessageFailed(uid, "judge_failed"))
            if match:
                # Replies and opt-outs before delivery reports: a flood of
                # report-shaped junk must not use up the run before them.
                plan.append((match[0] == "dsn", uid, line, match))
            advance()                                   # per header: a deadline keeps it
        for uid in sorted(set(chunk) - seen):
            # Searched for and then not answered at all: gone from the mailbox since,
            # or withheld. It cannot be judged, so it is passed -- but never silently.
            stats.new += 1
            skip(uid, "no_answer")
        for is_dsn, uid, line, match in sorted(plan, key=lambda item: item[:2]):
            if expired() or stats.routed >= MAX_ROUTED:
                advance()
                return stats
            size = re.search(rb"RFC822\.SIZE (\d+)", line)
            if size and int(size.group(1)) > MAX_MESSAGE_BYTES:
                skip(uid, "too_large")
            elif is_dsn and stats.dsn >= MAX_DSN_FETCHES:
                stats.dsn_skipped += 1                  # unread: replies matter more than these
                done.add(uid)
            else:
                stats.dsn += is_dsn
                try:
                    stats.routed += _ingest(session, conn, account, owned, refs, uid, line,
                                            match, now, stats)
                    done.add(uid)
                except _Skip as exc:
                    skip(uid, str(exc))
                except _Deferred:
                    pass                                # not done: it waits, in order
                except _MessageFailed as exc:
                    failed(exc)
            advance()
        advance()
    return stats


def _h(msg, name: str) -> str:
    try:
        return str(msg.get(name) or "")
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001 -- a malformed header is an absent header
        return ""


def _our_message(session: Session, owned, message_id: str) -> Message | None:
    found = _OURS.match(message_id or "")
    if not found:
        return None
    return session.execute(select(Message).where(
        Message.id == uuid.UUID(found.group(1)), Message.rfc_message_id == message_id,
        Message.lead_id.in_(owned))).scalars().first()


def _fields(raw: bytes, names, limit: int | None = None) -> dict[str, str]:
    """The first value of each wanted header (lower-case names), in ONE linear pass.
    No address grammar is run over the text: policy.default's is quadratic in a From
    of commas (60 KB: about 30 s). At most `limit` bytes are looked at, VALUE_CAP
    characters of a value are kept, and no control character survives (PostgreSQL
    refuses a NUL in a bound string)."""
    out: dict[str, str] = {}
    current = None
    for line in raw[:limit].split(b"\n"):
        line = line.rstrip(b"\r")
        if not line:
            break                                       # the end of the header block
        if line[:1] in (b" ", b"\t"):
            if current and len(out[current]) < VALUE_CAP:
                out[current] += " " + line.strip().decode("utf-8", "replace")
            continue
        name, colon, value = line.partition(b":")
        key = name.strip().lower().decode("ascii", "replace")
        current = key if colon and key in names and key not in out else None
        if current:
            out[current] = value.strip().decode("utf-8", "replace")
    return {key: _CONTROL.sub("", value[:VALUE_CAP]) for key, value in out.items()}


def _header_facts(raw: bytes) -> dict:
    """Pure reading of the header literal -- no database, so a failure here is
    the message's own fault and it can be skipped for good."""
    got = _fields(raw, _FACT_HEADERS, HEADER_PARSE_CAP)
    raw_sender = parseaddr(got.get("from", ""))[1].strip()
    return {"raw_sender": raw_sender, "sender": raw_sender.lower(),
            "type": got.get("content-type", "").lower(),
            "ids": email_threading.message_ids(
                got.get("in-reply-to", "") + " " + got.get("references", ""))}


def _candidate(session: Session, owned, own: set[str], facts: dict):
    """Why this message may be opened -- ("dsn" | "message" | "address", send) -- or None."""
    sender = facts["sender"]
    if sender in own:
        return None
    # Report-shaped only when BOTH hold; whether it IS a report is decided from
    # its structure once fetched (_report). A bare X-Failed-Recipients header,
    # which anyone can add to ordinary mail, is never evidence of anything.
    if "multipart/report" in facts["type"] and sender.split("@")[0] in _DAEMONS:
        return "dsn", None
    for message_id in facts["ids"]:
        message = _our_message(session, owned, message_id)
        if message is not None:
            return "message", message
    if sender and session.execute(
            select(Lead.id).join(Message, Message.lead_id == Lead.id)
            .where(Lead.email.in_({sender, facts["raw_sender"]}), Lead.id.in_(owned),
                   Message.channel == ChannelType.EMAIL, Message.sent_at.isnot(None))).first():
        return "address", None
    return None


def _ingest(session: Session, conn, account: CustomSmtpAccount, owned, refs: list[str], uid: int,
            line: bytes, match: tuple[str, Message | None], now: datetime,
            stats: _Stats) -> int:
    from app.workers import outreach_tasks  # noqa: PLC0415 -- the router lives with the tasks

    kind, message = match
    conn.max_literal = BODY_CAP
    try:
        data = _ok(conn.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{BODY_CAP}>)"))
    except _Failed as exc:
        if str(exc) != "response_too_large":
            raise
        # The server announced more than was asked for and the stream is now
        # out of step: this sweep is over, and the message is on its way out.
        raise _MessageFailed(uid, "response_too_large_fatal") from None
    raw = next((literal for found, _, literal in _literals(data) if found == uid), None)
    if not (raw or b"").strip():
        # `OK, [None]` is how imaplib reports a UID that left INBOX after its header
        # was read (moved, deleted); NIL and {0} are a server with nothing to say.
        # Nothing is not a reply: never stored, never classified. Skipped for good --
        # the message is gone, and retrying it every sweep is the F4 failure mode.
        raise _Skip("empty_body")
    if len(raw) > BODY_CAP:                             # belt and braces behind _Guard
        raise _MessageFailed(uid, "response_too_large")
    try:
        inbound, report = _parse(raw, uid, line, account, now, kind)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 -- RecursionError, MemoryError, anything
        raise _Skip(type(exc).__name__) from None
    unproven = False
    try:
        if kind == "dsn":
            found = report and _dsn_message(session, account, owned, report, now)
            if not found:
                return 0                                # not provably ours: never stored
            message, unproven = found[0], not found[1]
        stored = _stored(session, refs, inbound, message, kind)
        if unproven and stored is None:
            if stats.unproven >= MAX_UNPROVEN_BOUNCES:
                raise _Deferred
            stats.unproven += 1
        outreach_tasks.route_inbound_impl(
            session, inbound, account, matched_message=message, stored=stored,
            # A report's text is the sender's; it must never choose the outcome.
            forced_classification="bounce" if kind == "dsn" else None,
            unproven_bounce=unproven)
        row = stored or _stored(session, refs, inbound, message, kind)
    except (SoftTimeLimitExceeded, _Deferred):
        raise                                           # the task's limit, not this message
    except Exception as exc:  # noqa: BLE001 -- database, classifier, router
        raise _MessageFailed(uid, "route_failed") from exc
    logger.info("smtp_inbox_reply_routed mailbox_id=%s reply_id=%s classification=%s "
                "matched_by=%s resumed=%s", account.id, row.id if row else None,
                row.classification if row else None, kind, stored is not None)
    return 0 if stored else 1


def _parse(raw: bytes, uid: int, line: bytes, account: CustomSmtpAccount, now: datetime,
           kind: str) -> tuple[InboundMessage, dict | None]:
    """Everything that only reads the bytes. May raise anything; the caller skips."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    report = _report(msg, raw) if kind == "dsn" else None
    stamp = imaplib.Internaldate2tuple(line)
    auto = {name: _CONTROL.sub("", _h(msg, name)) for name in _AUTO_REPLY_HEADERS if _h(msg, name)}
    got = _fields(raw, _FACT_HEADERS)           # never the address grammar, never a NUL
    sender = parseaddr(got.get("from", ""))[1].strip() or got.get("from", "")
    return InboundMessage(
        provider_message_id=f"imap:{uid}", thread_ref=None,
        from_address=sender[:320], to_address=account.email_address,
        subject=_CONTROL.sub("", _h(msg, "Subject"))[:500], body=_text(msg),
        received_at=datetime.fromtimestamp(time.mktime(stamp), timezone.utc) if stamp else now,
        raw={"headers": auto} if auto else {},
        rfc_message_id=email_threading.clean_message_id(got.get("message-id")),
        rfc_references=email_threading.clean_references(got.get("references"),
                                                        got.get("in-reply-to"))), report


def _stored(session: Session, refs: list[str], inbound: InboundMessage, message: Message | None,
            kind: str) -> InboundReply | None:
    """The reply row an earlier run already committed for THIS message, if any. A
    Message-ID is the sender's to choose, so it proves nothing alone: the sender, the
    arrival time, the text, the lead and (for a report) the verdict must all agree, or
    a second mail reusing an id would be swallowed as the first one's resume."""
    query = select(InboundReply).where(
        InboundReply.account_ref.in_(refs), InboundReply.from_address == inbound.from_address,
        InboundReply.received_at == inbound.received_at, InboundReply.body == inbound.body)
    if inbound.rfc_message_id:
        query = query.where(InboundReply.rfc_message_id == inbound.rfc_message_id)
    if message is not None:
        query = query.where(InboundReply.lead_id == message.lead_id)
    if kind == "dsn":
        query = query.where(InboundReply.classification == "bounce")
    return session.execute(query.order_by(InboundReply.created_at)).scalars().first()


def _report(msg, raw: bytes) -> dict | None:
    """What a STRUCTURAL delivery report says (RFC 3464): multipart/report with
    a message/delivery-status part whose Action is `failed`. Anything else --
    a delay, a relay notice, ordinary mail dressed up with a header -- is None."""
    if msg.get_content_type() != "multipart/report":
        return None
    fields: dict[str, str] = {}
    for part in msg.iter_parts():
        if part.get_content_type() == "message/delivery-status" and part.is_multipart():
            for block in part.get_payload():
                for name in ("Action", "Final-Recipient", "Original-Recipient"):
                    if _h(block, name):
                        fields.setdefault(name, _h(block, name))
    if fields.get("Action", "").strip().lower() != "failed":
        return None
    body = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[-1]
    original = re.search(rb"(?im)^message-id:\s*(<[^<>\s]+>)", body)
    recipient = parseaddr((fields.get("Final-Recipient") or fields.get("Original-Recipient")
                           or "").split(";")[-1])[1].strip()
    return {"original": original.group(1).decode("ascii", "replace") if original else None,
            "recipient": recipient}


def _dsn_message(session: Session, account: CustomSmtpAccount, owned, report: dict,
                 now: datetime) -> tuple[Message, bool] | None:
    """(the send a structural delivery report is about, whether OUR Message-ID proves
    it), or None when no send can be shown or its lead has already bounced -- once is
    enough, and a repeat must not add to the bounce rate. An original id in our shape
    names one send exactly: that one or nothing. Any other id (a provider that rewrote
    ours) or none falls back to the failed recipient, which proves only that the
    report's sender knows the address."""
    proven = bool(_OURS.match(report["original"] or ""))
    if proven:
        found = _our_message(session, owned, report["original"])
    else:
        recipient = report["recipient"]
        found = recipient and session.execute(
            select(Message).join(Lead, Lead.id == Message.lead_id)
            .where(Lead.email.in_({recipient, recipient.lower()}), Lead.id.in_(owned),
                   Message.sender_ref == f"smtp:{account.id}", Message.sent_at >= now - LOOKBACK)
            .order_by(Message.sent_at.desc())).scalars().first()
    if not found or session.execute(select(Outcome.id).where(
            Outcome.lead_id == found.lead_id, Outcome.event == OutcomeEvent.BOUNCED)).first():
        return None
    return found, proven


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
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001
        part = msg
    try:
        text = part.get_content()
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001
        payload = None if part.is_multipart() else part.get_payload(decode=True)
        text = (payload or b"").decode("utf-8", "replace")
    if not isinstance(text, str):
        text = ""
    if part.get_content_type() == "text/html":
        parser = _HtmlText()
        with _tolerate():
            parser.feed(text)
        text = "".join(parser.out)
    return text.replace("\x00", "").strip()[:BODY_CAP]
