"""Account settings endpoints (GET/PATCH /account/settings).

Timezone and postal address management for user accounts.
Migration 0121 adds timezone and address_* columns to the User model.

GET /account/settings — read current user's settings
PATCH /account/settings — update current user's settings

Both endpoints are user-scoped (R-C4): they read/write only the
authenticated user's data, never another user's.
"""

from __future__ import annotations

import logging
from zoneinfo import available_timezones

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.base import get_db
from app.db.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/account", tags=["account"])


class AccountSettingsOut(BaseModel):
    """Account settings response (read-only)."""

    model_config = ConfigDict(from_attributes=True)

    email: str
    full_name: str | None
    timezone: str | None
    address_line1: str | None
    address_line2: str | None
    address_city: str | None
    address_region: str | None
    address_postal_code: str | None
    address_country: str | None


class AccountSettingsIn(BaseModel):
    """Account settings update request (partial update)."""

    full_name: str | None = Field(None, max_length=120)
    timezone: str | None = Field(None, max_length=64)
    address_line1: str | None = Field(None, max_length=120)
    address_line2: str | None = Field(None, max_length=120)
    address_city: str | None = Field(None, max_length=80)
    address_region: str | None = Field(None, max_length=80)
    address_postal_code: str | None = Field(None, max_length=20)
    address_country: str | None = Field(None, max_length=2)

    @field_validator("timezone", mode="before")
    @classmethod
    def validate_timezone(cls, v: str | None) -> str | None:
        """Validate timezone is a valid IANA zone name.

        Empty strings are converted to None.
        Whitespace-only strings raise a validation error.
        Invalid IANA zone names raise a validation error.
        """
        if v is None:
            return None

        if isinstance(v, str):
            # Empty string -> None
            if v == "":
                return None

            # Whitespace-only -> error
            if not v.strip():
                raise ValueError("timezone cannot be whitespace-only")

            # Validate IANA zone name using zoneinfo
            if v not in available_timezones():
                raise ValueError(f"not a valid IANA timezone: {v}")

        return v


@router.get("/settings", response_model=AccountSettingsOut)
def get_account_settings(
    current_user: User = Depends(get_current_user),
) -> AccountSettingsOut:
    """Get current user's account settings.

    Returns timezone, postal address, and other account preferences.
    Only the authenticated user can read their own settings.
    """
    return AccountSettingsOut.model_validate(current_user)


@router.patch("/settings", response_model=AccountSettingsOut, status_code=200)
def patch_account_settings(
    body: AccountSettingsIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AccountSettingsOut:
    """Update current user's account settings.

    Partial update: only fields in the request body are changed.
    Pass null to clear a field.
    Pass an empty string to convert to null.

    Only the authenticated user can update their own settings.
    """
    # Get the fields that were explicitly set by the client
    updates = body.model_dump(exclude_unset=True)

    # Apply updates to the user object
    for key, value in updates.items():
        if hasattr(current_user, key):
            setattr(current_user, key, value)

    # Persist to database
    db.add(current_user)
    db.commit()
    db.refresh(current_user)

    return AccountSettingsOut.model_validate(current_user)
