"""Shared pre-launch gate for anything that enrolls leads into, or activates,
a sequence (CONN-SERVICES). Moved out of app/api/sequences.py so the MCP
connector's write tools share it instead of calling enroll_leads with no
check at all. The route's other, web-only checks (lawful basis, phone,
deliverability, plan limits, red-team review, sdr-approval queue) stay in
app/api/sequences.py, not duplicated here (R-C1, docs/features/
sequence-permissions.md)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.db.models import Sequence, Strategy, StrategyStatus
from app.services import sequence_engine as engine


def launch_checks(db: Session, sequence: Sequence) -> None:
    """409 if this sequence's strategy is not ready to send, or its own
    campaign window has already ended."""
    strategy = db.get(Strategy, sequence.strategy_id)
    if strategy.status is not StrategyStatus.VERIFIED:
        raise HTTPException(status_code=409,
                            detail="strategy has not passed all 10 verification passes")
    if strategy.campaign_state != engine.CAMPAIGN_ACTIVE:
        raise HTTPException(status_code=409,
                            detail=f"campaign is {strategy.campaign_state}: "
                                   f"{strategy.campaign_pause_reason}")
    if (sequence.campaign_ends_at is not None
            and sequence.campaign_ends_at <= datetime.now(timezone.utc)):
        raise HTTPException(
            status_code=409,
            detail=f"this sequence's campaign window ended "
                   f"{sequence.campaign_ends_at.isoformat()}")
