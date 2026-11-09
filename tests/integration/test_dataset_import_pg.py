"""Shared-dataset URL import against REAL PostgreSQL.

The import runs as a chain of short slices (app/workers/dataset_tasks.py). Only
one slice of a dataset may run at a time -- a re-delivered message, a Resume
click and a running chain could otherwise race on the same rows. That is a
PostgreSQL advisory lock, which SQLite does not have, so it is proven here.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from sqlalchemy import select

from app.db import models as m
from app.services import business_dataset as bd
from app.workers import dataset_tasks


def _dataset(db):
    ds = m.BusinessDataset(name="TDLR", source_url="https://data.texas.gov/x.json")
    db.add(ds)
    db.commit()
    return ds


def _fetch(total):
    def fetch(url):
        q = parse_qs(urlparse(url).query)
        offset, limit = int(q["$offset"][0]), int(q["$limit"][0])
        return [{"business_name": f"B{i}", "license_number": f"L{i}"}
                for i in range(offset, min(offset + limit, total))]
    return fetch


def test_only_one_slice_of_a_dataset_runs_at_a_time(db_session):
    ds = _dataset(db_session)
    with dataset_tasks._dataset_lock(db_session, ds.id) as first:
        assert first is True
        with dataset_tasks._dataset_lock(db_session, ds.id) as second:
            assert second is False
        # While held, a slice for this dataset exits without reading anything.
        fetched = []
        result = dataset_tasks.import_from_url_impl(
            db_session, ds.id, fetch=lambda url: fetched.append(url) or [],
            enqueue=lambda *a, **k: True)
        assert result is None and fetched == []
    # Released: the next one gets it.
    with dataset_tasks._dataset_lock(db_session, ds.id) as again:
        assert again is True


def test_a_sliced_import_completes_on_postgres(db_session):
    ds = _dataset(db_session)
    total = bd.SOCRATA_PAGE_SIZE + 250
    queued = []
    enqueue = lambda dataset_id, override=None, resume=False: queued.append(1) or True  # noqa: E731
    dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=_fetch(total),
                                       slice_pages=1, enqueue=enqueue)
    dataset_tasks.import_from_url_impl(db_session, ds.id, fetch=_fetch(total), resume=True,
                                       slice_pages=1, enqueue=enqueue)
    db_session.refresh(ds)
    assert ds.status == "ready" and ds.rows_imported == total and queued == [1]
    keys = db_session.execute(select(m.BusinessRecord.external_key)
                              .where(m.BusinessRecord.dataset_id == ds.id)).scalars().all()
    assert len(keys) == len(set(keys)) == total
