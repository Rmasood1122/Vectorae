"""Celery task for the daily call sheet (docs/features/daily-call-sheet.md).

One beat entry, once a day. The task decides what "today" is: it passes
today's UTC date to `call_sheet.send_daily`, which does nothing while
CALL_SHEET_ENABLED is off. `send_daily` reads the clock only to stamp
`finished_at` on a run row; no choice it makes depends on the time.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.core.logging import get_logger
from app.workers.celery_app import celery_app

logger = get_logger("workers.call_sheet_tasks")


@celery_app.task(
    name="app.workers.call_sheet_tasks.send_daily_call_sheet",
    bind=True,
    max_retries=0,
)
def send_daily_call_sheet(self) -> dict:
    """Daily: mail today's call sheet, at most once per date.

    Not retried: the run row is claimed before the first send, so a retry
    would find the date taken and send nothing. A run that fails is closed as
    `failed` by `send_daily` and reported by its row and an error log line;
    a run that was killed is reported by the next date's run. The leads are
    listed on the next date."""
    from app.db.base import SessionLocal  # noqa: PLC0415
    from app.services import call_sheet  # noqa: PLC0415

    try:
        with SessionLocal() as db:
            return call_sheet.send_daily(db, datetime.now(timezone.utc).date())
    except Exception as exc:  # noqa: BLE001 -- the class only: text can quote a row
        logger.error("call_sheet_task_failed", error=type(exc).__name__)
        raise
