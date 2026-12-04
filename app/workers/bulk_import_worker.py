"""Celery worker for bulk import lead creation."""

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.db.models import (
    BulkImport,
    BulkImportRow,
    BulkImportStatus,
    BulkImportRowStatus,
    Lead,
    LeadStatus,
)
from app.services import event_bus
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

NO_STRATEGY = ("This import is not linked to a strategy, so no lead was created. "
               "Import from the strategy's page.")


def _start_verification(db: Session, job: BulkImport, lead_ids: list[uuid.UUID]) -> dict:
    """Send the import's new leads through the email check (Hunter), the
    same verify -> finalize stages sourced leads use, so the verified ones can
    be launched in a sequence. Imported leads are never Autopilot's: Autopilot
    enrolls only its own batches. Never raises -- the leads are imported
    whatever happens here; a failure is logged and reported in the result."""
    from app.workers import lead_tasks  # noqa: PLC0415

    if not lead_ids:
        return {"queued": 0}
    try:
        batch = lead_tasks.prepare_import_verification(db, job.strategy_id, lead_ids)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.exception("bulk import %s: could not prepare the email check", job.id)
        return {"queued": 0, "error": type(exc).__name__}
    if batch is None:
        return {"queued": 0}
    queued = int(db.execute(select(func.count(Lead.id)).where(
        Lead.batch_id == batch.id, Lead.status == LeadStatus.EMAIL_FOUND)).scalar_one())
    try:
        lead_tasks.start_import_verification_chain(str(batch.id))
    except Exception as exc:  # noqa: BLE001 -- broker down
        logger.exception("bulk import %s: could not start the email check", job.id)
        batch.error = f"{type(exc).__name__}: {exc}"
        db.commit()
        return {"batch_id": str(batch.id), "queued": queued, "error": type(exc).__name__}
    return {"batch_id": str(batch.id), "queued": queued}


@celery_app.task(bind=True)
def process_bulk_import(self, job_id: str, db: Session | None = None) -> dict:
    """Process validated rows from a bulk import job and create leads.

    Fetches the job, iterates through validated rows, checks for duplicates,
    creates leads, and updates job/row status with comprehensive error tracking.

    Args:
        job_id: UUID string of the BulkImport job
        db: Optional database session (for testing); if None, creates new session

    Returns:
        dict with created/failed/total counts, error summary, and status
    """
    should_close = False
    if db is None:
        db = SessionLocal()
        should_close = True

    try:
        # Fetch the job
        job_uuid = uuid.UUID(job_id)
        job = db.query(BulkImport).filter(BulkImport.id == job_uuid).first()

        if not job:
            logger.error(f"BulkImport job {job_id} not found")
            return {"error": f"BulkImport job {job_id} not found"}

        # Every lead belongs to a strategy (leads.strategy_id is NOT NULL). A
        # job without one would fail each row on the constraint; say why once.
        if job.strategy_id is None:
            job.status = BulkImportStatus.FAILED
            job.created_leads = 0
            job.import_completed_at = datetime.now(timezone.utc)
            job.error_summary = {"import_errors": [{"row": None, "error": NO_STRATEGY}]}
            db.commit()
            logger.warning("BulkImport job %s has no strategy; nothing imported", job_id)
            return {"error": NO_STRATEGY, "status": job.status.value}

        # Mark import as started
        job.status = BulkImportStatus.IMPORTING
        job.import_started_at = datetime.now(timezone.utc)
        db.add(job)
        db.flush()

        logger.info(f"Starting bulk import job {job_id} with strategy {job.strategy_id}")

        # Fetch all validated rows for this job
        rows = (
            db.query(BulkImportRow)
            .filter(
                BulkImportRow.bulk_import_id == job.id,
                BulkImportRow.status == BulkImportRowStatus.VALIDATED,
            )
            .all()
        )

        created_count = 0
        created_ids: list[uuid.UUID] = []
        skipped_count = 0
        failed_count = 0
        import_errors = []

        # Process each row
        for row in rows:
            try:
                email = row.raw_data_json.get("email", "").lower()
                if not email:
                    raise ValueError("Email is required")

                # Check for duplicate email in strategy
                existing_lead = (
                    db.query(Lead)
                    .filter(
                        Lead.strategy_id == job.strategy_id,
                        Lead.email == email,
                    )
                    .first()
                )

                if existing_lead:
                    # Mark as skipped
                    row.status = BulkImportRowStatus.SKIPPED
                    row.error_message = f"Duplicate email {email} in strategy"
                    db.add(row)
                    skipped_count += 1
                    logger.info(f"Row {row.row_number}: Skipped duplicate email")
                    continue

                # Create new lead
                lead = Lead(
                    id=uuid.uuid4(),
                    strategy_id=job.strategy_id,
                    batch_id=None,
                    source="bulk_import",
                    external_id=None,
                    full_name=row.raw_data_json.get("client_name"),
                    title=row.raw_data_json.get("title"),
                    email=email,
                    phone=row.raw_data_json.get("phone"),
                    company=row.raw_data_json.get("company"),
                    linkedin_url=(row.raw_data_json.get("linkedin_url") or None),
                    status=LeadStatus.SOURCED,
                )
                db.add(lead)
                db.flush()  # Flush to get the lead ID

                # Mark row as imported
                row.status = BulkImportRowStatus.IMPORTED
                row.lead_id = lead.id
                db.add(row)
                created_count += 1
                created_ids.append(lead.id)
                logger.info(f"Row {row.row_number}: Created lead {lead.id}")

            except IntegrityError as e:
                db.rollback()
                error_msg = f"Constraint violation: {str(e)[:100]}"
                row.status = BulkImportRowStatus.FAILED
                row.error_message = error_msg
                db.add(row)
                failed_count += 1
                import_errors.append({"row": row.row_number, "error": error_msg})
                # The database's own text can quote the row (R-S5): type only.
                logger.warning(f"Row {row.row_number}: constraint violation "
                               f"({type(e).__name__})")

            except ValueError as e:
                error_msg = str(e)
                row.status = BulkImportRowStatus.FAILED
                row.error_message = error_msg
                db.add(row)
                failed_count += 1
                import_errors.append({"row": row.row_number, "error": error_msg})
                logger.warning(f"Row {row.row_number}: validation error "
                               "(the reason is on the import row)")

            except Exception as e:
                error_msg = f"Unexpected error: {str(e)[:100]}"
                row.status = BulkImportRowStatus.FAILED
                row.error_message = error_msg
                db.add(row)
                failed_count += 1
                import_errors.append({"row": row.row_number, "error": error_msg})
                logger.error(f"Row {row.row_number}: unexpected error "
                             f"({type(e).__name__})")

        # Determine final job status
        all_failed = created_count == 0 and skipped_count == 0 and failed_count == len(rows) and len(rows) > 0
        job.status = BulkImportStatus.FAILED if all_failed else BulkImportStatus.COMPLETED
        job.created_leads = created_count
        job.failed_rows = failed_count
        job.import_completed_at = datetime.now(timezone.utc)

        # Build error summary
        if import_errors:
            job.error_summary = {
                "import_errors": import_errors,
                "failed_rows_count": failed_count,
                "total_rows": len(rows),
            }

        db.add(job)
        db.commit()

        verification = _start_verification(db, job, created_ids)

        logger.info(
            f"Bulk import job {job_id} completed: "
            f"created={created_count}, skipped={skipped_count}, "
            f"failed={failed_count}, status={job.status.value}"
        )

        # Emit event for subscribers
        webhook_payload = {
            "import_id": str(job.id),
            "filename": job.filename,
            "status": job.status.value,
            "created": created_count,
            "skipped": skipped_count,
            "failed": failed_count,
            "total": len(rows),
            "error_summary": job.error_summary,
            "verification": verification,
        }
        event_bus.emit(
            db,
            job.user_id,
            "bulk_import_completed",
            title="Bulk import completed",
            body=f"Bulk CSV import '{job.filename}' completed: {created_count} created, {skipped_count} skipped, {failed_count} failed",
            webhook_payload=webhook_payload,
            push=True,
            slack=True,
        )
        logger.info(f"Event emitted for bulk import job {job_id}")

        # Emit webhook event using simplified interface
        event_bus.emit_event(
            "bulk_import_completed",
            import_id=str(job.id),
            user_id=str(job.user_id),
            strategy_id=str(job.strategy_id) if job.strategy_id else None,
            created_leads=created_count,
            failed_rows=failed_count,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )

        return {
            "created": created_count,
            "skipped": skipped_count,
            "failed": failed_count,
            "total": len(rows),
            "status": job.status.value,
            "verification": verification,
        }

    except Exception as e:
        db.rollback()
        logger.exception(f"Critical error in bulk import job {job_id}: {str(e)}")
        return {"error": str(e)}
    finally:
        if should_close:
            db.close()
