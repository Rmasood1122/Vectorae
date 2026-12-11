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
notice is then kept only if the recipient it names is one of this owner's
leads; otherwise it is dropped unstored and unclassified.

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
"""
from __future__ import annotations

import email
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.message import Message as EmailMessageType
from email.utils import parseaddr

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Microsoft365Account
from app.integrations.outreach_base import InboundMessage
from app.services import smtp_inbox

logger = get_logger(__name__)

# The four folders that can hold inbound mail about our own sends. Graph's
# well-known folder names (case-insensitive in the path).
FOLDERS: tuple[str, ...] = ("inbox", "junkemail", "archive", "deleteditems")

# Folders deliberately not read, kept here so the omission is explicit and
# a reader does not "complete the set" by accident. See the module docstring.
FOLDERS_NOT_READ: tuple[str, ...] = ("sentitems", "drafts", "notes",
                                     "conversationhistory")

# Per folder, per poll. A backlog is read over several polls rather than in
# one unbounded request.
MAX_PER_FOLDER = 50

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


def fetch_replies(session: Session, account: Microsoft365Account, *,
                  since: datetime | None = None,
                  now: datetime | None = None,
                  channel=None) -> list[InboundMessage]:
    """This mailbox's inbound messages that belong to this owner.

    Stateless: reads the watermark, changes nothing. `poll_account` is what
    advances it. Raises `GraphUnavailable` when the mailbox cannot be read.
    """
    from app.integrations import microsoft365  # noqa: PLC0415

    if not microsoft365.can_read(account):
        raise GraphUnavailable(ERROR_NO_CONSENT)
    if channel is None:
        channel = microsoft365.Microsoft365Channel(account, session)

    now = now or datetime.now(timezone.utc)
    window = _window(since, now)
    addresses = smtp_inbox.emailed_addresses(session, account)

    out: list[InboundMessage] = []
    seen: set[str] = set()
    for folder in FOLDERS:
        for item in _list_folder(channel, folder, window):
            graph_id = item.get("id")
            if not graph_id or graph_id in seen:
                continue
            seen.add(graph_id)        # the same mail can sit in two folders
            ours = bool(_sender(item)) and _sender(item) in addresses
            notice = looks_like_a_notice(item)
            if not (ours or notice):
                continue              # never opened, so never stored
            msg = _open(channel, graph_id)
            if msg is None:
                continue
            is_dsn = smtp_inbox.is_delivery_notice(msg) or notice
            bounce = smtp_inbox.delivery_notice_details(msg) if is_dsn else None
            if is_dsn and not ours:
                named = {a for a in (bounce or {}).get("recipients") or [] if a}
                if not named & addresses:
                    # Opened only to read the recipient it is about. Not one
                    # of this owner's leads, so the notice is not ours: it is
                    # dropped here, unstored and unclassified.
                    logger.info("ms365_inbox: delivery notice names no lead of "
                                "this owner; discarded",
                                account_id=str(account.id), folder=folder)
                    continue
            out.append(to_inbound(item, msg, bounce=bounce))
    out.sort(key=lambda m: m.received_at or window)
    return out


def _list_folder(channel, folder: str, window: datetime) -> list[dict]:
    """Header fields only, oldest first, bounded. A folder this tenant does
    not have is not an error -- Archive in particular is absent in some
    tenants -- so a 404 yields nothing and the next folder is still read."""
    stamp = window.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        data = channel.list_folder(folder, since=stamp, top=MAX_PER_FOLDER)
    except Exception as exc:                      # noqa: BLE001
        status = getattr(exc, "status", None)
        if status in (403, 404):
            logger.info("ms365_inbox: folder not readable; skipped",
                        folder=folder, status=status)
            return []
        raise GraphUnavailable(ERROR_GRAPH) from exc
    items = data.get("value") if isinstance(data, dict) else None
    return [i for i in (items or []) if isinstance(i, dict)]


def _open(channel, graph_id: str) -> EmailMessageType | None:
    """The message's raw RFC 5322 bytes, parsed. None when Graph will not
    return them for this one message, which is not a mailbox-level fault."""
    try:
        raw = channel.fetch_mime(graph_id)
    except GraphUnavailable:
        raise
    except Exception as exc:                      # noqa: BLE001
        status = getattr(exc, "status", None)
        if status in (403, 404):
            return None
        raise GraphUnavailable(ERROR_GRAPH) from exc
    if not raw:
        return None
    return email.message_from_bytes(raw[:MAX_MIME_BYTES])


# --------------------------------------------------------------------------
# The poll
# --------------------------------------------------------------------------


def poll_account(session: Session, account: Microsoft365Account, *,
                 now: datetime | None = None, channel=None) -> int:
    """Read one mailbox and route everything it holds. Returns how many
    messages were routed.

    The watermark advances per message, after that message is routed and
    committed, so a failure part-way through loses nothing and re-reads
    nothing (M-92). A mailbox that cannot be read records a COARSE reason on
    the row and returns 0 -- it is NEVER deactivated: a send failure is what
    retires a mailbox (M-71), and a missing Mail.Read consent must not stop
    this mailbox sending.
    """
    from app.workers.outreach_tasks import route_inbound_impl  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    account.last_poll_at = now
    try:
        inbound = fetch_replies(session, account,
                                since=account.last_read_at
                                or (now - timedelta(days=FIRST_POLL_DAYS)),
                                now=now, channel=channel)
    except GraphUnavailable as exc:
        account.read_last_error = exc.reason[:200]
        session.commit()
        logger.warning("ms365_inbox: mailbox could not be read",
                       account_id=str(account.id), reason=exc.reason)
        return 0
    account.read_last_error = None
    session.commit()

    handled = 0
    for msg in inbound:
        route_inbound_impl(session, msg, account)
        # Only as far as the message just routed: a later message that could
        # not be opened is re-read next poll rather than skipped for ever.
        account.last_read_at = msg.received_at or now
        session.commit()
        handled += 1
    return handled


def pollable(session: Session) -> list[Microsoft365Account]:
    """Every Microsoft mailbox the poll may read: one whose STORED consent
    includes Mail.Read. A mailbox connected before that scope was requested
    is not read and is not an error -- its owner must reconnect."""
    from app.integrations import microsoft365  # noqa: PLC0415

    rows = session.execute(select(Microsoft365Account)).scalars().all()
    return [a for a in rows if microsoft365.can_read(a)]
