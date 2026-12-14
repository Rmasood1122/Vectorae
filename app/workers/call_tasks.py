"""Feature Group 6: transcript analysis, off the webhook's request path.

A provider's end-of-call webhook must be acknowledged quickly or it retries;
a Claude analysis of a ten-minute transcript is not quick. So the webhook
stores the raw result and enqueues this. It runs on the `outreach` queue --
it is the phone channel's equivalent of reply routing, and routes the lead
the same way a reply does.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from app.db.base import SessionLocal
from app.db.models import Call
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="app.workers.call_tasks.analyze_call", bind=True, max_retries=2)
def analyze_call(self, call_id: str) -> str:
    from app.services import phone_calls  # noqa: PLC0415

    session = SessionLocal()
    try:
        call = session.get(Call, uuid.UUID(call_id))
        if call is None:
            return "missing"
        from app.services import usage_meter  # noqa: PLC0415

        with usage_meter.scope(session, strategy_id=call.strategy_id, user_id=call.user_id,
                               purpose="call_analysis"):
            return phone_calls.analyze(session, call)["outcome"]
    except Exception as exc:
        session.rollback()
        logger.exception("call analysis failed for %s -- retrying", call_id)
        raise self.retry(exc=exc, countdown=60)
    finally:
        session.close()


def enqueue_analysis(call_id) -> bool:
    """Never raises; tests monkeypatch this."""
    try:
        analyze_call.apply_async(args=[str(call_id)], retry=False)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not queue call analysis %s: %s", call_id, exc)
        return False


@celery_app.task(name="app.workers.call_tasks.voice_clone_housekeeping")
def voice_clone_housekeeping() -> dict:
    """Voice twin: retry provider deletes of revoked clones (`revoke_pending`)
    and revoke clones unused for voice_twin.RETENTION_YEARS (BIPA)."""
    from app.services import voice_twin  # noqa: PLC0415

    session = SessionLocal()
    try:
        return voice_twin.retry_pending(session)
    finally:
        session.close()


def _now() -> datetime:
    """The one clock read of the dialler's task. Tests replace it (R-G6)."""
    return datetime.now(timezone.utc)


@celery_app.task(name="app.workers.call_tasks.auto_dialler_sweep", bind=True, max_retries=0)
def auto_dialler_sweep(self) -> dict:
    """Every burst: the automatic dialler's one pass over every account
    (docs/features/auto-dialler.md). While `auto_dialler_enabled` is off it
    returns `{"skipped": "disabled"}` after one settings read.

    Not retried: a lead is claimed before it is dialled, so a retry would
    find it taken; what a failed run left undone the next burst picks up.
    The result carries ids and counts only."""
    from app.services import auto_dialler  # noqa: PLC0415

    session = SessionLocal()
    try:
        return auto_dialler.sweep(session, now=_now())
    except Exception as exc:  # noqa: BLE001 -- the class only: text can quote a row
        session.rollback()
        logger.error("auto_dialler_sweep_failed error=%s", type(exc).__name__)
        raise
    finally:
        session.close()
