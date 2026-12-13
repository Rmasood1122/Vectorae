"""The run record: one `pipeline_runs` row per Run Pipeline.

docs/features/run-pipeline-v2-orchestrator.md. P0.2 of
docs/program/run-pipeline-v2/STEPS.yaml.

`start()` writes the row and COMMITS IT BEFORE the caller runs any stage. That
order is deliberate and it is the lesson of MEMORY M-110: a run that does its
work and then records what it did leaves no record at all when the worker is
killed in between, and this worker has been killed for memory (M-38). The
price is the other failure -- a run recorded as `running` that never started a
stage -- and that is the cheaper one, because it is visible: a `running` row
with no `finished_at` long after `started_at` is a run that died.

Every lookup is owner-scoped through `crm_service.owned_strategy`, so another
account's strategy answers 404 and never a row (R-C4).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import PipelineRun, User
from app.services import crm_service

logger = get_logger(__name__)

# `pipeline_runs.status`. Every value's length is asserted against the column
# in tests/test_pipeline_run_record.py (M-100: SQLite does not enforce
# String(n), so an over-long value passes the whole offline suite and fails on
# PostgreSQL at the first insert).
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"
STATUSES: tuple[str, ...] = (RUNNING, COMPLETED, FAILED, CANCELLED)
FINAL_STATUSES: frozenset[str] = frozenset({COMPLETED, FAILED, CANCELLED})

# `pipeline_runs.trigger_source`: how the run was asked for.
TRIGGER_MANUAL = "manual"
TRIGGER_SCHEDULE = "schedule"
TRIGGER_CONNECTOR = "connector"
TRIGGER_AUTOPILOT = "autopilot"
TRIGGERS: tuple[str, ...] = (TRIGGER_MANUAL, TRIGGER_SCHEDULE,
                             TRIGGER_CONNECTOR, TRIGGER_AUTOPILOT)


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def start(db: Session, strategy_id: uuid.UUID, user: User, *,
          trigger: str = TRIGGER_MANUAL, now: datetime | None = None) -> PipelineRun:
    """Record that a run is starting, and commit before any stage runs.

    Raises HTTPException(404) for a strategy this user may not reach, through
    the same ownership check the REST routes use (R-C4).
    """
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown trigger_source: {trigger!r}")
    strategy = crm_service.owned_strategy(db, strategy_id, user)
    run = PipelineRun(strategy_id=strategy.id, started_by_user_id=user.id,
                      status=RUNNING, trigger_source=trigger, started_at=_now(now))
    db.add(run)
    db.commit()
    db.refresh(run)
    logger.info("pipeline_run_started", run_id=str(run.id), strategy_id=str(strategy.id),
                trigger_source=trigger)
    return run


def finish(db: Session, run: PipelineRun, status: str, *, summary: dict | None = None,
           error: str | None = None, now: datetime | None = None) -> PipelineRun:
    """Close a run. A run that is already finished is left alone.

    Re-finishing would overwrite the reason the first ending gave -- a retry
    reporting `completed` over a `failed` would hide the failure.
    """
    if status not in FINAL_STATUSES:
        raise ValueError(f"not a final status: {status!r}")
    if run.status in FINAL_STATUSES:
        logger.info("pipeline_run_already_finished", run_id=str(run.id), status=run.status)
        return run
    run.status = status
    run.finished_at = _now(now)
    if summary is not None:
        run.summary_json = summary
    if error is not None:
        run.error = error
    db.commit()
    db.refresh(run)
    logger.info("pipeline_run_finished", run_id=str(run.id), status=status)
    return run


def runs_for(db: Session, strategy_id: uuid.UUID, user: User, *,
             limit: int = 50) -> list[PipelineRun]:
    """This user's runs for one strategy, newest first.

    Owner-scoped like `start`: another account's strategy raises
    HTTPException(404). The check runs BEFORE the query, so not one row of
    another account is ever read (R-C4).
    """
    strategy = crm_service.owned_strategy(db, strategy_id, user)
    return list(db.execute(
        select(PipelineRun).where(PipelineRun.strategy_id == strategy.id)
        .order_by(PipelineRun.started_at.desc()).limit(limit)).scalars().all())
