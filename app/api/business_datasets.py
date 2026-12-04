"""Shared business dataset endpoints. Spec: docs/features/business-dataset.md.

ADMIN (import once, manage):
  POST   /admin/datasets              import from an API URL (background task)
  POST   /admin/datasets/upload       import a CSV / JSON / JSON Lines file
  GET    /admin/datasets              list imports with their counts
  GET    /admin/datasets/{id}         one import (status, mapping, error)
  PATCH  /admin/datasets/{id}         switch a dataset on or off
  DELETE /admin/datasets/{id}         delete it and its rows

ANY SIGNED-IN USER (read-only aggregates, no individual rows):
  GET    /datasets/facets             top industries / states / cities
  POST   /strategies/{id}/leads/dataset-preview
                                      how many businesses match the criteria

Leads are sourced from the dataset with the existing
POST /strategies/{id}/leads/source and {"source": "dataset"}.
"""

from __future__ import annotations

import io
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.db.base import get_db
from app.db.models import BusinessDataset, Product, Strategy, User
from app.services import business_dataset
from app.workers import dataset_tasks

router = APIRouter(tags=["business-datasets"])

#: An upload is imported inside the request. Larger files: use the URL import
#: or scripts/import_business_dataset.py.
#: An upload is imported inside the request, streamed from the temporary file
#: the server spooled it to (never read into memory whole: the API has 512 MB
#: and an in-memory 100 MB upload OOM-killed it, 2026-11-09). Larger datasets:
#: import them from their API URL (background, sliced) or with the script.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
#: A JSON array is parsed whole, so it gets a smaller limit than CSV/JSON Lines.
MAX_JSON_ARRAY_BYTES = 10 * 1024 * 1024


class DatasetFromUrl(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=8, max_length=2048,
                     description="A Socrata/SODA2 JSON endpoint, e.g. "
                                 "https://data.texas.gov/resource/7358-krk7.json")
    column_mapping: dict[str, str] | None = Field(
        default=None, description="field -> source column, overriding auto-detection")


class DatasetPatch(BaseModel):
    active: bool


class PreviewRequest(BaseModel):
    icp_criteria: dict = Field(description="industries, keywords, locations")


def _out(d: BusinessDataset) -> dict:
    return {
        "id": str(d.id), "name": d.name, "source_url": d.source_url, "status": d.status,
        "active": d.active, "column_mapping": d.column_mapping_json,
        "rows_seen": d.rows_seen, "rows_imported": d.rows_imported,
        "rows_skipped": d.rows_skipped, "error": d.error,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "finished_at": d.finished_at.isoformat() if d.finished_at else None,
        # Last progress write; the admin page uses it to spot a stalled import.
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
        "resumable": _resumable(d),
    }


def _resumable(d: BusinessDataset) -> bool:
    """A URL import that failed or is still marked importing can be resumed.
    An upload cannot: its file is not kept."""
    return not (d.source_url or "").startswith("upload:") and d.status in ("importing",
                                                                              "failed")


def _get(db: Session, dataset_id: uuid.UUID) -> BusinessDataset:
    dataset = db.get(BusinessDataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="dataset not found")
    return dataset


# --------------------------------------------------------------------------
# Admin
# --------------------------------------------------------------------------


@router.post("/admin/datasets", status_code=202)
def import_from_url(body: DatasetFromUrl, db: Session = Depends(get_db),
                    admin: User = Depends(require_admin)) -> dict:
    try:
        url = business_dataset.validate_source_url(body.url)
        if body.column_mapping:
            for field in body.column_mapping:
                if field not in business_dataset.COLUMN_ALIASES:
                    raise business_dataset.DatasetError(f"unknown field '{field}'")
    except business_dataset.DatasetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    dataset = BusinessDataset(name=body.name.strip(), source_url=url, imported_by=admin.id)
    db.add(dataset)
    db.commit()
    db.refresh(dataset)
    queued = dataset_tasks.enqueue_url_import(dataset.id, body.column_mapping)
    return {**_out(dataset), "queued": queued}


@router.post("/admin/datasets/upload", status_code=201)
def import_upload(file: UploadFile = File(...), name: str = Form(...),
                  column_mapping: str | None = Form(None),
                  db: Session = Depends(get_db),
                  admin: User = Depends(require_admin)) -> dict:
    """A plain `def`: FastAPI runs it in a thread pool, so a long import does
    not block the event loop (and every other request) while it runs."""
    import json  # noqa: PLC0415

    filename = (file.filename or "").lower()
    if not filename.endswith((".csv", ".json", ".jsonl", ".ndjson")):
        raise HTTPException(status_code=400, detail="upload a .csv, .json, .jsonl or .ndjson file")
    override = None
    if column_mapping:
        try:
            override = json.loads(column_mapping)
            assert isinstance(override, dict)
        except (ValueError, AssertionError):
            raise HTTPException(status_code=422,
                                detail="column_mapping must be a JSON object") from None
    size = _upload_size(file)
    is_array = filename.endswith(".json")
    limit = MAX_JSON_ARRAY_BYTES if is_array else MAX_UPLOAD_BYTES
    if size > limit:
        raise HTTPException(status_code=413, detail=(
            f"file is over {limit // (1024 * 1024)} MB -- import a large dataset from its API "
            "URL (Import dataset), or with scripts/import_business_dataset.py"))
    dataset = BusinessDataset(name=name.strip()[:200] or "upload",
                              source_url=f"upload:{file.filename}"[:2048], imported_by=admin.id)
    db.add(dataset)
    db.commit()
    file.file.seek(0)
    stream = io.TextIOWrapper(file.file, encoding="utf-8-sig", newline="")
    try:
        if filename.endswith(".csv"):
            rows = business_dataset.iter_csv(stream)
        elif is_array:
            rows = business_dataset.iter_json(stream.read().encode("utf-8"))
        else:
            rows = business_dataset.iter_json_lines(stream)
        business_dataset.import_rows(db, dataset, rows, override)
    except (business_dataset.DatasetError, UnicodeDecodeError) as exc:
        db.refresh(dataset)
        if dataset.status != "failed":
            dataset.status, dataset.error = "failed", str(exc)[:2000]
            db.commit()
        raise HTTPException(status_code=422, detail={"message": str(exc),
                                                     "dataset": _out(dataset)}) from None
    finally:
        stream.detach()  # leave the spooled file to FastAPI to close
    db.refresh(dataset)
    return _out(dataset)


def _upload_size(file: UploadFile) -> int:
    """The upload's size without reading it into memory."""
    if getattr(file, "size", None) is not None:
        return int(file.size)
    file.file.seek(0, io.SEEK_END)
    size = file.file.tell()
    file.file.seek(0)
    return size


@router.get("/admin/datasets")
def list_datasets(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict:
    rows = db.execute(select(BusinessDataset)
                      .order_by(BusinessDataset.created_at.desc())).scalars().all()
    return {"items": [_out(d) for d in rows]}


@router.get("/admin/datasets/{dataset_id}")
def get_dataset(dataset_id: uuid.UUID, db: Session = Depends(get_db),
                _: User = Depends(require_admin)) -> dict:
    dataset = _get(db, dataset_id)
    return {**_out(dataset), "facets": business_dataset.facets(db, dataset_id=dataset.id,
                                                               limit=20)}


@router.post("/admin/datasets/{dataset_id}/resume", status_code=202)
def resume_dataset(dataset_id: uuid.UUID, db: Session = Depends(get_db),
                   _: User = Depends(require_admin)) -> dict:
    """Continue an interrupted URL import from the page it reached (the worker
    can be restarted mid-import). Idempotent: rows already written are
    upserted again, never duplicated."""
    dataset = _get(db, dataset_id)
    if not _resumable(dataset):
        raise HTTPException(status_code=409, detail=(
            "only an unfinished import from a URL can be resumed"))
    dataset.status, dataset.error, dataset.finished_at = "importing", None, None
    db.commit()
    queued = dataset_tasks.enqueue_url_import(dataset.id, None, resume=True)
    return {**_out(dataset), "queued": queued}


@router.patch("/admin/datasets/{dataset_id}")
def patch_dataset(dataset_id: uuid.UUID, body: DatasetPatch, db: Session = Depends(get_db),
                  _: User = Depends(require_admin)) -> dict:
    dataset = _get(db, dataset_id)
    dataset.active = body.active
    db.commit()
    return _out(dataset)


@router.delete("/admin/datasets/{dataset_id}", status_code=204, response_model=None)
def delete_dataset(dataset_id: uuid.UUID, db: Session = Depends(get_db),
                   _: User = Depends(require_admin)) -> None:
    from sqlalchemy import delete  # noqa: PLC0415

    from app.db.models import BusinessRecord  # noqa: PLC0415

    dataset = _get(db, dataset_id)
    # Rows first: SQLite (tests) does not enforce ON DELETE CASCADE.
    db.execute(delete(BusinessRecord).where(BusinessRecord.dataset_id == dataset.id))
    db.delete(dataset)
    db.commit()


# --------------------------------------------------------------------------
# Users
# --------------------------------------------------------------------------


@router.get("/datasets/facets")
def dataset_facets(limit: int = Query(default=50, ge=1, le=200),
                   db: Session = Depends(get_db),
                   _: User = Depends(get_current_user)) -> dict:
    return business_dataset.facets(db, limit=limit)


@router.post("/strategies/{strategy_id}/leads/dataset-preview")
def dataset_preview(strategy_id: uuid.UUID, body: PreviewRequest,
                    db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_user)) -> dict:
    strategy = db.get(Strategy, strategy_id)
    product = db.get(Product, strategy.product_id) if strategy else None
    if product is None or product.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="strategy not found")
    # Criteria the dataset cannot filter on are reported as matching nothing,
    # which is what a search with them returns (business_dataset.search).
    total = (business_dataset.count(db, body.icp_criteria)
             if business_dataset.can_filter(body.icp_criteria) else 0)
    used = len(business_dataset.already_used(db, strategy.id))
    return {"matching": total, "already_sourced": used,
            "available": max(total - used, 0), "criteria": body.icp_criteria}
