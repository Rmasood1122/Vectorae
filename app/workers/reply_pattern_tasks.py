"""Weekly beat job: learn which copy patterns get each account replies.

The reading itself is app/services/reply_patterns.py; the result steers the
emails written until the next run (docs/features/reply-patterns.md).
"""

from __future__ import annotations

from app.core.logging import get_logger
from app.workers.celery_app import celery_app

logger = get_logger("workers.reply_pattern_tasks")


@celery_app.task(name="app.workers.reply_pattern_tasks.learn_reply_patterns")
def learn_reply_patterns() -> dict:
    """Not retried: accounts are isolated inside the run, and a retry would
    store a second reading for those that succeeded."""
    from app.db.base import SessionLocal  # noqa: PLC0415
    from app.services import reply_patterns  # noqa: PLC0415

    with SessionLocal() as db:
        result = reply_patterns.run_all(db)
    logger.info("reply_patterns_weekly_complete", **result)
    return result
