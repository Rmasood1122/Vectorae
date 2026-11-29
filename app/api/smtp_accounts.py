"""Custom SMTP accounts API — connect up to 12 email accounts per user.

POST   /smtp-accounts           add an account (encrypts password at rest)
GET    /smtp-accounts           list accounts (no passwords returned)
DELETE /smtp-accounts/{id}      soft-delete (deactivate) an account
PATCH  /smtp-accounts/{id}      update display_name, daily_limit, is_active
POST   /smtp-accounts/{id}/test verify SMTP credentials by opening a connection
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.base import get_db
from app.db.models import CustomSmtpAccount, User
from app.services.smtp_channel import SmtpChannel
from app.services import custom_smtp_service as svc
from app.services import smtp_diagnostics
from app.services.custom_smtp_service import SmtpServiceError

router = APIRouter(tags=["smtp-accounts"])


class SmtpAccountIn(BaseModel):
    email_address: EmailStr
    display_name: str | None = Field(default=None, max_length=200)
    smtp_host: str = Field(max_length=255)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = Field(max_length=320)
    smtp_password: str = Field(min_length=1)
    use_tls: bool = True
    daily_limit: int = Field(default=25, ge=1, le=500)


class SmtpAccountPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=200)
    daily_limit: int | None = Field(default=None, ge=1, le=500)
    is_active: bool | None = None


class SmtpAccountOut(BaseModel):
    id: uuid.UUID
    email_address: str
    display_name: str | None
    smtp_host: str
    smtp_port: int
    smtp_username: str
    use_tls: bool
    daily_limit: int
    is_active: bool

    model_config = {"from_attributes": True}


def _get_account_or_404(
    account_id: uuid.UUID, user_id: uuid.UUID, db: Session
) -> CustomSmtpAccount:
    from sqlalchemy import select

    account = db.execute(
        select(CustomSmtpAccount).where(
            CustomSmtpAccount.id == account_id,
            CustomSmtpAccount.user_id == user_id,
        )
    ).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SMTP account not found")
    return account


@router.post("/smtp-accounts", response_model=SmtpAccountOut, status_code=status.HTTP_201_CREATED)
def create_smtp_account(
    body: SmtpAccountIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SmtpAccountOut:
    try:
        account = svc.add_account(
            session=db,
            user_id=current_user.id,
            email_address=body.email_address,
            smtp_host=body.smtp_host,
            smtp_port=body.smtp_port,
            smtp_username=body.smtp_username,
            smtp_password=body.smtp_password,
            display_name=body.display_name,
            use_tls=body.use_tls,
            daily_limit=body.daily_limit,
        )
        db.commit()
        db.refresh(account)
        return SmtpAccountOut.model_validate(account)
    except SmtpServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/smtp-accounts", response_model=list[SmtpAccountOut])
def list_smtp_accounts(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[SmtpAccountOut]:
    accounts = svc.list_accounts(db, current_user.id)
    return [SmtpAccountOut.model_validate(a) for a in accounts]


@router.delete("/smtp-accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT,
               response_model=None)
def delete_smtp_account(
    account_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    try:
        svc.remove_account(db, account_id, current_user.id)
        db.commit()
    except SmtpServiceError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.patch("/smtp-accounts/{account_id}", response_model=SmtpAccountOut)
def update_smtp_account(
    account_id: uuid.UUID,
    body: SmtpAccountPatch,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SmtpAccountOut:
    account = _get_account_or_404(account_id, current_user.id, db)
    if body.display_name is not None:
        account.display_name = body.display_name
    if body.daily_limit is not None:
        account.daily_limit = body.daily_limit
    if body.is_active is not None:
        account.is_active = body.is_active
    db.commit()
    db.refresh(account)
    return SmtpAccountOut.model_validate(account)


@router.post("/smtp-accounts/{account_id}/test")
def test_smtp_account(
    account_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    account = _get_account_or_404(account_id, current_user.id, db)
    check = smtp_diagnostics.run(SmtpChannel(account))
    if not check.ok:
        # `reason` is the closed vocabulary in smtp_diagnostics.MESSAGES; no
        # server text, username or password is in it (ERRORS.md section 5).
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "smtp_test_failed", **check.as_dict()},
        )
    return {"ok": True}
