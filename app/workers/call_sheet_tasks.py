"""Celery task for the daily call sheet (docs/features/daily-call-sheet.md).

One beat entry, started every hour. Beat runs on UTC, which does not follow
daylight saving, so the task decides whether this is the hour: it reads the
clock once, asks `call_sheet.due_date` whether the local clock of
CALL_SHEET_TIMEZONE reads CALL_SHEET_HOUR_LOCAL, and only then passes that
LOCAL date to `call_sheet.send_daily`. In every other hour it returns without
opening a database session. `send_daily` reads the clock only to stamp
`finished_at` on a run row; no choice it makes depends on the time.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.core.logging import get_logger
from app.workers.celery_app import celery_app

logger = get_logger("workers.call_sheet_tasks")


def _now() -> datetime:
    """The one clock read. Tests replace it (R-G6)."""
    return datetime.now(timezone.utc)


@celery_app.task(
    name="app.workers.call_sheet_tasks.send_daily_call_sheet",
    bind=True,
    max_retries=0,
)
def send_daily_call_sheet(self) -> dict:
    """Hourly: mail today's call sheet if this is the local hour for it, at
    most once per local date.

    Not retried: the run row is claimed before the first send, so a retry
    would find the date taken and send nothing. A run that fails is closed as
    `failed` by `send_daily` and reported by its row and an error log line;
    a run that was killed is reported by the next date's run. The leads are
    listed on the next date."""
    from app.config import settings  # noqa: PLC0415
    from app.db import base  # noqa: PLC0415
    from app.services import call_sheet  # noqa: PLC0415

    if not settings.call_sheet_enabled:
        return {"skipped": "disabled"}
    try:
        today = call_sheet.due_date(_now(), settings.call_sheet_hour_local,
                                    settings.call_sheet_timezone)
        if today is None:
            return {"skipped": "not_the_hour"}
        with base.SessionLocal() as db:
            return call_sheet.send_daily(db, today)
    except Exception as exc:  # noqa: BLE001 -- the class only: text can quote a row
        logger.error("call_sheet_task_failed", error=type(exc).__name__)
        raise
