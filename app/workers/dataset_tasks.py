"""Import a shared business dataset from an API URL, in the background.

A full registry is large (TDLR "All Licenses" is ~967k rows), so the admin
endpoint only creates the dataset row and queues this task. The work itself is
app/services/business_dataset.py::import_rows over iter_socrata, which pages
past the API's default 1,000-row limit and commits every chunk.
"""

import logging
import uuid

from app.db.base import SessionLocal
from app.db.models import BusinessDataset
from app.services import business_dataset
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def import_from_url_impl(session, dataset_id: uuid.UUID, override: dict | None = None,
                         fetch=None, resume: bool = False) -> BusinessDataset:
    """resume=True continues an interrupted import from the page it was on
    (the free-plan worker can be restarted mid-import)."""
    dataset = session.get(BusinessDataset, dataset_id)
    if dataset is None:
        raise LookupError(f"dataset {dataset_id} not found")
    start = business_dataset.resume_offset(dataset) if resume else 0
    rows = business_dataset.iter_socrata(dataset.source_url, fetch=fetch, start_offset=start)
    return business_dataset.import_rows(session, dataset, rows, override, start_seen=start)


@celery_app.task(name="datasets.import_from_url", acks_late=True)
def import_from_url(dataset_id: str, override: dict | None = None,
                    resume: bool = False) -> dict:
    session = SessionLocal()
    try:
        dataset = import_from_url_impl(session, uuid.UUID(dataset_id), override,
                                       resume=resume)
        return {"status": dataset.status, "rows_imported": dataset.rows_imported}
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
