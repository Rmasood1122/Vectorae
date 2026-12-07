"""Celery task for the daily call sheet (docs/features/daily-call-sheet.md).

One beat entry, started every hour. Beat runs on UTC, which does not follow
daylight saving, so the task decides whether this is the hour: it reads the
clock once, asks `call_sheet.due_date` whether the local clock of
CALL_SHEET_TIMEZONE reads CALL_SHEET_HOUR_LOCAL, and then passes that LOCAL
date to `call_sheet.send_daily`. A start in a LATER hour of the same local
date (`call_sheet.late_date`) does the same, so a day whose wanted hour was
missed still gets its sheet; the run row lets only one start per date send.
Before the wanted hour it returns without opening a database session.
`send_daily` reads the clock only to stamp `finished_at` on a run row; no
choice it makes depends on the time.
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
    """Hourly: mail today's call sheet if this is the local hour for it, or
    if that hour has passed and the date has no run yet, at most once per
    local date.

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
        now = _now()
        hours_late = 0
        today = call_sheet.due_date(now, settings.call_sheet_hour_local,
                                    settings.call_sheet_timezone)
        if today is None:
            # Not the hour. If the hour has already passed today, this start
            # may be the first one that got through (worker down, queue
            # behind): send that date's sheet now. The run row refuses it
            # when the date was already taken.
            late = call_sheet.late_date(now, settings.call_sheet_hour_local,
                                        settings.call_sheet_timezone)
            if late is None:
                return {"skipped": "not_the_hour"}
            today, hours_late = late
        with base.SessionLocal() as db:
            result = call_sheet.send_daily(db, today, quiet_if_done=bool(hours_late))
        if hours_late and "skipped" not in result:
            # Numbers and the date only.
            logger.warning("call_sheet_sent_late", run_date=today.isoformat(),
                           hours_late=hours_late)
        return result
    except Exception as exc:  # noqa: BLE001 -- the class only: text can quote a row
        logger.error("call_sheet_task_failed", error=type(exc).__name__)
        raise
