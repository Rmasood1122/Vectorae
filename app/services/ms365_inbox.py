"""Read a connected Microsoft 365 mailbox over Graph: replies and bounces
(GAP-OUT-22).

WHY THIS EXISTS
Microsoft 365 sits ABOVE Gmail in the sender chain, so for an owner whose
only mailbox is Microsoft it sends EVERY email -- while nothing read that
mailbox back. Three consequences, all live: a reply (and a "stop" in a
reply) did not end the sequence, which R-L2 requires; a bounce was never
recorded, so the bounce-rate pause could not fire; and the Analytics reply
figures undercounted. Worse than invisible: Graph answers /me/sendMail with
202 *Accepted* and Exchange can still refuse the message downstream, which
is what a 550 5.7.708 is -- so a run can mark a hundred messages `sent`
that were never delivered, and the ONLY record of that is the delivery
notice sitting unread in this mailbox.

WHAT IT READS, AND WHAT IT DELIBERATELY DOES NOT
Four folders: Inbox, Junk Email, Archive, Deleted Items. Those are the four
that can hold inbound mail about our own sends -- a reply or a notice gets
misfiled into Junk, archived by a rule, or deleted by one.

Sent Items, Drafts, Notes and Conversation History are NOT read. They hold
no inbound mail about our sends, so reading them would add nothing a reply
or a bounce needs, and `docs/PRIVACY_POLICY.md` ("We do not read, store or
use other email in your mailbox for any other purpose") is a commitment
this module is written to keep. Widening it is a legal decision, not a code
one; the policy is sealed.

HOW IT KEEPS THAT PROMISE IN CODE
The Graph permission (Mail.Read) is necessarily broader than the behaviour,
exactly as an IMAP login is on the SMTP path. So the narrowing is in the
triage, and it happens BEFORE any body is downloaded: the folder listing
asks for header fields only, and a message is opened only when its sender
is a lead this owner has emailed, or it looks like a delivery notice. A
notice is then kept only if it is about an email Vectorae sent for this
owner (the recipient or the Message-ID it names); otherwise it is dropped
unstored and unclassified.

That triage is NARROWER than the IMAP path's, which can also match on the
References chain. Graph's message listing carries no References header, and
Graph returns no conversation id on send, so a reply sent from an address
we never wrote to is not recognised here. That is a known limitation, and
it errs toward opening fewer messages rather than more.

ONE PARSER, NOT TWO
Every MIME decision -- is this a delivery notice, which recipient does it
name, what is its status code, how does it thread -- is made by the SAME
functions the IMAP path uses (`app/services/smtp_inbox.py`), reached here
through their public names. The raw RFC 5322 bytes are fetched from Graph
(`/messages/{id}/$value`) for exactly that reason: Graph's JSON message
object exposes only the human-readable body, not RFC 3464's structured
`message/delivery-status` part, so a Graph-shaped parser would have had to
guess the bounced recipient from prose while the IMAP path read it from a
header. Two channels disagreeing about which send bounced is a worse
outcome than one extra HTTP call.

Nothing on the send path or in any compliance check changes (R-L1): every
message is handed to the existing `route_inbound_impl`, which is what
applies suppression, stop-word handling and bounce recording.

Spec: docs/features/microsoft365-inbox.md, docs/features/reply-and-bounce-reading.md
"""
from __future__ import annotations

import email
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.message import Message as EmailMessageType
from email.utils import parseaddr

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Microsoft365Account
from app.integrations.outreach_base import InboundMessage
from app.integrations.plumbing import CircuitOpenError
from app.services import smtp_inbox

logger = get_logger(__name__)

# The four folders that can hold inbound mail about our own sends. Graph's
# well-known folder names (case-insensitive in the path).
FOLDERS: tuple[str, ...] = ("inbox", "junkemail", "archive", "deleteditems")

# Folders deliberately not read, kept here so the omission is explicit and
# a reader does not "complete the set" by accident. See the module docstring.
FOLDERS_NOT_READ: tuple[str, ...] = ("sentitems", "drafts", "notes",
                                     "conversationhistory")

# One page of a folder listing, and how many pages one poll reads. Listing
# costs header fields only, so a poll looks through a busy folder instead of
# stopping at its first page.
MAX_PER_FOLDER = 50
MAX_PAGES_PER_FOLDER = 20
# More mail than a page inside one second cannot be paged by time, so the page
# grows. Graph's own limit for $top is 1000.
LARGEST_PAGE = 1000
# At most this long for one mailbox in one poll.
POLL_SECONDS = 60
# The cursor stays this far behind the clock: Graph can list a message a little
# after a newer one. Reading a message twice is harmless (the router knows it).
SETTLE = timedelta(minutes=5)
# This many messages in a row that Graph will not hand over is a mailbox that
# cannot be read, not a bad message.
MAX_OPEN_FAILURES = 3

# How far back the FIRST poll of a mailbox looks. Without it a newly
# connected mailbox would be read from the beginning of its history, which
# is both slow and far more mail than a reply or a bounce needs.
FIRST_POLL_DAYS = 2

# A delivery notice carries the original message; an ordinary reply can
# carry a long quoted chain. Neither needs to be stored whole.
MAX_MIME_BYTES = 2_000_000

ERROR_NO_CONSENT = "Mail.Read not granted; reconnect the mailbox"
ERROR_TOKEN = "Microsoft token could not be used"
ERROR_GRAPH = "Microsoft Graph could not be read"
ERRORS = (ERROR_NO_CONSENT, ERROR_TOKEN, ERROR_GRAPH)

# Subjects Exchange and other servers use for a delivery notice whose From
# is not a recognisable daemon address. Matched case-insensitively on the
# START of the subject only, so an ordinary reply mentioning the word is not
# opened.
_NOTICE_SUBJECTS = ("undeliverable", "delivery status notification",
                    "returned mail", "mail delivery failed",
                    "delivery has failed", "undelivered mail")


class GraphUnavailable(Exception):
    """The mailbox could not be read. `reason` is one of ERRORS -- coarse by
    design: it is written to a row and must not carry mail content."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# --------------------------------------------------------------------------
# Triage, on header fields only
# --------------------------------------------------------------------------


def _sender(item: dict) -> str:
    """The `from` address of a Graph message listing entry, lowercased."""
    sender = ((item.get("from") or {}).get("emailAddress") or {})
    _, addr = parseaddr(sender.get("address") or "")
    return (addr or "").strip().lower()


def looks_like_a_notice(item: dict) -> bool:
    """Whether a listing entry is a candidate delivery notice.

    By sender (the shared `is_mailer_daemon`) or by the SHAPE of the
    subject. The subject test exists because Exchange sends its own
    "Undeliverable:" notices from the recipient's own server rather than
    from a postmaster address -- the 550 5.7.708 that prompted this module
    arrived exactly that way.
    """
    if smtp_inbox.is_mailer_daemon(_sender(item)):
        return True
    subject = (item.get("subject") or "").strip().lower()
    return any(subject.startswith(prefix) for prefix in _NOTICE_SUBJECTS)


def _window(since: datetime | None, now: datetime) -> datetime:
    return since or (now - timedelta(days=FIRST_POLL_DAYS))


def received_at(item: dict) -> datetime | None:
    """Graph's own `receivedDateTime`, which is the clock the folder listing
    is FILTERED and ORDERED by.

    Preferred over the MIME `Date:` header, and not merely as a tie-break:
    `Date:` is written by the sender, so it can be absent, skewed or
    dishonest. A watermark taken from it would be in a different clock from
    the `$filter` that fetches the next page -- a message with no Date would
    push the watermark to "now" and silently skip everything behind it,
    which a test caught doing exactly that.
    """
    raw = (item.get("receivedDateTime") or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def to_inbound(item: dict, msg: EmailMessageType,
               bounce: dict | None = None) -> InboundMessage:
    """One Graph message as the shared InboundMessage.

    Delegates every MIME decision to the IMAP path's builder and overrides
    only what is Graph's rather than MIME's: the provider id, the
    conversation id, and the received time (see `received_at`).
    `conversationId` is Graph's own thread handle and is kept for
    traceability -- the router still threads on References, because this
    channel's own send records no conversation id (Graph's 202 carries no
    body to read one from).
    """
    built = smtp_inbox.to_inbound(
        0, None, msg, bounce=bounce,
        provider_message_id=f"ms365:{item.get('id') or ''}",
        thread_ref=item.get("conversationId") or None,
    )
    stamp = received_at(item)
    if stamp is None:
        return built
    return replace(built, received_at=stamp,
                   raw={**built.raw, "ms365_received_at": stamp.isoformat()})


# --------------------------------------------------------------------------
# The read
# --------------------------------------------------------------------------


def _unavailable(exc: Exception) -> GraphUnavailable:
    from app.services import mailbox_unreadable  # noqa: PLC0415

    return GraphUnavailable(
        ERROR_TOKEN if mailbox_unreadable.refused_sign_in(exc) else ERROR_GRAPH)


def _channel(session: Session, account: Microsoft365Account, channel):
    from app.integrations import microsoft365  # noqa: PLC0415

    if not microsoft365.can_read(account):
        raise GraphUnavailable(ERROR_NO_CONSENT)
    return channel or microsoft365.Microsoft365Channel(account, session)


def fetch_replies(session: Session, account: Microsoft365Account, *,
                  since: datetime | None = None,
                  now: datetime | None = None,
                  channel=None) -> list[InboundMessage]:
    """This mailbox's inbound messages that belong to this owner.

    Stateless: reads the watermark, changes nothing. `poll_account` is what
    advances it. Raises `GraphUnavailable` when the mailbox cannot be read.
    """
    channel = _channel(session, account, channel)
    window = _window(since, now or datetime.now(timezone.utc))
    addresses = smtp_inbox.emailed_addresses(session, account)
    items, _ = _listing(channel, window)
    found = (_read_one(session, account, channel, item, addresses) for item in items)
    return [inbound for inbound in found if inbound is not None]


def _listing(channel, window: datetime,
             deadline: float | None = None) -> tuple[list[dict], datetime | None]:
    """(items, horizon): what the four folders hold since `window`, oldest first.

    `horizon` is how far a folder with more than one poll can list was read, or
    None when every folder was read to its end. Nothing newer is returned, from
    any folder: the cursor is one moment for all four, and passing it for a quiet
    folder would skip what the busy one still holds."""
    horizons: list[datetime] = []
    found: dict[str, dict] = {}               # the same mail can sit in two folders
    for folder in FOLDERS:
        items, reached = _list_folder(channel, folder, window, deadline)
        for item in items:
            found.setdefault(item["id"], item)
        if reached is not None:
            horizons.append(reached)
    horizon = min(horizons, default=None)
    items = sorted(found.values(), key=lambda i: received_at(i) or window)
    if horizon is not None:
        items = [i for i in items if (received_at(i) or window) <= horizon]
    return items, horizon


def _list_folder(channel, folder: str, window: datetime,
                 deadline: float | None) -> tuple[list[dict], datetime | None]:
    """One folder's header fields, page after page, and where it stopped when it
    did not reach the end. A folder this tenant does not have is not an error --
    Archive in particular is absent in some tenants -- so a 404 yields nothing
    and the next folder is still read. The Inbox is always there: one that may
    not be listed means nothing was read at all."""
    items: dict[str, dict] = {}
    cursor, top = window, MAX_PER_FOLDER
    for page_no in range(MAX_PAGES_PER_FOLDER):
        if page_no and deadline is not None and time.monotonic() > deadline:
            break
        stamp = cursor.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            data = channel.list_folder(folder, since=stamp, top=top)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:                      # noqa: BLE001
            status = getattr(exc, "status", None)
            if status in (403, 404) and folder != "inbox":
                logger.info("ms365_inbox: folder not readable; skipped",
                            folder=folder, status=status)
                return [], None
            if status == 403:
                raise GraphUnavailable(ERROR_NO_CONSENT) from exc
            raise _unavailable(exc) from exc
        page = data.get("value") if isinstance(data, dict) else None
        page = [i for i in (page or []) if isinstance(i, dict)]
        new = [i for i in page if i.get("id") and i["id"] not in items]
        items.update((i["id"], i) for i in new)
        if len(page) < top:
            return list(items.values()), None
        reached = max((t for t in map(received_at, page) if t), default=cursor)
        if reached > cursor:
            cursor, top = reached, MAX_PER_FOLDER
        elif top < LARGEST_PAGE:
            top = min(top * 5, LARGEST_PAGE)          # all of them in one second
        else:
            cursor += timedelta(seconds=1)
    return list(items.values()), cursor


def _is_ours(item: dict, addresses: set[str]) -> bool:
    return bool(_sender(item)) and _sender(item) in addresses


def _read_one(session: Session, account: Microsoft365Account, channel, item: dict,
              addresses: set[str]) -> InboundMessage | None:
    """One listed message, or None when it is not this owner's business."""
    ours = _is_ours(item, addresses)
    notice = looks_like_a_notice(item)
    if not (ours or notice):
        return None                   # never opened, so never stored
    msg = _open(channel, item["id"])
    if msg is None:
        return None
    is_dsn = smtp_inbox.is_delivery_notice(msg) or notice
    bounce = smtp_inbox.delivery_notice_details(msg) if is_dsn else None
    if is_dsn and not ours and not smtp_inbox.notice_is_ours(session, account, bounce,
                                                             addresses):
        # Opened only to read which email it is about. Not one of ours, so it
        # is dropped here, unstored and unclassified.
        logger.info("ms365_inbox: delivery notice is not about an email of this owner; "
                    "discarded", account_id=str(account.id))
        return None
    return to_inbound(item, msg, bounce=bounce)


def _open(channel, graph_id: str) -> EmailMessageType | None:
    """The message's raw RFC 5322 bytes, parsed. None when Graph will not
    return them for this one message, which is not a mailbox-level fault."""
    try:
        raw = channel.fetch_mime(graph_id)
    except (GraphUnavailable, SoftTimeLimitExceeded):
        raise
    except Exception as exc:                      # noqa: BLE001
        status = getattr(exc, "status", None)
        if status in (403, 404):
            return None
        raise _unavailable(exc) from exc
    if not raw:
        return None
    return email.message_from_bytes(raw[:MAX_MIME_BYTES])


# --------------------------------------------------------------------------
# The poll
# --------------------------------------------------------------------------


def poll_account(session: Session, account: Microsoft365Account, *,
                 now: datetime | None = None, channel=None) -> int:
    """Read one mailbox and route what it holds. Returns how many messages were
    routed.

    Oldest first, one message at a time: open, route, move the watermark,
    commit. Mail that is not ours moves it too, so a busy folder cannot hide a
    reply. The watermark never passes a message that failed, a folder that was
    not read to its end, or the last few minutes; what is read twice because of
    that is recognised by the router.

    A mailbox that cannot be read records a COARSE reason on the row and tells
    its owner -- it is NEVER deactivated: a send failure is what retires a
    mailbox (M-71), and a missing Mail.Read consent must not stop this mailbox
    sending.
    """
    from app.services import mailbox_unreadable  # noqa: PLC0415
    from app.workers import outreach_tasks  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    account_id = account.id
    deadline = time.monotonic() + POLL_SECONDS
    account.last_poll_at = now
    session.commit()          # first, so a mailbox that hangs is not first again
    window = _aware(account.last_read_at) or _window(None, now)
    handled = 0

    def move_to(item: dict) -> None:
        stamp = min(received_at(item) or window, ceiling)
        if stamp > (_aware(account.last_read_at) or window):
            account.last_read_at = stamp
        session.commit()

    try:
        channel = _channel(session, account, channel)
        items, horizon = _listing(channel, window, deadline)
        ceiling = min(now - SETTLE, horizon or now)
        addresses = smtp_inbox.emailed_addresses(session, account) if items else set()
        held = opened = False
        waiting: list[str] = []      # failed before anything could be opened
        last = None
        for item in items:
            if time.monotonic() > deadline:
                break
            last, failed, answered = item, False, True
            try:
                inbound = _read_one(session, account, channel, item, addresses)
                if inbound is not None and outreach_tasks.route_inbound_impl(
                        session, inbound, account) != outreach_tasks.ALREADY_ROUTED:
                    handled += 1
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 -- one message, not the mailbox
                session.rollback()
                if isinstance(exc.__cause__, CircuitOpenError):
                    # Never asked for: earlier emails had no answer and paused
                    # Microsoft. Counted as failed, a stop behind them would be
                    # passed unread after a day.
                    raise
                failed, answered = True, not isinstance(exc, GraphUnavailable)
                if not answered and exc.reason != ERROR_GRAPH:
                    raise
                logger.error("ms365_inbox: message could not be handled",
                             account_id=str(account_id), error_type=type(exc).__name__)
            if not opened and answered and (_is_ours(item, addresses)
                                            or looks_like_a_notice(item)):
                # Graph does hand messages over, so the earlier ones failed by
                # themselves and each is counted.
                opened = True
                held = not _given_up(account, waiting)
            if not answered and not opened:
                waiting.append(item["id"])
                held = True
            elif failed and not _given_up(account, [item["id"]]):
                held = True
            if not held:
                move_to(item)
        if waiting and not opened:
            if len(waiting) >= MAX_OPEN_FAILURES:
                # Nothing could be opened: the mailbox, not these messages. They
                # are not counted, or an outage of a day would pass them all.
                raise GraphUnavailable(ERROR_GRAPH)
            if _given_up(account, waiting):
                move_to(last)
    except GraphUnavailable as exc:
        session.rollback()
        account.read_last_error = exc.reason[:200]
        session.commit()
        logger.warning("ms365_inbox: mailbox could not be read",
                       account_id=str(account_id), reason=exc.reason)
        mailbox_unreadable.failed("ms365", account, exc.reason)
        return handled
    account.read_last_error = None
    session.commit()
    mailbox_unreadable.recovered("ms365", account_id)
    return handled


def _given_up(account: Microsoft365Account, message_ids: list[str]) -> bool:
    """Count one more failure for each; True when all of them may be passed."""
    from app.services import mailbox_unreadable  # noqa: PLC0415

    return all([mailbox_unreadable.give_up("ms365", account, ref) for ref in message_ids])


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back times without their zone; they are stored in UTC."""
    return value.replace(tzinfo=timezone.utc) if value and not value.tzinfo else value


def pollable(session: Session) -> list[Microsoft365Account]:
    """Every Microsoft mailbox the poll may read: one whose STORED consent
    includes Mail.Read. A mailbox connected before that scope was requested
    is not read and is not an error -- its owner must reconnect."""
    from app.integrations import microsoft365  # noqa: PLC0415

    rows = session.execute(select(Microsoft365Account)).scalars().all()
    return [a for a in rows if microsoft365.can_read(a)]


def unreadable(session: Session) -> list[Microsoft365Account]:
    """Microsoft mailboxes that SEND and whose consent never included reading.
    Their owners have to be told: nothing else shows that replies are missed."""
    from app.integrations import microsoft365  # noqa: PLC0415

    rows = session.execute(select(Microsoft365Account)).scalars().all()
    return [a for a in rows if microsoft365.can_send(a) and not microsoft365.can_read(a)]
