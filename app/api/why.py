"""Why report API: GET /why, GET /why/items, and honouring a blocked opt-out.

Answers for the signed-in account (in a workspace, its owner: get_current_user
resolves it). Definitions live in app/services/why_report.py. The POST is refused
to a viewer by the workspace role check in app/services/rbac.py.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import delivery_notices, why_reasons, why_report

router = APIRouter(tags=["why"])

READ_WINDOW_SECONDS = 60        # RATE_LIMIT_GET is a per-minute limit

Days = Annotated[int, Field(ge=1, le=why_report.MAX_DAYS)] | Literal["all"]
Group = Literal["bounced", "unsent", "dropped", "unsubscribed", "unsubscribe_attempts"]


@router.get("/why")
def why(days: Days = Query(default=why_report.DEFAULT_DAYS), db: Session = Depends(get_db),
        current_user: User = Depends(get_current_user)) -> dict:
    """Why emails came back or did not go out, and why leads are gone."""
    enforce_rate_limit(str(current_user.id), "why", "RATE_LIMIT_GET", READ_WINDOW_SECONDS)
    return why_report.report(db, current_user.id, days)


@router.get("/why/items")
def why_items(group: Group | None = Query(default=None),
              reason: str | None = Query(default=None, max_length=60),
              notice_id: uuid.UUID | None = Query(default=None),
              days: Days = Query(default=why_report.DEFAULT_DAYS),
              limit: int = Query(default=50, ge=1, le=why_report.MAX_PAGE),
              offset: int = Query(default=0, ge=0),
              db: Session = Depends(get_db),
              current_user: User = Depends(get_current_user)) -> dict:
    """The emails or leads behind one number of the report."""
    enforce_rate_limit(str(current_user.id), "why_items", "RATE_LIMIT_GET",
                       READ_WINDOW_SECONDS)
    if (group is None) == (notice_id is None):
        raise HTTPException(status_code=422, detail={
            "error": "why_selection_invalid",
            "message": "Send exactly one of group and notice_id."})
    if reason is not None and (notice_id is not None or reason not in why_reasons.REASONS):
        # An unknown reason would answer an empty list, which reads as "none".
        raise HTTPException(status_code=422, detail={
            "error": "why_selection_invalid",
            "message": "reason must be a code from GET /why, sent together with group."})
    if notice_id is not None:
        try:
            delivery_notices.require(db, current_user.id, notice_id)
        except delivery_notices.NoticeError as exc:
            raise HTTPException(status_code=exc.status, detail={
                "error": exc.code, "message": exc.message}) from None
    return why_report.items(db, current_user.id, group=group, reason=reason,
                            notice_id=notice_id, days=days, limit=limit, offset=offset)


@router.post("/why/unsubscribe-attempts/{lead_id}/honour")
def honour_attempt(lead_id: uuid.UUID, db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)) -> dict:
    """The owner says the person meant it: unsubscribe them now. Never refused
    for a lead of theirs, even one with no blocked attempt left."""
    result = why_report.honour(db, current_user.id, lead_id)
    if result is None:
        raise HTTPException(status_code=404, detail={
            "error": "why_lead_not_found", "message": "No such lead."})
    return result
