"""Overdue emails: GET /overdue-messages and POST /overdue-messages/reschedule.

The rules live in app/services/overdue_messages.py. Nothing here sends: a
message gets a new time and every check runs again then (R-L1). Rescheduling is
refused to a viewer by app/services/rbac.py.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import overdue_messages

router = APIRouter(tags=["overdue-messages"])

READ_WINDOW_SECONDS = 60        # RATE_LIMIT_GET is a per-minute limit


class RescheduleOverdue(BaseModel):
    """Exactly one of `message_ids` and `all_overdue`."""

    model_config = ConfigDict(extra="forbid")

    message_ids: list[uuid.UUID] | None = Field(
        default=None, min_length=1, max_length=overdue_messages.MAX_PER_CALL)
    all_overdue: bool = False
    strategy_id: uuid.UUID | None = None
    start_at: datetime = Field(description="With a UTC offset.")
    spacing_minutes: int = Field(default=2, ge=1, le=120)


def _refusal(exc: overdue_messages.OverdueError) -> HTTPException:
    return HTTPException(status_code=exc.status,
                         detail={"error": exc.code, "message": exc.message})


@router.get("/overdue-messages")
def list_overdue_messages(strategy_id: uuid.UUID | None = Query(default=None),
                          limit: int = Query(default=50, ge=1, le=200),
                          offset: int = Query(default=0, ge=0, le=1_000_000),
                          db: Session = Depends(get_db),
                          current_user: User = Depends(get_current_user)) -> dict:
    """This account's emails whose time has passed, the longest waiting first."""
    enforce_rate_limit(str(current_user.id), "overdue_messages", "RATE_LIMIT_GET",
                       READ_WINDOW_SECONDS)
    try:
        return overdue_messages.list_overdue(db, current_user.id, strategy_id=strategy_id,
                                             limit=limit, offset=offset)
    except overdue_messages.OverdueError as exc:
        raise _refusal(exc) from None


@router.post("/overdue-messages/reschedule")
def reschedule_overdue_messages(body: RescheduleOverdue, request: Request,
                                db: Session = Depends(get_db),
                                current_user: User = Depends(get_current_user)) -> dict:
    """Give overdue emails new times, one after another. Sends nothing itself."""
    enforce_rate_limit(str(current_user.id), "overdue_reschedule", "RATE_LIMIT_CRM_WRITE")
    try:
        return overdue_messages.reschedule(
            db, current_user.id, actor_id=getattr(request.state, "actor", current_user).id,
            **body.model_dump())
    except overdue_messages.OverdueError as exc:
        raise _refusal(exc) from None
