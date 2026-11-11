"""User-facing automation settings — GET/PATCH /settings/automation."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.base import get_db
from app.db.models import User
from app.services import system_settings

router = APIRouter(tags=["settings"])


class AutomationSettingsIn(BaseModel):
    monthly_send_approval_mode: bool | None = None
    phone_calling_enabled: bool | None = None


@router.get("/settings/automation")
def get_automation_settings(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),  # noqa: ARG001 — auth gate
) -> dict:
    return {
        "monthly_send_approval_mode": system_settings.get(db, "monthly_send_approval_mode"),
        "phone_calling_enabled": system_settings.get(db, "phone_calling_enabled"),
    }


@router.patch("/settings/automation")
def patch_automation_settings(
    body: AutomationSettingsIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    if body.monthly_send_approval_mode is not None:
        system_settings.set(db, "monthly_send_approval_mode",
                            body.monthly_send_approval_mode,
                            actor_user_id=current_user.id)
    if body.phone_calling_enabled is not None:
        system_settings.set(db, "phone_calling_enabled",
                            body.phone_calling_enabled,
                            actor_user_id=current_user.id)
    return {
        "monthly_send_approval_mode": system_settings.get(db, "monthly_send_approval_mode"),
        "phone_calling_enabled": system_settings.get(db, "phone_calling_enabled"),
    }
