"""The one ownership rule every collector query goes through (R-C4)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Product, Strategy
from app.services.audit_panel.contract import StrategyNotFound


def as_uuid(value) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def window_start(now: datetime, window_days: int) -> datetime:
    return aware(now) - timedelta(days=window_days)


def owned_ids(strategy_id, owner_id):
    """Subquery: this strategy's id, and only if `owner_id` owns its product.
    Every collector filters its rows with `.in_(owned_ids(...))`, so a
    strategy id from another account matches nothing."""
    return (select(Strategy.id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Strategy.id == as_uuid(strategy_id),
                   Product.user_id == as_uuid(owner_id)))


def owned_strategy(db: Session, strategy_id, owner_id) -> Strategy:
    row = db.execute(
        select(Strategy).where(Strategy.id.in_(owned_ids(strategy_id, owner_id)))
    ).scalar_one_or_none()
    if row is None:
        raise StrategyNotFound("strategy not found")
    return row
