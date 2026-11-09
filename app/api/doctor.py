"""The Doctor (app/services/doctor.py): what is stopping this account, in
plain words with the fix, and the safe repairs it made on its own.

  GET  /doctor          the account's findings + recent automatic repairs
  POST /doctor/fix      run the safe repairs now (the 30-minute sweep runs the
                        same function); manager or owner, since a restart can
                        spend the account's AI budget
  GET  /admin/doctor    deployment-wide health (admins)

Every read is scoped to the caller's own account (doctor.examine_account
filters on Product.user_id); the admin view returns counts only.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.core.redis_client import get_redis
from app.db.base import get_db
from app.db.models import User
from app.services import doctor, health_checks, rbac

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


@router.get("/admin/doctor")
async def get_admin_doctor(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
    redis=Depends(get_redis),
) -> dict:
    celery = await health_checks.check_celery_heartbeat(redis)
    return doctor.examine_system(db, celery=celery)
