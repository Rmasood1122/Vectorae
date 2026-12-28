"""Compliance facts for one strategy: unsubscribes, suppression, messages a
copy guard is holding, and email that went out without an unsubscribe link.

The suppression list itself is deployment-wide and has no owner, so it is
never counted whole here: only THIS strategy's leads that appear on it."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    ChannelType,
    ComplianceAuditLog,
    Lead,
    Message,
    MessageStatus,
    OutcomeEvent,
    Sequence,
    SuppressionEntry,
)
from app.services import generated_copy_guard as copy_guard
from app.services.audit_panel import _scope
from app.services.audit_panel.collectors_sending import messages_of, outcomes_of
from app.services.audit_panel.contract import AREA_COMPLIANCE, AUDIT_EVERY_DAYS, Facts

UNSUBSCRIBE_EVENTS = (OutcomeEvent.UNSUBSCRIBED, OutcomeEvent.OPTED_OUT)
COPY_GUARD_PREFIXES = (copy_guard.ATTACHMENT_ERROR_PREFIX, copy_guard.RESEARCH_ERROR_PREFIX,
                       copy_guard.SIGNOFF_ERROR_PREFIX, copy_guard.PLACEHOLDER_ERROR_PREFIX)
#: A message that could still go out.
QUEUED = (MessageStatus.SCHEDULED, MessageStatus.AWAITING_REVIEW)
SENT_DECISION = "sent"


def _suppressed_lead_ids(mine):
    """This strategy's leads whose address is on the suppression list."""
    return (select(Lead.id)
            .join(SuppressionEntry, func.lower(SuppressionEntry.email) == func.lower(Lead.email))
            .where(Lead.strategy_id.in_(mine), Lead.email.isnot(None)))


def collect(db: Session, strategy_id, owner_id, *, now: datetime,
            window_days: int = AUDIT_EVERY_DAYS) -> Facts:
    _scope.owned_strategy(db, strategy_id, owner_id)
    mine = _scope.owned_ids(strategy_id, owner_id)
    now = _scope.aware(now)
    since = _scope.window_start(now, window_days)

    def count(q) -> int:
        return int(db.execute(q).scalar_one() or 0)

    numbers: dict = {
        "unsubscribes_in_window": count(outcomes_of(mine, UNSUBSCRIBE_EVENTS, since, people=True)),
        "unsubscribes_total": count(outcomes_of(mine, UNSUBSCRIBE_EVENTS, people=True)),
        "suppressed_leads": count(
            select(func.count()).select_from(_suppressed_lead_ids(mine).subquery())),
        "queued_to_suppressed": count(messages_of(mine).where(
            Message.status.in_(QUEUED), Message.lead_id.in_(_suppressed_lead_ids(mine)))),
        "copy_guard_holds_now": count(messages_of(mine).where(
            Message.status == MessageStatus.SCHEDULED,
            or_(*[Message.error.like(f"{p}%") for p in COPY_GUARD_PREFIXES]))),
        # Erasure nulls the token AND the body, so a body is required: an
        # erased message is not an email that went out without a link.
        "emails_sent_without_unsubscribe_in_window": count(messages_of(mine).where(
            Message.channel == ChannelType.EMAIL, Message.sent_at.isnot(None),
            Message.sent_at >= since, Message.sent_at <= now,
            Message.unsubscribe_token.is_(None), Message.body.isnot(None))),
        "sends_refused_by_a_rule_in_window": count(
            select(func.count()).select_from(ComplianceAuditLog)
            .join(Message, Message.id == ComplianceAuditLog.message_id)
            .join(Sequence, Sequence.id == Message.sequence_id)
            .where(Sequence.strategy_id.in_(mine),
                   ComplianceAuditLog.user_id == _scope.as_uuid(owner_id),
                   ComplianceAuditLog.decision != SENT_DECISION,
                   ComplianceAuditLog.ts >= since)),
        "window_days": window_days,
    }
    return Facts(AREA_COMPLIANCE, numbers)
