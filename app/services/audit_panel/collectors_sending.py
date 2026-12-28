"""Sending facts for one strategy. A message is counted as sent by `sent_at`
(M-70: a row created at enrolment and sent today has today's `sent_at` and an
old `created_at`), and reaches its strategy through `Sequence` because
`Message` has no `strategy_id` (M-88)."""

from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    Lead,
    Message,
    MessageStatus,
    Outcome,
    OutcomeEvent,
    Sequence,
    SequenceStatus,
)
from app.services import send_holds
from app.services.audit_panel import _scope
from app.services.audit_panel.contract import AREA_SENDING, AUDIT_EVERY_DAYS, Facts

_STATE = re.compile(r"^[a-z_]{1,30}$")


def messages_of(mine):
    """SELECT count(*) over this strategy's messages, through Sequence."""
    return (select(func.count()).select_from(Message)
            .join(Sequence, Sequence.id == Message.sequence_id)
            .where(Sequence.strategy_id.in_(mine)))


def outcomes_of(mine, events, since=None, *, people: bool = False):
    """SELECT count(*) of outcome events for this strategy's leads, or with
    `people` of the leads they are about. Joined through Lead, not
    Outcome.strategy_id, which is a nullable denormalised copy."""
    counted = func.count(func.distinct(Outcome.lead_id)) if people else func.count()
    q = (select(counted).select_from(Outcome)
         .join(Lead, Lead.id == Outcome.lead_id)
         .where(Lead.strategy_id.in_(mine), Outcome.event.in_(events)))
    return q.where(Outcome.ts >= since) if since is not None else q


def collect(db: Session, strategy_id, owner_id, *, now: datetime,
            window_days: int = AUDIT_EVERY_DAYS) -> Facts:
    strategy = _scope.owned_strategy(db, strategy_id, owner_id)
    mine = _scope.owned_ids(strategy_id, owner_id)
    now = _scope.aware(now)
    since = _scope.window_start(now, window_days)

    def count(q) -> int:
        return int(db.execute(q).scalar_one() or 0)

    numbers: dict = {
        "sent_in_window": count(messages_of(mine).where(
            Message.sent_at.isnot(None), Message.sent_at >= since, Message.sent_at <= now)),
        "bounced_in_window": count(outcomes_of(mine, (OutcomeEvent.BOUNCED,), since)),
        "rejected_by_receiver_in_window": count(
            outcomes_of(mine, (OutcomeEvent.DELIVERY_REJECTED,), since)),
        "replies_in_window": count(outcomes_of(mine, (OutcomeEvent.REPLIED,), since)),
        "failed_in_window": count(messages_of(mine).where(
            Message.status == MessageStatus.FAILED, send_holds.not_held_clause(),
            Message.updated_at >= since)),
        "awaiting_review_now": count(messages_of(mine).where(
            Message.status == MessageStatus.AWAITING_REVIEW)),
        "held_by_guard_now": count(messages_of(mine).where(send_holds.held_clause())),
        "scheduled_now": count(messages_of(mine).where(
            Message.status == MessageStatus.SCHEDULED)),
        "active_sequences": count(
            select(func.count()).select_from(Sequence)
            .where(Sequence.strategy_id.in_(mine), Sequence.status == SequenceStatus.ACTIVE)),
        "bounce_limit_pct": round(settings.bounce_rate_pause_threshold * 100, 1),
        "bounce_min_sends": int(settings.bounce_min_sends),
        "window_days": window_days,
    }
    oldest = db.execute(
        select(func.min(func.coalesce(Message.scheduled_at, Message.created_at)))
        .select_from(Message).join(Sequence, Sequence.id == Message.sequence_id)
        .where(Sequence.strategy_id.in_(mine),
               Message.status == MessageStatus.AWAITING_REVIEW)).scalar_one_or_none()
    numbers["oldest_review_wait_hours"] = (
        max(0, int((now - _scope.aware(oldest)).total_seconds() // 3600)) if oldest else 0)
    sent = numbers["sent_in_window"]
    numbers["bounce_rate_pct"] = (
        round(100 * numbers["bounced_in_window"] / sent, 1) if sent else 0)

    state = strategy.campaign_state or "active"
    return Facts(AREA_SENDING, numbers,
                 {"campaign_state": state if _STATE.match(state) else "other"})
