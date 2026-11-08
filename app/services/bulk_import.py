"""Bulk import orchestration service."""

import io
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import (
    BulkImport,
    BulkImportRow,
    BulkImportStatus,
    BulkImportRowStatus,
)
from app.services.bulk_import_parser import (
    parse_csv_file,
    validate_all_rows,
    ParseError,
)


#: Preview rows kept per kind (valid / invalid). A 26,000-row file would
#: otherwise store and send every row twice.
PREVIEW_ROWS_PER_KIND = 50


class BulkImportService:
    """Service for bulk import operations."""

    def __init__(self, db: Session):
        self.db = db

    def create_import_job(
        self,
        user_id: uuid.UUID,
        filename: str,
        csv_content: bytes,
        strategy_id: uuid.UUID | None = None,
    ) -> BulkImport:
        """Create and validate a bulk import job.

        Returns BulkImport with status READY_FOR_PREVIEW if valid,
        FAILED with error_summary if parsing/validation fails.
        """
        # Create job record
        job = BulkImport(
            id=uuid.uuid4(),
            user_id=user_id,
            strategy_id=strategy_id,
            filename=filename,
            status=BulkImportStatus.VALIDATING,
            validation_started_at=datetime.now(timezone.utc),
        )

        try:
            # Parse CSV
            # utf-8-sig drops the byte-order mark Excel and LinkedIn add; a
            # file Excel saved as "CSV" (Windows-1252) is read as that.
            try:
                text = csv_content.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = csv_content.decode("cp1252", errors="replace")
            csv_file = io.StringIO(text, newline="")
            result = parse_csv_file(csv_file)
            headers, rows = result.headers, result.rows

            job.total_rows = len(rows)

            # Validate all rows
            valid_rows, errors_by_row = validate_all_rows(rows)
            job.valid_rows = len(valid_rows)
            job.failed_rows = len(errors_by_row)

            # validate_all_rows numbers data rows from 2 (the header is row
            # 1); rows[i - 1] here is data row i, so its errors are keyed i + 1.
            # Looked up in one dict -- the previous per-row scans were
            # quadratic and mis-aligned by one row, which marked the row
            # AFTER each invalid row as failed and let the invalid one through.
            errors_for = {number: messages for number, messages in errors_by_row}

            # Create BulkImportRow records
            preview_valid: list[dict] = []
            preview_invalid: list[dict] = []
            for i, row in enumerate(rows, start=1):
                errors = errors_for.get(i + 1)
                import_row = BulkImportRow(
                    id=uuid.uuid4(),
                    bulk_import_id=job.id,
                    row_number=i,
                    raw_data_json=row,
                    status=(BulkImportRowStatus.FAILED if errors
                            else BulkImportRowStatus.VALIDATED),
                )
                if errors:
                    import_row.error_message = "; ".join(errors)[:500]
                self.db.add(import_row)

                bucket = preview_invalid if errors else preview_valid
                if len(bucket) < PREVIEW_ROWS_PER_KIND:
                    bucket.append({
                        "row_number": i,
                        "email": row.get("email", ""),
                        "client_name": row.get("client_name", ""),
                        "company": row.get("company", ""),
                        "status": "error" if errors else "valid",
                        "error": "; ".join(errors or []),
                    })

            # Valid rows first, so the person sees what WILL be imported; the
            # counts on the job cover every row.
            preview = preview_valid + preview_invalid

            job.preview_json = preview
            job.status = BulkImportStatus.READY_FOR_PREVIEW
            job.validation_completed_at = datetime.now(timezone.utc)

            if job.failed_rows > 0:
                job.error_summary = {
                    "validation_errors": [e[1] for e in errors_by_row[:PREVIEW_ROWS_PER_KIND]],
                    "validation_error_count": len(errors_by_row),
                }

        except ParseError as e:
            job.status = BulkImportStatus.FAILED
            job.error_summary = {"parse_error": str(e)}
            job.validation_completed_at = datetime.now(timezone.utc)
        except Exception as e:
            job.status = BulkImportStatus.FAILED
            job.error_summary = {"error": str(e)}
            job.validation_completed_at = datetime.now(timezone.utc)

        self.db.add(job)
        self.db.commit()
        self.db.refresh(job)

        return job

    def get_preview(self, job_id: uuid.UUID, user_id: uuid.UUID) -> dict[str, Any]:
        """Get preview for a bulk import job."""
        job = self.db.query(BulkImport).filter(
            BulkImport.id == job_id,
            BulkImport.user_id == user_id,
        ).first()

        if not job:
            raise ValueError("Import job not found")

        return {
            "import_id": str(job.id),
            "filename": job.filename,
            "status": job.status.value,
            "total_count": job.total_rows,
            "valid_count": job.valid_rows,
            "error_count": job.failed_rows,
            "preview": job.preview_json or [],
        }

    def confirm_import(self, job_id: uuid.UUID, user_id: uuid.UUID) -> BulkImport:
        """Mark import job as confirmed and ready to process."""
        job = self.db.query(BulkImport).filter(
            BulkImport.id == job_id,
            BulkImport.user_id == user_id,
        ).first()

        if not job:
            raise ValueError("Import job not found")

        if job.status != BulkImportStatus.READY_FOR_PREVIEW:
            raise ValueError("Can only confirm jobs that are ready for preview")

        job.status = BulkImportStatus.IMPORTING
        job.import_started_at = datetime.now(timezone.utc)

        self.db.commit()
        self.db.refresh(job)

        return job
