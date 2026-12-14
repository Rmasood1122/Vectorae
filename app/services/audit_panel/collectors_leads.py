"""Lead facts for one strategy: the funnel by status and the state of its
lead searches. Counts only; no lead row leaves this module."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import BatchStage, Lead, LeadBatch, LeadStatus
from app.services import pipeline_run
from app.services.audit_panel import _scope
from app.services.audit_panel.contract import AREA_LEADS, AUDIT_EVERY_DAYS, Facts

#: A search in one of these stages is over; every other stage is in flight.
TERMINAL_STAGES = (BatchStage.FINALIZED, BatchStage.FAILED)


def collect(db: Session, strategy_id, owner_id, *, now: datetime,
            window_days: int = AUDIT_EVERY_DAYS) -> Facts:
    _scope.owned_strategy(db, strategy_id, owner_id)
    mine = _scope.owned_ids(strategy_id, owner_id)
    now = _scope.aware(now)
    since = _scope.window_start(now, window_days)

    by_status = {getattr(status, "value", status): int(count) for status, count in db.execute(
        select(Lead.status, func.count()).where(Lead.strategy_id.in_(mine))
        .group_by(Lead.status)).all()}
    numbers: dict = {f"leads_{s.value}": by_status.get(s.value, 0) for s in LeadStatus}
    numbers["leads_total"] = sum(by_status.values())
    numbers["leads_new_in_window"] = int(db.execute(
        select(func.count()).select_from(Lead)
        .where(Lead.strategy_id.in_(mine), Lead.created_at >= since)).scalar_one())

    in_flight = db.execute(
        select(LeadBatch.updated_at, LeadBatch.created_at)
        .where(LeadBatch.strategy_id.in_(mine), LeadBatch.stage.notin_(TERMINAL_STAGES))
    ).all()
    # The product's ONE test of "stalled" (pipeline_run.stalled_since), so what
    # the audit calls stuck is what "Clear stuck search" will act on.
    numbers["searches_running"] = len(in_flight)
    numbers["searches_stalled"] = sum(
        1 for updated, created in in_flight
        if pipeline_run.stalled_since(updated, created, now) is not None)
    numbers["searches_failed_in_window"] = int(db.execute(
        select(func.count()).select_from(LeadBatch)
        .where(LeadBatch.strategy_id.in_(mine), LeadBatch.stage == BatchStage.FAILED,
               LeadBatch.updated_at >= since)).scalar_one())
    numbers["window_days"] = window_days
    return Facts(AREA_LEADS, numbers)
