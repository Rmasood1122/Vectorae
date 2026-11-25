"""Everything that touches what an IMAP server sends: the half of SMTP inbox reading
that must assume the worst. The poller that drives it is app/services/smtp_inbox.py;
the spec is docs/features/smtp-inbox-reading.md (Hostile input).

HOSTILE INPUT. Sign-up is open and the IMAP host is the user's, so the server is
untrusted and so is every message. The host must resolve to public addresses
only; what is read is capped in bytes and in wall-clock time (_Guard); and a
delivery report is believed only for its structure -- its text never chooses an
outcome. Nothing here writes to the database or to the mailbox.

PRIVACY. `_candidate` decides, from a handful of header fields, whether a message
may be opened at all: a reply to one of this owner's sends, mail from a lead this
owner has emailed, or a delivery report. Anything else is never fetched.

The names are private (underscored) because the poller is the only caller.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import imaplib
import ipaddress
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
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ChannelType, CustomSmtpAccount, Lead, Message, Outcome, OutcomeEvent
from app.integrations.gmail import GmailChannel
from app.integrations.outreach_base import InboundMessage
from app.services import email_threading

LOOKBACK = timedelta(days=14)
BODY_CAP = 262144                   # the most of one message that is ever fetched
HEADER_CAP = 65536                  # one message's header literal, on the wire
HEADER_PARSE_CAP = 8192             # ...and how much of it is ever looked at
VALUE_CAP = 1024                    # characters kept of any one header value
MAX_CONNECTION_BYTES = 24 * 1024 * 1024   # everything one connection may send us
MAX_MESSAGE_BYTES = 25 * 1024 * 1024      # RFC822.SIZE above this: never opened
MAILBOX_SECONDS = 60                # wall clock after which the socket is cut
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


class _Failed(Exception):
    """A poll failed for a reason safe to store: a coarse code, never server text."""


class _Skip(Exception):
    """This message cannot be parsed. Deterministic, so it is skipped for good."""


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


def _ok(result) -> list:
    status, data = result
    if status != "OK":
        raise _Failed("protocol_error")
    return data or []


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


def _fetch_headers(conn, uids: list[int]) -> list:
    """The header literal of each UID, under the header cap."""
    conn.max_literal = HEADER_CAP
    return list(_literals(_ok(conn.uid("FETCH", ",".join(map(str, uids)), _HEADER_SPEC))))


def _fetch_body(conn, uid: int) -> bytes | None:
    """At most BODY_CAP of one message, or None when the server sent no literal for it.
    Raises _Failed("response_too_large") when it announces more than was asked for."""
    conn.max_literal = BODY_CAP
    data = _ok(conn.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{BODY_CAP}>)"))
    return next((literal for found, _, literal in _literals(data) if found == uid), None)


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
