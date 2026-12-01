"""The Doctor (app/services/doctor.py): what is stopping this account, in
plain words with the fix, and the safe repairs it made on its own.

  GET  /doctor                     the account's findings + recent repairs
  POST /doctor/fix                 run the safe repairs now (the 30-minute
                                    sweep runs the same function); manager
                                    or owner, since a restart can spend the
                                    account's AI budget
  POST /doctor/fix/{finding_code}  preview or apply the fix for ONE
                                    pipeline-health finding
                                    (app/services/doctor_fixes.py, PR2/PR2b)
  GET  /admin/doctor                deployment-wide health (admins)

Every read is scoped to the caller's own account (doctor.examine_account
filters on Product.user_id); the admin view returns counts only.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.core.redis_client import get_redis
from app.db.base import get_db
from app.db.models import User
from app.services import doctor, doctor_fixes, health_checks, rbac

router = APIRouter(tags=["doctor"])

MANAGER_REQUIRED = "Running the Doctor's repairs needs a manager in this workspace."


def _role(request: Request) -> str:
    return getattr(request.state, "workspace_role", None) or "owner"


@router.get("/doctor")
def get_doctor(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    report = doctor.examine_account(db, current_user.id)
    report["can_fix"] = rbac.at_least(_role(request), "manager")
    return report


@router.post("/doctor/fix")
def run_doctor_fixes(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    if not rbac.at_least(_role(request), "manager"):
        raise HTTPException(status_code=403, detail=MANAGER_REQUIRED)
    if not doctor.autofix_enabled(db):
        raise HTTPException(status_code=409,
                            detail="The Doctor's repairs are switched off on this deployment.")
    applied = doctor.apply_safe_fixes(db, current_user.id)
    report = doctor.examine_account(db, current_user.id)
    report["applied"] = applied
    report["can_fix"] = True
    return report


class DoctorFixRequest(BaseModel):
    """Body of POST /doctor/fix/{finding_code}; `strategy_id` is required
    for a strategy-scoped finding (doctor_fixes.NEEDS_STRATEGY)."""

    strategy_id: uuid.UUID | None = None
    dry_run: bool = True
    limit: int = Field(default=1000, ge=1, le=5000)


@router.post("/doctor/fix/{finding_code}")
def run_doctor_fix(
    finding_code: str,
    body: DoctorFixRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Preview (dry_run=true, default) or apply (dry_run=false) the fix for
    ONE pipeline-health finding (app/services/doctor_fixes.py, PR2/PR2b).
    Report-only findings: 422 `finding_has_no_fix`. Not a finding code: 404
    `unknown_finding_code`. Another account's `strategy_id`: 404 regardless
    of `finding_code` (R-C4). `smtp_pool_exhausted` always returns a
    report-only pointer; `dry_run` makes no difference to it."""
    if not rbac.at_least(_role(request), "manager"):
        raise HTTPException(status_code=403, detail=MANAGER_REQUIRED)
    try:
        return doctor_fixes.apply_fix(db, current_user, finding_code,
                                      strategy_id=body.strategy_id,
                                      dry_run=body.dry_run, limit=body.limit)
    except doctor_fixes.NoFixForFinding:
        raise HTTPException(status_code=422, detail={
            "error": "finding_has_no_fix",
            "message": f"'{finding_code}' is report-only by product decision; no safe "
                       "automatic fix exists for it."}) from None
    except doctor_fixes.UnknownFindingCode:
        raise HTTPException(status_code=404, detail={
            "error": "unknown_finding_code",
            "message": f"'{finding_code}' is not a Doctor finding code."}) from None
    except doctor_fixes.StrategyRequired as exc:
        raise HTTPException(status_code=422, detail={
            "error": "strategy_id_required", "message": str(exc)}) from None


@router.get("/admin/doctor")
async def get_admin_doctor(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    redis=Depends(get_redis),
) -> dict:
    celery = await health_checks.check_celery_heartbeat(redis)
    return doctor.examine_system(db, celery=celery)
