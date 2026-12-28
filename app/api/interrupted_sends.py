"""Emails whose sending broke off: GET /interrupted-sends and the owner's two
answers, "it went out" and "send again".

The rules live in app/services/interrupted_sends.py. Nothing here sends: "send
again" puts the email back in the queue and every check runs again (R-L1). The
answers are refused to a viewer by app/services/rbac.py.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import interrupted_sends

router = APIRouter(tags=["interrupted-sends"])

READ_WINDOW_SECONDS = 60        # RATE_LIMIT_GET is a per-minute limit


def _answer(decide: Callable, db: Session, user: User, message_id: uuid.UUID) -> dict:
    try:
        return decide(db, user.id, message_id)
    except interrupted_sends.InterruptedSendError as exc:
        if exc.status == 404:
            raise HTTPException(status_code=404, detail={
                "error": "interrupted_send_not_found", "message": exc.detail}) from None
        raise HTTPException(status_code=409, detail={
            "error": "interrupted_send_not_open", "message": exc.detail}) from None


@router.get("/interrupted-sends")
def list_interrupted_sends(db: Session = Depends(get_db),
                           current_user: User = Depends(get_current_user)) -> dict:
    """This account's emails that stopped part-way, newest first."""
    enforce_rate_limit(str(current_user.id), "interrupted_sends", "RATE_LIMIT_GET",
                       READ_WINDOW_SECONDS)
    items = interrupted_sends.list_interrupted(db, current_user.id)
    return {"items": items, "total": len(items), "limit": interrupted_sends.LIST_LIMIT}


@router.post("/interrupted-sends/{message_id}/went-out")
def interrupted_send_went_out(message_id: uuid.UUID, db: Session = Depends(get_db),
                              current_user: User = Depends(get_current_user)) -> dict:
    """The owner found it in the Sent folder: record it as sent."""
    return _answer(interrupted_sends.mark_went_out, db, current_user, message_id)


@router.post("/interrupted-sends/{message_id}/send-again")
def interrupted_send_again(message_id: uuid.UUID, db: Session = Depends(get_db),
                           current_user: User = Depends(get_current_user)) -> dict:
    """Back in the queue with the text it already has. Sends nothing itself."""
    return _answer(interrupted_sends.send_again, db, current_user, message_id)
