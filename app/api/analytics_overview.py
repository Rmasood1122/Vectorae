"""Analytics overview API.

GET /analytics/overview?days=30&strategy_id=
    Daily sent / replied / booked over the window, lead statuses, messages by
    current state, per-campaign totals and reply outcomes.
GET /analytics/sending-now
    Per campaign: is mail going out right now, and what is waiting.

Both are read-only and answer for the signed-in account (in a workspace, the
workspace owner -- `get_current_user` resolves it, as for the strategy and
lead routes). A strategy id that is not the account's is 404, the same answer
as one that does not exist. Definitions: docs/features/analytics-overview.md.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import analytics_overview

router = APIRouter(tags=["analytics"])

# RATE_LIMIT_GET is a per-minute limit (app/config.py).
READ_WINDOW_SECONDS = 60


@router.get("/analytics/overview")
def analytics_overview_report(
    days: int = Query(default=analytics_overview.DEFAULT_DAYS,
                      ge=analytics_overview.MIN_DAYS, le=analytics_overview.MAX_DAYS),
    strategy_id: uuid.UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """The Analytics page's charts for the account, or one of its strategies."""
    enforce_rate_limit(str(current_user.id), "analytics_overview", "RATE_LIMIT_GET",
                       READ_WINDOW_SECONDS)
    try:
        return analytics_overview.overview(db, current_user, days=days,
                                           strategy_id=strategy_id)
    except analytics_overview.StrategyNotFound:
        raise HTTPException(status_code=404, detail="strategy not found") from None


@router.get("/analytics/sending-now")
def analytics_sending_now(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Which of the account's campaigns is sending mail right now."""
    enforce_rate_limit(str(current_user.id), "analytics_sending_now", "RATE_LIMIT_GET",
                       READ_WINDOW_SECONDS)
    return analytics_overview.sending_now(db, current_user)
