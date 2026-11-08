"""Bulk import API routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.models import User, BulkImport, Strategy
from app.db.session import get_db
from app.services.bulk_import import BulkImportService


router = APIRouter(prefix="/bulk-import", tags=["bulk-import"])


@router.post("/upload")
async def upload_bulk_import(
    file: UploadFile = File(...),
    strategy_id: str | None = Form(None),
    current_user: Annotated[User, Depends(get_current_user)] = None,
    db: Annotated[Session, Depends(get_db)] = None,
):
    """Upload and validate a CSV file for bulk import.

    `strategy_id` names the strategy the leads go to. Every lead belongs to a
    strategy, so without it the import creates nothing; it must be one of the
    caller's own strategies (404 otherwise -- never reveal another account's)."""

    if not file.filename.endswith(".csv"):
        raise HTTPException(status_code=400, detail="File must be CSV format")

    strategy_uuid = None
    if strategy_id:
        from app.services import notifications  # noqa: PLC0415

        try:
            strategy_uuid = uuid.UUID(strategy_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid strategy ID")
        strategy = db.get(Strategy, strategy_uuid)
        if strategy is None or notifications.owner_of_strategy(db, strategy) != current_user.id:
            raise HTTPException(status_code=404, detail="Strategy not found")

    content = await file.read()

    service = BulkImportService(db)
    job = service.create_import_job(
        user_id=current_user.id,
        filename=file.filename,
        csv_content=content,
        strategy_id=strategy_uuid,
    )

    return {
        "import_id": str(job.id),
        "status": job.status.value,
        "filename": job.filename,
        "validation_complete": job.status.value in ["ready_for_preview", "failed"],
        # Why the file was refused, for the dialog to show. Only the parser's
        # own messages (ParseError) -- never an unexpected exception's text.
        "error": (job.error_summary or {}).get("parse_error"),
        "total_rows": job.total_rows,
        "valid_rows": job.valid_rows,
        "failed_rows": job.failed_rows,
    }


@router.get("/{import_id}/preview")
async def get_preview(
    import_id: str,
    current_user: Annotated[User, Depends(get_current_user)] = None,
    db: Annotated[Session, Depends(get_db)] = None,
):
    """Get preview of a bulk import job."""

    try:
        job_id = uuid.UUID(import_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid import ID")

    service = BulkImportService(db)

    try:
        preview = service.get_preview(job_id, current_user.id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    return preview


@router.post("/{import_id}/confirm")
async def confirm_import(
    import_id: str,
    current_user: Annotated[User, Depends(get_current_user)] = None,
    db: Annotated[Session, Depends(get_db)] = None,
):
    """Confirm bulk import and start processing."""

    try:
        job_id = uuid.UUID(import_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid import ID")

    service = BulkImportService(db)

    try:
        job = service.confirm_import(job_id, current_user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Trigger Celery task to process the import
    from app.workers.bulk_import_worker import process_bulk_import
    process_bulk_import.delay(str(job.id))

    return {
        "import_id": str(job.id),
        "status": job.status.value,
    }


@router.get("/jobs")
async def list_bulk_imports(
    skip: int = 0,
    limit: int = 10,
    current_user: Annotated[User, Depends(get_current_user)] = None,
    db: Annotated[Session, Depends(get_db)] = None,
):
    """List bulk import jobs for the current user."""

    query = db.query(BulkImport).filter(
        BulkImport.user_id == current_user.id
    ).order_by(BulkImport.created_at.desc(), BulkImport.id.desc())

    total = query.count()
    jobs = query.offset(skip).limit(limit).all()

    return {
        "total": total,
        "items": [
            {
                "import_id": str(job.id),
                "filename": job.filename,
                "status": job.status.value,
                "total_rows": job.total_rows,
                "valid_rows": job.valid_rows,
                "failed_rows": job.failed_rows,
                "created_leads": job.created_leads,
                "created_at": job.created_at.isoformat() if job.created_at else None,
                "import_started_at": job.import_started_at.isoformat() if job.import_started_at else None,
                "import_completed_at": job.import_completed_at.isoformat() if job.import_completed_at else None,
            }
            for job in jobs
        ]
    }
