"""Message administration — reschedule, approve, and manage pending messages."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.base import get_db
from app.db.models import Message, MessageStatus, Strategy, Product, User, Sequence
from app.core.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/messages", tags=["messages-admin"])


class RescheduleRequest(BaseModel):
    """Request to reschedule pending messages."""

    strategy_id: str = Field(..., description="Strategy ID to reschedule messages for")
    sequence_id: Optional[str] = Field(
        None, description="Optional: specific sequence to reschedule"
    )
    new_scheduled_at: Optional[datetime] = Field(
        None, description="New scheduled time (UTC). If None, sends immediately."
    )
    scheduled_start: Optional[datetime] = Field(
        None, description="Window start for distributing messages (overrides new_scheduled_at)"
    )
    scheduled_end: Optional[datetime] = Field(
        None, description="Window end for distributing messages (requires scheduled_start)"
    )
    offset_seconds: int = Field(
        0, description="Stagger messages by this many seconds between each"
    )


class RescheduleResponse(BaseModel):
    """Response from reschedule operation."""

    updated_count: int
    strategy_id: str
    sequence_id: Optional[str]
    first_scheduled_at: Optional[datetime]
    last_scheduled_at: Optional[datetime]
    message_ids: list[str]


@router.post("/reschedule")
def reschedule_messages(
    req: RescheduleRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RescheduleResponse:
    """Reschedule pending messages to send at a new time or immediately.

    **Security:** User must own the strategy.

    Args:
        strategy_id: Strategy to reschedule messages for
        sequence_id: Optional - reschedule only messages from this sequence
        new_scheduled_at: New scheduled time. If None, sends ASAP (now + 10 seconds)
        offset_seconds: Stagger each message by N seconds to avoid thundering herd

    Returns:
        Count of updated messages and their new scheduled times
    """

    # Parse strategy_id as UUID
    try:
        strategy_uuid = uuid.UUID(req.strategy_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=400, detail={"error": "invalid_strategy_id"})

    # Verify user owns this strategy (R-C4: tenant isolation)
    strategy = db.scalar(
        select(Strategy)
        .join(Product, Product.id == Strategy.product_id)
        .where(and_(Strategy.id == strategy_uuid, Product.user_id == user.id))
    )

    if not strategy:
        raise HTTPException(
            status_code=404,
            detail={"error": "strategy_not_found", "message": "Strategy not found or not owned by user"},
        )

    # Parse sequence_id if provided
    sequence_uuid = None
    if req.sequence_id:
        try:
            sequence_uuid = uuid.UUID(req.sequence_id)
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail={"error": "invalid_sequence_id"})

    # Build query for messages to reschedule
    # Note: Message doesn't have strategy_id; must join through Sequence
    stmt = select(Message).join(Sequence).where(
        and_(
            Sequence.strategy_id == strategy_uuid,
            Message.status == MessageStatus.SCHEDULED,
            Message.sent_at.is_(None),
        )
    )

    # Optional: filter by sequence
    if sequence_uuid:
        stmt = stmt.where(Message.sequence_id == sequence_uuid)

    messages = db.scalars(stmt).all()

    if not messages:
        return RescheduleResponse(
            updated_count=0,
            strategy_id=req.strategy_id,
            sequence_id=req.sequence_id,
            first_scheduled_at=None,
            last_scheduled_at=None,
            message_ids=[],
        )

    # Determine new schedule time
    # If scheduled_start and scheduled_end provided, distribute messages evenly across that window
    if req.scheduled_start and req.scheduled_end:
        base_time = req.scheduled_start
        window_duration = (req.scheduled_end - req.scheduled_start).total_seconds()
        # Distribute messages evenly across the window, with offset_seconds as minimum gap
        if len(messages) > 1:
            # Use provided offset_seconds if set, otherwise auto-calculate to fit window
            if req.offset_seconds > 0:
                step_size = req.offset_seconds
            else:
                step_size = max(int(window_duration / len(messages)), 1)
        else:
            step_size = req.offset_seconds
    else:
        base_time = req.new_scheduled_at or datetime.now(timezone.utc) + timedelta(seconds=10)
        step_size = req.offset_seconds

    message_ids = []

    # Update each message with staggered time
    for idx, msg in enumerate(messages):
        new_scheduled_at = base_time + timedelta(seconds=idx * step_size)
        # Ensure message doesn't go past the end window if one was specified
        if req.scheduled_end and new_scheduled_at > req.scheduled_end:
            new_scheduled_at = req.scheduled_end
        msg.scheduled_at = new_scheduled_at
        message_ids.append(str(msg.id))

    # Commit changes
    db.commit()

    # Log the action
    logger.info(
        "messages_rescheduled",
        strategy_id=req.strategy_id,
        sequence_id=req.sequence_id,
        count=len(messages),
        first_time=base_time,
        last_time=base_time + timedelta(seconds=(len(messages) - 1) * req.offset_seconds),
        user_id=user.id,
    )

    first_time = base_time
    last_time = base_time + timedelta(seconds=(len(messages) - 1) * req.offset_seconds)

    return RescheduleResponse(
        updated_count=len(messages),
        strategy_id=req.strategy_id,
        sequence_id=req.sequence_id,
        first_scheduled_at=first_time,
        last_scheduled_at=last_time,
        message_ids=message_ids,
    )


@router.get("/reschedule/preview")
def preview_reschedule(
    strategy_id: str = Query(...),
    sequence_id: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Preview how many messages would be rescheduled without making changes.

    Args:
        strategy_id: Strategy to preview
        sequence_id: Optional - preview only this sequence

    Returns:
        Count and details of messages that would be affected
    """

    # Verify user owns this strategy
    strategy = db.scalar(
        select(Strategy)
        .join(Product, Product.id == Strategy.product_id)
        .where(and_(Strategy.id == strategy_id, Product.user_id == user.id))
    )

    if not strategy:
        raise HTTPException(
            status_code=404,
            detail={"error": "strategy_not_found", "message": "Strategy not found or not owned by user"},
        )

    # Count scheduled messages
    stmt = select(Message).where(
        and_(
            Message.strategy_id == strategy_id,
            Message.status == MessageStatus.SCHEDULED,
            Message.sent_at.is_(None),
        )
    )

    if sequence_id:
        stmt = stmt.where(Message.sequence_id == sequence_id)

    messages = db.scalars(stmt).all()

    return {
        "strategy_id": strategy_id,
        "sequence_id": sequence_id,
        "scheduled_count": len(messages),
        "earliest_scheduled": min((m.scheduled_at for m in messages), default=None),
        "latest_scheduled": max((m.scheduled_at for m in messages), default=None),
    }


# --------------------------------------------------------------------------
# Resend a rejected email from a different mailbox (GAP-OUT-29)
# --------------------------------------------------------------------------


@router.get("/{message_id}/resend")
def resend_offer(
    message_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Whether this email can be resent from another mailbox, and why not.

    Reports; changes nothing. A bounce (the recipient's address was rejected)
    is never resendable -- only a rejection of OUR sending reputation.
    """
    from app.services import bounce_resend  # noqa: PLC0415

    try:
        return bounce_resend.resend_offer(db, current_user, message_id)
    except bounce_resend.ResendError as exc:
        raise HTTPException(
            status_code=exc.status,
            detail={"error": "message_not_resendable", "message": exc.detail},
        ) from None


@router.post("/{message_id}/resend")
def resend_message(
    message_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Requeue a reputation-rejected email, barred from the refused mailbox.

    Does not send: the message returns to SCHEDULED with the body that was
    already rendered and approved, and the ordinary dispatch path carries it,
    so every compliance check still runs (R-L1).
    """
    from app.services import bounce_resend  # noqa: PLC0415

    try:
        return bounce_resend.resend(db, current_user, message_id)
    except bounce_resend.ResendError as exc:
        raise HTTPException(
            status_code=exc.status,
            detail={"error": "message_not_resendable", "message": exc.detail},
        ) from None
