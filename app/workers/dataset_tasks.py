"""Import a shared business dataset from an API URL, in the background.

A full registry is large (TDLR "All Licenses" is ~967k rows), so the admin
endpoint only creates the dataset row and queues this task. The work itself is
app/services/business_dataset.py::import_rows over iter_socrata.

SLICES. The worker has 512 MB and every task a hard limit of
pipeline_step_timeout_seconds + 60 (360 s). So one task never imports the whole
dataset: it reads one SLICE (at most SLICE_PAGES pages of 2,000 rows, and no new
page after SLICE_SECONDS), commits it, and queues the next slice of itself. The
first TDLR import tried 50,000 rows in one page inside one task and was
OOM-killed (2026-11-09).

CRASH-SAFE. A slice always continues from the dataset's committed progress
(rows_seen), so a restarted worker, a re-delivered message (acks_late) or the
admin's Resume button carries on instead of starting again. Only one slice of a
dataset runs at a time (a PostgreSQL advisory lock); a second one exits.
"""

import logging
import time
import uuid
from contextlib import contextmanager

from app.db.base import SessionLocal
from app.db.models import BusinessDataset
from app.services import business_dataset
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

SLICE_PAGES = 50        # 100,000 rows at most per task
SLICE_SECONDS = 180     # no new page after this; the hard task limit is 360 s


@contextmanager
def _dataset_lock(session, dataset_id: uuid.UUID):
    """Yield True when this process holds the dataset's import lock, False when
    another slice holds it. A session-level PostgreSQL advisory lock on its own
    connection: released on exit, and by PostgreSQL if the worker dies.
    Other databases (the SQLite test suite) always get True."""
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        yield True
        return
    from sqlalchemy import text  # noqa: PLC0415

    key = int.from_bytes(dataset_id.bytes[:8], "big", signed=True)
    with bind.connect() as conn:
        got = bool(conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar())
        try:
            yield got
        finally:
            if got:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})


def import_from_url_impl(session, dataset_id: uuid.UUID, override: dict | None = None,
                         fetch=None, resume: bool = False, *,
                         slice_pages: int = SLICE_PAGES,
                         slice_seconds: float = SLICE_SECONDS,
                         enqueue=None) -> BusinessDataset | None:
    """Import ONE slice. Queues the next slice (through `enqueue`, default
    enqueue_url_import) until the source is exhausted, then marks the dataset
    ready. Returns None when another slice already holds the dataset."""
    dataset = session.get(BusinessDataset, dataset_id)
    if dataset is None:
        raise LookupError(f"dataset {dataset_id} not found")
    if dataset.status == "ready":
        return dataset  # a duplicate message after the end: nothing to do
    enqueue = enqueue or enqueue_url_import
    with _dataset_lock(session, dataset.id) as held:
        if not held:
            logger.info("dataset %s: another slice is running; this one exits", dataset_id)
            return None
        session.refresh(dataset)
        # Always continue from committed progress: a re-delivered message or a
        # restarted chain must not start again from row 0.
        start = business_dataset.resume_offset(dataset) if (resume or dataset.rows_seen) else 0
        state: dict = {}
        rows = business_dataset.iter_socrata(
            dataset.source_url, fetch=fetch, start_offset=start, max_pages=slice_pages,
            deadline=time.monotonic() + slice_seconds, state=state)
        business_dataset.import_rows(session, dataset, rows, override, start_seen=start,
                                     finalize=False)
        if state.get("exhausted"):
            return business_dataset.finish_import(session, dataset)
    logger.info("dataset %s: %s rows read, next slice queued", dataset.id, dataset.rows_seen)
    if not enqueue(dataset.id, override, resume=True):
        logger.warning("dataset %s: next slice could not be queued; Resume continues it",
                       dataset.id)
    return dataset


@celery_app.task(name="datasets.import_from_url", acks_late=True)
def import_from_url(dataset_id: str, override: dict | None = None,
                    resume: bool = False) -> dict:
    session = SessionLocal()
    try:
        dataset = import_from_url_impl(session, uuid.UUID(dataset_id), override,
                                       resume=resume)
        if dataset is None:
            return {"status": "skipped"}
        return {"status": dataset.status, "rows_seen": dataset.rows_seen}
    except Exception:  # noqa: BLE001 -- the reason is already on the dataset row
        logger.exception("dataset %s import failed", dataset_id)
        return {"status": "failed"}
    finally:
        session.close()


def enqueue_url_import(dataset_id, override: dict | None = None,
                       resume: bool = False) -> bool:
    """Queue the import. The one publish point (tests replace it)."""
    try:
        import_from_url.delay(str(dataset_id), override, resume)
        return True
    except Exception:  # noqa: BLE001 -- broker down: the dataset stays "importing"
        logger.exception("could not queue dataset %s import", dataset_id)
        return False
