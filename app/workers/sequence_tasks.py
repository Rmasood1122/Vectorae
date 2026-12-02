"""Celery tasks for sequence-campaign-duration.

The beat task fires hourly and marks COMPLETED every ACTIVE sequence whose
`campaign_ends_at` has passed, which the existing GAP-LV-08 gate then stops
from enrolling or sending further (app/services/sequence_admin.py
end_expired_campaigns).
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
