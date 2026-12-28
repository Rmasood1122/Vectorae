"""Weekly send volume per strategy -- a MEASUREMENT, never a gate.

The owner's rule (P12 of docs/program/run-pipeline-v2/STEPS.yaml): a strategy
that sent 22,500 emails in a week is healthy, one that sent fewer is not. His
answers: the number is PER STRATEGY, and an unhealthy week "never hold send".

So this module reads and returns. It writes no row, imports nothing from the
dispatch path and is not called by it (tests/test_send_health.py pins all
three). Spec: docs/features/run-pipeline-v2-send-health.md.

What "sent" means here:

* by `Message.sent_at`, never `created_at` -- a step-1 row is created at
  enrolment, so a created-this-week count is not a sent-this-week count (M-70);
* email only, and only rows that left: SENT, BOUNCED, REJECTED_DOWNSTREAM
  (the last two were transmitted and refused afterwards);
* reached through `Sequence.strategy_id` -- `Message` has no strategy column
  (M-88) -- and through `Product.user_id` for the owner (R-C4).

Volume says nothing about sending badly, so bounces, downstream rejections
and opt-outs ride beside it. There is NO complaint feed in this product:
`complaint_rate` is unsubscribes over sends and `complaint_source` says so.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import (
    ChannelType,
    Lead,
    Message,
    MessageStatus,
    Outcome,
    OutcomeEvent,
    Product,
    Sequence,
    Strategy,
)

logger = get_logger("services.send_health")

#: The owner's number. A parameter everywhere; this is only its default.
DEFAULT_WEEKLY_THRESHOLD = 22500
WINDOW_DAYS = 7

HEALTHY = "healthy"
UNHEALTHY = "unhealthy"

#: A message in one of these states was transmitted.
LEFT_STATUSES = (MessageStatus.SENT, MessageStatus.BOUNCED,
                 MessageStatus.REJECTED_DOWNSTREAM)

#: Where `complaint_rate` comes from. Not a feedback loop; see the docstring.
COMPLAINT_SOURCE = "proxy_unsubscribes"


class StrategyNotFound(LookupError):
    """No such strategy FOR THIS OWNER. Another account's strategy and a
    missing one raise the same error with the same text (R-C4)."""

    def __init__(self) -> None:
        super().__init__("strategy not found")


@dataclass(frozen=True)
class WeeklySendHealth:
    strategy_id: uuid.UUID
    window_start: datetime
    window_end: datetime
    threshold: int
    sent: int
    shortfall: int
    verdict: str
    bounced: int
    rejected_downstream: int
    unsubscribed: int
    bounce_rate: float | None
    complaint_rate: float | None
    complaint_source: str = COMPLAINT_SOURCE

    @property
    def healthy(self) -> bool:
        return self.verdict == HEALTHY

    def as_dict(self) -> dict:
        out = asdict(self)
        out["strategy_id"] = str(self.strategy_id)
        out["window_start"] = self.window_start.isoformat()
        out["window_end"] = self.window_end.isoformat()
        return out


def classify(sent: int, threshold: int) -> str:
    """Exactly the threshold is healthy; one fewer is not."""
    return HEALTHY if sent >= threshold else UNHEALTHY


def check_threshold(threshold: object) -> int:
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold <= 0:
        raise ValueError("threshold must be a positive whole number")
    return threshold


def owned_strategy(db: Session, strategy_id: uuid.UUID,
                   owner_user_id: uuid.UUID) -> Strategy:
    """The strategy, only when `owner_user_id` owns its product (R-C4)."""
    strategy = db.execute(
        select(Strategy).join(Product, Product.id == Strategy.product_id)
        .where(Strategy.id == strategy_id, Product.user_id == owner_user_id)
    ).scalar_one_or_none()
    if strategy is None:
        raise StrategyNotFound()
    return strategy


def window(now: datetime, days: int = WINDOW_DAYS) -> tuple[datetime, datetime]:
    """[now - days, now). `now` is the caller's week end and must carry a zone:
    the caller chooses the boundary (an account's local midnight, say)."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if isinstance(days, bool) or not isinstance(days, int) or days <= 0:
        raise ValueError("days must be a positive whole number")
    return now - timedelta(days=days), now


def _left(strategy_id: uuid.UUID, start: datetime, end: datetime, *statuses):
    return (select(func.count(Message.id))
            .join(Sequence, Sequence.id == Message.sequence_id)
            .where(Sequence.strategy_id == strategy_id,
                   Message.channel == ChannelType.EMAIL,
                   Message.status.in_(statuses or LEFT_STATUSES),
                   Message.sent_at.is_not(None),
                   Message.sent_at >= start, Message.sent_at < end))


def sent_in_window(db: Session, strategy_id: uuid.UUID, start: datetime,
                   end: datetime) -> int:
    """Emails this strategy transmitted in [start, end). NOT owner-checked:
    call `owned_strategy` first, as `weekly` does."""
    return db.execute(_left(strategy_id, start, end)).scalar_one()


def weekly(db: Session, *, strategy_id: uuid.UUID, owner_user_id: uuid.UUID,
           now: datetime, threshold: int = DEFAULT_WEEKLY_THRESHOLD,
           days: int = WINDOW_DAYS) -> WeeklySendHealth:
    """One strategy's send health for the `days` ending at `now`. Read-only."""
    threshold = check_threshold(threshold)
    start, end = window(now, days)
    strategy = owned_strategy(db, strategy_id, owner_user_id)

    sent = sent_in_window(db, strategy.id, start, end)
    bounced = db.execute(_left(strategy.id, start, end, MessageStatus.BOUNCED)).scalar_one()
    rejected = db.execute(
        _left(strategy.id, start, end, MessageStatus.REJECTED_DOWNSTREAM)).scalar_one()
    unsubscribed = db.execute(
        # People, not clicks of their link.
        select(func.count(func.distinct(Outcome.lead_id)))
        .join(Lead, Lead.id == Outcome.lead_id)
        .where(Lead.strategy_id == strategy.id,
               Outcome.event == OutcomeEvent.UNSUBSCRIBED,
               Outcome.channel == ChannelType.EMAIL.value,
               Outcome.ts >= start, Outcome.ts < end)
    ).scalar_one()

    health = WeeklySendHealth(
        strategy_id=strategy.id, window_start=start, window_end=end,
        threshold=threshold, sent=sent, shortfall=max(threshold - sent, 0),
        verdict=classify(sent, threshold), bounced=bounced,
        rejected_downstream=rejected, unsubscribed=unsubscribed,
        bounce_rate=(bounced / sent) if sent else None,
        complaint_rate=(unsubscribed / sent) if sent else None,
    )
    # Counts and ids only: never an address, a subject or a body (M-108).
    logger.info("send_health_measured", strategy_id=str(strategy.id),
                verdict=health.verdict, sent=sent, threshold=threshold,
                bounced=bounced, rejected_downstream=rejected,
                unsubscribed=unsubscribed)
    return health
