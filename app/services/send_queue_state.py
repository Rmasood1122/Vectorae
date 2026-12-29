"""What the messages waiting to be sent are waiting for: ONE definition.

Every screen that says "due now", "put off", "on hold", "overdue" or "next
send" reads this module: the Sending now table and the Overdue tile
(analytics_overview), a campaign's sending diagnosis (send_diagnostics), the
Doctor and the owner's notice (queue_overdue). Spec:
docs/features/dashboard-queue-truth.md.

Each SCHEDULED message is in exactly one group, first match wins:

  paused    its campaign, its sequence or this person's enrollment is paused
  held      a person has to do something first: today's approval is missing, or
            a check left one of the HELD_REASONS and a later time
  due       its time has come. The next sending round tries it.
  put_off   a check moved it to later and it goes by itself then
  planned   its time has not come and nothing is recorded against it

OVERDUE is the part of `due` that has waited longer than two sending rounds
(why_report.overdue_after): one missed round is normal, two are not.

A message of a stopped enrollment is in no group: the send path cancels it. A
Reply Copilot answer may answer the stop and is kept, as the send path does.

Counted in SQL. Read-only, and owner-filtered here (R-C4).
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, func, literal, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    EnrollmentStatus,
    Lead,
    Message,
    MessageStatus,
    Product,
    Sequence,
    SequenceEnrollment,
    Strategy,
)
from app.services import daily_send_approval, reply_copilot, why_report
from app.services import why_reasons as why

PAUSED, HELD, DUE, PUT_OFF, PLANNED = "paused", "held", "due", "put_off", "planned"
_LATER = "later"          # SQL's word for held, put off or planned; the reason decides

APPROVAL = "daily_approval"
NO_MAILBOX = "no_mailbox"

#: Reasons that stay until a person acts. Every other recorded reason passes by
#: itself (a sending hour comes, a new day starts, a retry works).
HELD_REASONS: frozenset[str] = frozenset({
    APPROVAL, "autopilot_hold", NO_MAILBOX, "mailbox_wrong_client",
    "mailbox_not_authenticated", "mailbox_paused", "no_send_window", "other_country",
    "lead_no_company", "lead_shared_inbox", "lead_company_address",
    "unsubscribe_check_failed", "copy_attachment", "copy_research", "copy_signoff",
    "copy_placeholder", "copy_sender_mismatch", "copy_not_an_email", "copy_forbidden_phrase",
})

#: The rules that can match a message which is still scheduled.
_RULES = tuple(r for r in why.MESSAGE_RULES if not r.statuses or "scheduled" in r.statuses)


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _earlier(a: datetime | None, b: datetime | None) -> datetime | None:
    return min((v for v in (a, b) if v is not None), default=None)


def next_sweep(now: datetime) -> datetime:
    """When beat next runs the dispatch sweep. Beat fires it on `_sweep(4)`
    (app/workers/celery_app.py): minutes range(4, 60, beat_sweep_minutes) --
    the same marks outreach_tasks._stagger_window_seconds counts to."""
    now = _aware(now)
    marks = list(range(4, 60, settings.beat_sweep_minutes)) or [4]
    base = now.replace(second=0, microsecond=0)
    ahead = next((m - now.minute for m in marks if m > now.minute),
                 60 - now.minute + marks[0])
    return base + timedelta(minutes=ahead)


def reason(code: str, count: int | None = None) -> dict:
    """The plain words the Why page uses for this code."""
    entry = why.REASONS.get(code) or why.REASONS[why.OTHER]
    return {"code": code, "title": entry.title, "explanation": entry.explanation,
            "fix": entry.fix, "count": count}


def campaign_reason(campaign_state: str | None, pause_reason: str | None = None) -> dict | None:
    """Why this campaign sends nothing, or None when it is running."""
    if campaign_state == why.CAMPAIGN_ACTIVE:
        return None
    if pause_reason == why.AUDIT_PAUSE_REASON:
        return reason("campaign_paused_audit")
    return reason(why.CAMPAIGN_STATES.get(campaign_state or "", "campaign_paused_other"))


@dataclass
class Queue:
    """The waiting messages of one campaign, or of one channel of it."""

    due_now: int = 0
    overdue: int = 0
    oldest_overdue_at: datetime | None = None
    next_planned_at: datetime | None = None     # the first that goes by itself
    in_next_sweep: int = 0                      # what the next round will try
    planned: int = 0
    put_off: Counter = field(default_factory=Counter)
    held: Counter = field(default_factory=Counter)
    paused: Counter = field(default_factory=Counter)

    def add(self, other: "Queue") -> None:
        self.due_now += other.due_now
        self.overdue += other.overdue
        self.in_next_sweep += other.in_next_sweep
        self.planned += other.planned
        self.oldest_overdue_at = _earlier(self.oldest_overdue_at, other.oldest_overdue_at)
        self.next_planned_at = _earlier(self.next_planned_at, other.next_planned_at)
        for name in (PUT_OFF, HELD, PAUSED):
            getattr(self, name).update(getattr(other, name))

    @property
    def total(self) -> int:
        return self.due_now + self.planned + sum(
            c.total() for c in (self.put_off, self.held, self.paused))

    def next_send(self, now: datetime) -> tuple[datetime | None, dict | None]:
        """(when, None) for mail that will go, (None, why) for mail that waits
        for somebody, (None, None) for an empty queue. Never a past time."""
        if self.due_now:
            return next_sweep(now), None
        if self.next_planned_at is not None:
            return self.next_planned_at, None
        for waiting in (self.held, self.paused):
            if waiting:
                code, count = waiting.most_common(1)[0]
                return None, reason(code, count)
        return None, None

    def out(self, now: datetime, *, stopped: dict | None = None) -> dict:
        """The fields both panels show. `stopped` is why nothing can go out
        whatever is queued (campaign paused, no mailbox)."""
        when, why_not = (None, stopped) if stopped else self.next_send(now)
        return {
            "due_now": self.due_now,
            "overdue": self.overdue,
            "oldest_overdue_at": _iso(self.oldest_overdue_at),
            "put_off": self.put_off.total(),
            "put_off_reasons": _listed(self.put_off),
            "held": self.held.total(),
            "held_reasons": _listed(self.held),
            "paused": self.paused.total(),
            "planned": self.planned,
            "next_send_at": _iso(when),
            "next_send_reason": why_not,
        }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _listed(counts: Counter) -> list[dict]:
    return [reason(code, n) for code, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def approval_held_channels(db: Session, user_id, now: datetime) -> frozenset[str]:
    """Channels whose automatic mail today's approval does not cover. Reads
    what daily_send_approval's gate reads; creates no row."""
    if not daily_send_approval.enabled(db):
        return frozenset()
    approved = daily_send_approval.approved_channels(
        daily_send_approval.effective_decision(db, user_id, now))
    return frozenset(c for c in daily_send_approval.gated_channels(db) if c not in approved)


def _overdue_cutoff(now: datetime) -> datetime:
    return now - why_report.overdue_after()


def _groups(user_id, now: datetime, held_channels: frozenset[str]):
    """SQL for (the group, the code) of a waiting message. First match wins."""
    text = func.coalesce(Message.error, "")
    campaign_off = Strategy.campaign_state != why.CAMPAIGN_ACTIVE
    person_off = SequenceEnrollment.status == EnrollmentStatus.PAUSED
    pauses = [
        (and_(campaign_off, Strategy.campaign_pause_reason == why.AUDIT_PAUSE_REASON),
         "campaign_paused_audit"),
        *[(Strategy.campaign_state == state, literal(code))
          for state, code in why.CAMPAIGN_STATES.items()],
        (campaign_off, "campaign_paused_other"),
        *[(Sequence.status == state, literal(code))
          for state, code in why.SEQUENCE_STATES.items()],
        (person_off, "lead_paused"),
    ]
    unapproved = [text.startswith(daily_send_approval.ERROR_PREFIX, autoescape=True)]
    if held_channels:
        # The gate's own SQL rule for "automatic" (private there; a copy here
        # would be a second definition).
        unapproved.append(and_(Message.channel.in_(sorted(held_channels)),
                               Message.scheduled_at <= next_sweep(now),
                               daily_send_approval._automatic_clause(user_id)))
    approval, due = or_(*unapproved), Message.scheduled_at <= now
    paused = or_(campaign_off, person_off, Sequence.status.in_(tuple(why.SEQUENCE_STATES)))
    group = case((paused, PAUSED), (approval, HELD), (due, DUE), else_=_LATER)
    code = case(*pauses, (approval, APPROVAL), (due, DUE),
                *why_report._whens(_RULES, text, Message.status),
                (text == "", PLANNED), else_=why.OTHER)
    return group, code


def _waiting(query, user_id, strategy_id):
    """`query` over this account's waiting messages (R-C4)."""
    return (
        query.select_from(Message)
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .join(Sequence, Sequence.id == Message.sequence_id)
        # Outer, as the dispatch: a message without an enrollment row still goes.
        .outerjoin(SequenceEnrollment, and_(
            SequenceEnrollment.sequence_id == Message.sequence_id,
            SequenceEnrollment.lead_id == Message.lead_id))
        .where(Product.user_id == user_id, Message.status == MessageStatus.SCHEDULED,
               or_(SequenceEnrollment.status.is_(None),
                   SequenceEnrollment.status != EnrollmentStatus.STOPPED,
                   Message.origin == reply_copilot.ORIGIN),
               *([Lead.strategy_id == strategy_id] if strategy_id is not None else [])))


def _query(user_id, now: datetime, held_channels: frozenset[str], strategy_id):
    group, code = _groups(user_id, now, held_channels)
    return _waiting(
        select(Lead.strategy_id, Message.channel, group.label("grp"), code.label("code"),
               func.count(Message.id), func.min(Message.scheduled_at),
               func.sum(case((Message.scheduled_at <= next_sweep(now), 1), else_=0)),
               func.sum(case((Message.scheduled_at < _overdue_cutoff(now), 1), else_=0))),
        user_id, strategy_id).group_by(Lead.strategy_id, Message.channel, "grp", "code")


def overdue_select(db: Session, user_id: uuid.UUID, now: datetime, *columns, strategy_id=None):
    """SELECT `columns` of exactly the messages `read` counts as overdue.
    Message, Lead, Strategy, Product and Sequence are joined; ask for columns,
    not whole rows (GAP-OPS-07)."""
    now = _aware(now)
    group, _code = _groups(user_id, now, approval_held_channels(db, user_id, now))
    return _waiting(select(*columns), user_id, strategy_id).where(
        Message.scheduled_at < _overdue_cutoff(now), group == DUE)


def still_overdue(now: datetime):
    """The part of the rule an UPDATE can check again on the message alone:
    nobody sent it or gave it another time since it was read."""
    return and_(Message.status == MessageStatus.SCHEDULED,
                Message.scheduled_at < _overdue_cutoff(_aware(now)))


def _queue(group: str, code: str, count: int, first: datetime | None, soon: int,
           late: int) -> Queue:
    if group == PAUSED:
        return Queue(paused=Counter({code: count}))
    if group == HELD:
        return Queue(held=Counter({code: count}))
    if group == DUE:
        return Queue(due_now=count, in_next_sweep=soon, overdue=late,
                     oldest_overdue_at=first if late else None)
    if code in HELD_REASONS:
        return Queue(held=Counter({code: count}), in_next_sweep=soon)
    if code == PLANNED:
        return Queue(planned=count, in_next_sweep=soon, next_planned_at=first)
    return Queue(put_off=Counter({code: count}), in_next_sweep=soon, next_planned_at=first)


def read(db: Session, user_id, now: datetime, *, strategy_id=None,
         held_channels: frozenset[str] | None = None) -> dict[uuid.UUID, dict[str, Queue]]:
    """{strategy id: {channel: Queue}} for this account's waiting messages.

    One statement, whatever the number of campaigns or messages. A caller that
    already knows `held_channels` passes it.
    """
    now = _aware(now)
    uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    if held_channels is None:
        held_channels = approval_held_channels(db, uid, now)
    found: dict[uuid.UUID, dict[str, Queue]] = {}
    for sid, channel, group, code, count, first, soon, late in db.execute(
            _query(uid, now, held_channels, strategy_id)).all():
        channel = getattr(channel, "value", channel)
        found.setdefault(sid, {}).setdefault(channel, Queue()).add(
            _queue(group, code, int(count), _aware(first), int(soon or 0), int(late or 0)))
    return found


def merged(channels: dict[str, Queue] | None) -> Queue:
    """One campaign's channels as one queue."""
    total = Queue()
    for queue in (channels or {}).values():
        total.add(queue)
    return total
