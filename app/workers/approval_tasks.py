"""Celery tasks for monthly send-approval pre-authorization (Option C).

The beat task fires daily at 07:30 UTC, reads every active SendApprovalPreAuth
row, and calls daily_send_approval.approve() for each. Email only -- LinkedIn
is never pre-authorized. Every decision lands in compliance_audit_log via
approve(). The task is a no-op until the system setting
`send_approval_pre_auth_enabled` is True.
"""

from __future__ import annotations

from app.workers.celery_app import celery_app
from app.core.logging import get_logger

logger = get_logger("workers.approval_tasks")


@celery_app.task(
    name="app.workers.approval_tasks.run_pre_auth_approvals",
    bind=True,
    max_retries=2,
    default_retry_delay=60,
)
def run_pre_auth_approvals(self) -> dict:
    """Daily 07:30 UTC: auto-approve email sends for accounts with active pre-auth."""
    try:
        from app.db.base import SessionLocal  # noqa: PLC0415
        from app.services import send_approval_pre_auth as svc  # noqa: PLC0415

        with SessionLocal() as db:
            result = svc.run_scheduled_approvals(db)
        logger.info("pre_auth_approvals_complete",
                    approved=result["approved"],
                    skipped=result["skipped"],
                    # Accounts left alone because the owner declined since
                    # pre-authorizing (GAP-LV-09): the only signal an operator
                    # has that a pre-auth is dormant on purpose.
                    declined=result["declined"],
                    errors=len(result["errors"]))
        return result
    except Exception as exc:  # noqa: BLE001
        logger.error("pre_auth_approvals_failed", error=str(exc))
        raise self.retry(exc=exc)
