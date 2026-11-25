"""Read the inbox of a custom SMTP mailbox over IMAP, so a reply, a bounce, an
out-of-office and an opt-out reach the SAME router Gmail replies use
(`outreach_tasks.route_inbound_impl`). Spec: docs/features/smtp-inbox-reading.md.

This module is the poller: which mailbox is read and by whom (claim), from where
(watermark), what is never done twice (resume), and how one failing mailbox or
message is kept from stopping the rest. Everything that touches the server's bytes
-- the connection, its caps, parsing, and which messages may be opened -- is
app/services/imap_untrusted.py, reached here as `wire`.

READ-ONLY. INBOX is opened with EXAMINE (`readonly=True`) and every fetch is
`BODY.PEEK`: nothing is flagged, moved, copied or deleted.

PRIVACY. Of each new message only a handful of header fields are read. A body is
fetched only for a reply to one of this owner's sends, mail from a lead this
owner has emailed, or a delivery report -- and a report is stored only when it
resolves to one of this owner's sends. Nothing else is stored, logged or classified.

FAILURE. A message that cannot be parsed is skipped, not retried for ever; one that
cannot be routed is retried MAX_ATTEMPTS sweeps; a mailbox that fails gets a coarse
`imap_last_error` and never loses `is_active`.
"""

from __future__ import annotations

import imaplib
import logging
import re
import ssl
import time
from datetime import datetime, timedelta, timezone

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.crypto import decrypt
from app.db.models import (CustomSmtpAccount, GmailAccount, InboundReply, Lead, Message, Product,
                           Strategy)
from app.integrations.outreach_base import InboundMessage
from app.services import imap_untrusted as wire
from app.services import system_settings
from app.services.imap_untrusted import _Failed, _Skip

logger = logging.getLogger(__name__)

FLAG = "smtp_inbox_reading_enabled"
RUN_BUDGET_SECONDS = 200            # the beat burst is 4 minutes; dispatch follows it
CLAIM = timedelta(minutes=10)       # one worker per mailbox (concurrency 2, overlapping beats)
MAX_HEADERS, MAX_ROUTED, HEADER_BATCH = 200, 25, 50
MAX_DSN_FETCHES = 25                # delivery-report bodies opened per mailbox per run
MAX_UNPROVEN_BOUNCES = 3            # recipient-only bounces accepted per mailbox per run
MAILBOX_SOFT_SECONDS = 45           # no new message is opened after this long in one mailbox
MAX_ATTEMPTS = 3                    # sweeps a message may fail to route before it is skipped
BACKOFF = timedelta(hours=24)       # a refused login is not retried every sweep (lockout)
_BACKOFF_CODES = ("auth_failed", "host_not_allowed", "no_inbox")
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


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


def _poll_mailbox(session: Session, account: CustomSmtpAccount, now: datetime, expired,
                  prior: tuple[int, int] | None = None) -> _Stats:
    try:
        password = decrypt(account.smtp_password_ciphertext)
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001
        raise _Failed("credential_decrypt_failed") from None
    host, port = wire.imap_endpoint(account)
    conn = wire._connect(host, wire._safe_address(host, port), port, wire.MAILBOX_SECONDS)
    try:
        try:
            conn.login(account.smtp_username, password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise _Failed("auth_failed") from None
        wire._ok(conn.select("INBOX", readonly=True))
        stats = _read(session, conn, account, now, expired, prior)
        try:
            conn.logout()                       # the work is already committed
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # noqa: BLE001 -- a goodbye that failed must still release
            with wire._tolerate():                   # the watchdog timer and the socket
                conn.shutdown()
        return stats
    except BaseException as exc:
        # No LOGOUT: after a refused literal the stream is out of step, and a
        # polite goodbye would read whatever the server chose to send next.
        with wire._tolerate():
            conn.shutdown()
        if conn.timed_out and not isinstance(exc, (_Failed, _MessageFailed)):
            raise _Failed("timeout") from None
        raise


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _read(session: Session, conn, account: CustomSmtpAccount, now: datetime, expired,
          prior: tuple[int, int] | None) -> _Stats:
    stats = _Stats()
    validity = wire._number(conn.response("UIDVALIDITY"))
    if validity is None:
        raise _Failed("protocol_error")                 # no watermark is safe without it
    if validity != account.imap_uidvalidity:
        # First poll, or the server renumbered the mailbox: start from a date.
        if account.imap_uidvalidity is None:
            first = session.execute(select(func.min(Message.sent_at)).where(
                Message.sender_ref == f"smtp:{account.id}")).scalar()
            since = max(_aware(first), now - wire.LOOKBACK) if first else None
        else:
            since = _aware(account.last_read_at or now) - timedelta(days=1)
        uids = []
        if since is not None:
            day = since - timedelta(days=1)             # SINCE ignores time and zone
            uids = wire._uids(conn, "SINCE", f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}")
        if uids:
            last = uids[0] - 1
        else:                                           # nothing to read: start after the newest
            top = wire._number(conn.response("UIDNEXT"))
            last = top - 1 if top else max(wire._uids(conn, "ALL"), default=0)
        account.imap_uidvalidity, account.imap_last_uid = validity, last
        session.commit()
    else:
        last = account.imap_last_uid or 0
        uids = [u for u in wire._uids(conn, "UID", f"{last + 1}:*") if u > last]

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
        fetched = wire._fetch_headers(conn, chunk)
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
                    facts = wire._header_facts(raw)
                except SoftTimeLimitExceeded:
                    raise
                except Exception as exc:  # noqa: BLE001 -- deterministic: skipped for good
                    skip(uid, type(exc).__name__)
            try:
                match = facts and wire._candidate(session, owned, own, facts)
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
            if size and int(size.group(1)) > wire.MAX_MESSAGE_BYTES:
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


def _ingest(session: Session, conn, account: CustomSmtpAccount, owned, refs: list[str], uid: int,
            line: bytes, match: tuple[str, Message | None], now: datetime,
            stats: _Stats) -> int:
    from app.workers import outreach_tasks  # noqa: PLC0415 -- the router lives with the tasks

    kind, message = match
    try:
        raw = wire._fetch_body(conn, uid)
    except _Failed as exc:
        if str(exc) != "response_too_large":
            raise
        # The server announced more than was asked for and the stream is now
        # out of step: this sweep is over, and the message is on its way out.
        raise _MessageFailed(uid, "response_too_large_fatal") from None
    if not (raw or b"").strip():
        # `OK, [None]` is how imaplib reports a UID that left INBOX after its header
        # was read (moved, deleted); NIL and {0} are a server with nothing to say.
        # Nothing is not a reply: never stored, never classified. Skipped for good --
        # the message is gone, and retrying it every sweep is the F4 failure mode.
        raise _Skip("empty_body")
    if len(raw) > wire.BODY_CAP:                             # belt and braces behind _Guard
        raise _MessageFailed(uid, "response_too_large")
    try:
        inbound, report = wire._parse(raw, uid, line, account, now, kind)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 -- RecursionError, MemoryError, anything
        raise _Skip(type(exc).__name__) from None
    unproven = False
    try:
        if kind == "dsn":
            found = report and wire._dsn_message(session, account, owned, report, now)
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
