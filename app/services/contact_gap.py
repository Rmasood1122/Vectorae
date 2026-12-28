"""One person does not get mail from two sequences within a few days.

Spec: docs/features/contact-gap-and-queue.md. Setting: `contact_gap_days`
(default 2, 0 = off).

WHY. Nothing in the send path looked across sequences except for the very
first email (app/services/first_touch_guard.py). A person enrolled in two
sequences got step 2 of both a minute apart, from the same company (finding 6).

THE RULE. An email of a sequence waits while ANOTHER sequence of the same
account has written to this person -- the same lead, or any other lead with the
same address -- less than `contact_gap_days` ago. It waits: the message stays
scheduled, moves to the first allowed moment after the gap, and says why. It is
never cancelled. Later steps of the sequence that wrote last are not held by
their own mail. An answer to somebody who wrote to us (Reply Copilot) is not a
campaign email and is not held.

WHOSE TURN. Waiting alone would let a sequence with a short delay between steps
push another one back for ever, so the message created FIRST has the turn: a
younger one also waits while an older one from another sequence is due or is
itself waiting for the gap. The order is total (creation time, then id), so two
messages never wait for each other. An older message holds the turn only while
it can really go out -- its campaign, sequence and person active -- and only
until LAPSE after its own time, so one that is stuck cannot block the rest.

TWO FIRST EMAILS. Between the first emails of two sequences to the same lead
app/services/first_touch_guard.py decides, as before: one goes out and the other
is cancelled, so neither waits here for the other.

TWO WORKERS AT ONCE. Both could read "nobody wrote" and both send. `lock` takes
a PostgreSQL advisory lock on (account, address) that lasts as long as the
transaction: the caller takes it, calls `decide`, claims the message and
commits, so the second worker reads what the first one claimed. It is the
transaction kind on purpose: production uses Neon's pooled endpoint, where a
session lock can be released on another connection (MEMORY M-99). SQLite has one
writer and no such lock, so there it does nothing.

This module DECIDES. It never sends, and it never writes.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, not_, or_, select, text
from sqlalchemy.orm import Session

from app.db.models import (
    ChannelType,
    EnrollmentStatus,
    Lead,
    Message,
    MessageStatus,
    Product,
    Sequence,
    SequenceEnrollment,
    Strategy,
)

SETTING = "contact_gap_days"

ERROR_PREFIX = "contact gap: "
SEND_RESULT = "deferred_contact_gap"
AUDIT_DEFERRED = "deferred_contact_gap"

#: How soon to look again when the other email is on its way, or has the turn.
RECHECK = timedelta(hours=1)
#: How long an older message keeps the turn after its own time has passed.
LAPSE = timedelta(days=1)
#: A message in SENDING longer than this is not on its way any more: whoever
#: was sending it has stopped, and it may have gone out.
IN_FLIGHT = timedelta(minutes=30)

#: `messages.error` of a send the mail service never confirmed. It may have
#: arrived, so it counts as mail this person got.
UNCONFIRMED_TEXT = "did not confirm this send"

#: messages.origin that never waits: an answer to the person's own reply.
_ANSWERS = ("reply_copilot",)


@dataclass(frozen=True)
class Wait:
    """Do not send before `until`."""

    until: datetime
    reason: str
    other_message_id: uuid.UUID


def days(db: Session) -> int:
    from app.services import system_settings  # noqa: PLC0415

    return int(system_settings.get(db, SETTING))


def applies_to(message: Message) -> bool:
    return message.channel is ChannelType.EMAIL and message.origin not in _ANSWERS


def lock(db: Session, owner_id: uuid.UUID, lead: Lead) -> None:
    """Hold this person until the caller's transaction ends (see the module
    docstring). Waits for the worker that holds them now: it is only between
    its check and its claim."""
    if db.get_bind().dialect.name != "postgresql":
        return
    digest = hashlib.sha256(f"contact-gap:{owner_id}:{_address(lead) or lead.id}".encode())
    key = int.from_bytes(digest.digest()[:8], "big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def decide(db: Session, owner_id: uuid.UUID, lead: Lead, message: Message,
           now: datetime) -> Wait | None:
    """How long this message must wait, or None to send it. Raises when it
    cannot be read; the caller then waits instead of sending."""
    gap = timedelta(days=days(db))
    if not gap or not applies_to(message):
        return None
    return _after_last_contact(db, owner_id, lead, message, now, gap) \
        or _older_first(db, owner_id, lead, message, now, gap)


def _others(owner_id: uuid.UUID, lead: Lead, message: Message, *columns):
    """SELECT over this account's emails to this person from other sequences."""
    from app.services import first_touch_guard  # noqa: PLC0415

    between_openers = [] if not first_touch_guard.is_first_touch(message) else [
        not_(and_(Message.lead_id == lead.id, Message.origin.is_(None),
                  Message.step_no == first_touch_guard.FIRST_STEP,
                  Message.status.in_((MessageStatus.SCHEDULED, MessageStatus.SENDING))))]
    person = [Message.lead_id == lead.id]
    if _address(lead):
        person.append(func.lower(func.trim(Lead.email)) == _address(lead))
    return (select(Message.id, *columns)
            .join(Lead, Lead.id == Message.lead_id)
            .join(Sequence, Sequence.id == Message.sequence_id)
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == owner_id, or_(*person),
                   Message.channel == ChannelType.EMAIL,
                   Message.sequence_id != message.sequence_id, *between_openers))


def _after_last_contact(db: Session, owner_id: uuid.UUID, lead: Lead, message: Message,
                        now: datetime, gap: timedelta) -> Wait | None:
    since = now - gap
    unconfirmed = or_(
        Message.status == MessageStatus.SENDING,
        and_(Message.status == MessageStatus.FAILED, Message.error.contains(UNCONFIRMED_TEXT)))
    rows = db.execute(
        _others(owner_id, lead, message, Message.status, Message.sent_at, Message.updated_at)
        .where(or_(Message.sent_at > since,
                   and_(Message.sent_at.is_(None), unconfirmed, Message.updated_at > since)))
    ).all()
    waits = []
    for other_id, status, sent_at, updated_at in rows:
        written = _aware(sent_at or updated_at)
        if status is MessageStatus.SENDING and now - written < IN_FLIGHT:
            waits.append(Wait(now + RECHECK, f"{ERROR_PREFIX}another sequence is writing to this "
                              "person right now", other_id))
        else:
            waits.append(Wait(written + gap, f"{ERROR_PREFIX}another sequence wrote to this "
                              f"person on {written.date().isoformat()}; this email waits until "
                              f"{gap.days} day(s) have passed", other_id))
    return max(waits, key=lambda wait: wait.until, default=None)


def _older_first(db: Session, owner_id: uuid.UUID, lead: Lead, message: Message,
                 now: datetime, gap: timedelta) -> Wait | None:
    created = message.created_at
    row = db.execute(
        _others(owner_id, lead, message, Message.scheduled_at)
        .join(SequenceEnrollment, and_(SequenceEnrollment.sequence_id == Message.sequence_id,
                                       SequenceEnrollment.lead_id == Message.lead_id))
        .where(Message.status == MessageStatus.SCHEDULED,
               Message.scheduled_at > now - LAPSE,
               or_(Message.scheduled_at <= now,
                   and_(Message.error.startswith(ERROR_PREFIX, autoescape=True),
                        Message.scheduled_at <= now + gap)),
               or_(Message.created_at < created,
                   and_(Message.created_at == created, Message.id < message.id)),
               Strategy.campaign_state == "active",
               Sequence.status.not_in(_stopped_sequences()),
               SequenceEnrollment.status == EnrollmentStatus.ACTIVE)
        .order_by(Message.scheduled_at).limit(1)
    ).first()
    if row is None:
        return None
    return Wait(max(now, _aware(row.scheduled_at)) + RECHECK,
                f"{ERROR_PREFIX}an older email from another sequence goes to this person first",
                row.id)


def _stopped_sequences():
    from app.services import sequence_engine  # noqa: PLC0415

    return sequence_engine.STOPPED_SEQUENCE_STATUSES


def _address(lead: Lead) -> str:
    return (lead.email or "").strip().lower()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
