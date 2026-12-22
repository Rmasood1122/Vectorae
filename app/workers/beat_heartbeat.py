"""
Celery Beat heartbeat task.

Writes the current UNIX timestamp to the Redis key `celery:heartbeat` every 60 seconds.
The /health endpoint reads this key to determine if Celery Beat (and by extension,
any workers processing Beat-scheduled tasks) is alive.

Register in your Celery Beat schedule:
    CELERY_BEAT_SCHEDULE = {
        ...
        "celery-heartbeat": {
            "task": "app.workers.beat_heartbeat.refresh_celery_heartbeat",
            "schedule": 60.0,  # every 60 seconds
        },
        ...
    }
"""
from __future__ import annotations

import threading
import time

from celery.signals import worker_ready

from app.workers.celery_app import celery_app
from app.core.logging import get_logger

logger = get_logger("workers.beat_heartbeat")

HEARTBEAT_KEY = "celery:heartbeat"
HEARTBEAT_KEY_TTL = 300  # seconds — expire if Beat stops running


# Written by the worker's MAIN process, not by a task: with one worker slot a
# long job holds the heartbeat task back, and a busy worker looked like a dead
# one on the public status page.
WORKER_KEY = "celery:worker"
WORKER_KEY_TTL = 180
_WORKER_BEAT_SECONDS = 60


def mark_worker_alive() -> None:
    try:
        from app.core.redis_client import get_sync_redis
        get_sync_redis().set(WORKER_KEY, str(time.time()), ex=WORKER_KEY_TTL)
    except Exception as e:
        logger.warning("worker_alive_mark_failed", error_type=type(e).__name__)


@worker_ready.connect
def start_worker_alive_thread(**_kwargs) -> None:
    def loop() -> None:
        while True:
            mark_worker_alive()
            time.sleep(_WORKER_BEAT_SECONDS)

    threading.Thread(target=loop, name="worker-alive", daemon=True).start()


@celery_app.task(name="app.workers.beat_heartbeat.refresh_celery_heartbeat", bind=True)
def refresh_celery_heartbeat(self) -> dict:
    """
    Minute-interval task that proves Celery Beat is scheduling tasks
    and at least one worker is processing them.
    """
    try:
        from app.core.redis_client import get_sync_redis
        redis = get_sync_redis()
        ts = time.time()
        redis.set(HEARTBEAT_KEY, str(ts), ex=HEARTBEAT_KEY_TTL)
        logger.debug("celery_heartbeat_refreshed", timestamp=ts)
        return {"status": "ok", "timestamp": ts}
    except Exception as e:
        logger.error("celery_heartbeat_failed", error=str(e))
        raise
