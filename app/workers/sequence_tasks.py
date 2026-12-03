"""Celery tasks for sequences: two hourly beat sweeps.

`end_expired_campaigns` marks COMPLETED every ACTIVE sequence whose
`campaign_ends_at` has passed, which the existing GAP-LV-08 gate then stops
from enrolling or sending further (app/services/sequence_admin.py
end_expired_campaigns).

`standing_enrollment_sweep` enrols verified leads into every standing
sequence that is switched on and inside its auto-enrol period, so the feature
runs unattended (app/services/standing_enrollment.py sweep;
docs/features/standing-sequence.md).
"""

from __future__ import annotations

from app.workers.celery_app import celery_app
from app.core.logging import get_logger

logger = get_logger("workers.sequence_tasks")


@celery_app.task(
    name="app.workers.sequence_tasks.end_expired_campaigns",
    bind=True,
    max_retries=2,
    default_retry_delay=60,
)
def end_expired_campaigns(self) -> dict:
    """Hourly: stop every sequence whose campaign duration has elapsed."""
    try:
        from app.db.base import SessionLocal  # noqa: PLC0415
        from app.services import sequence_admin  # noqa: PLC0415

        with SessionLocal() as db:
            result = sequence_admin.end_expired_campaigns(db)
        logger.info("campaign_duration_sweep_complete", ended=result["ended"])
        return result
    except Exception as exc:  # noqa: BLE001
        logger.error("campaign_duration_sweep_failed", error=str(exc))
        raise self.retry(exc=exc)


@celery_app.task(
    name="app.workers.sequence_tasks.standing_enrollment_sweep",
    bind=True,
    max_retries=0,
)
def standing_enrollment_sweep(self) -> dict:
    """Hourly: enrol verified leads into every switched-on standing sequence.

    Not retried: a retry would run the whole sweep again minutes later, and
    the next hourly run picks up whatever this one missed. One strategy's
    failure is isolated and counted inside the sweep itself."""
    from app.db.base import SessionLocal  # noqa: PLC0415
    from app.services import standing_enrollment  # noqa: PLC0415

    try:
        with SessionLocal() as db:
            result = standing_enrollment.sweep(db)
    except Exception as exc:  # noqa: BLE001 -- the class only: text can quote a row
        logger.error("standing_enrollment_sweep_failed", error=type(exc).__name__)
        raise
    logger.info("standing_enrollment_sweep_complete", **result)
    return result
