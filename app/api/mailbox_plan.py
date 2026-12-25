"""The mailbox planner (docs/features/mailbox-planner.md).

GET /mailbox-plan        plan volume, connected mailboxes, options, saved plan
GET /mailbox-plan/quote  volume and price for a number of each kind
PUT /mailbox-plan        save; emails the owner and the administrators on change

Acts on the account's owner, like every settings route. An SDR or viewer cannot
save (app/services/rbac.py).
"""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core import mailbox_catalog as cat
from app.core.plans import PlanLimitExceeded, plan_limit_response
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import mailbox_plan as svc
from app.services.custom_smtp_service import MAX_ACCOUNTS

router = APIRouter(prefix="/mailbox-plan", tags=["mailbox-plan"])

_DOMAIN = r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
#: A type, not a shared default: FastAPI writes the parameter's name into a
#: shared Query object, so every count was read from the first one's name.
_Count = Annotated[int, Query(ge=0, le=MAX_ACCOUNTS)]


class MailboxIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["existing", "local", "fresh", "prewarmed_2_4", "prewarmed_4_8", "prewarmed_8"]
    email: EmailStr | None = None

    @field_validator("name")
    @classmethod
    def _plain_name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value or not value.isprintable() or any(c in value for c in "<>@/\\"):
            raise ValueError("Enter a plain name, for example Jane Smith.")
        return value

    @model_validator(mode="after")
    def _existing_has_an_address(self) -> "MailboxIn":
        if self.kind == cat.EXISTING and not self.email:
            raise ValueError("Enter the address of the mailbox you already have.")
        if self.kind != cat.EXISTING:
            self.email = None
        return self


class MailboxPlanIn(BaseModel):
    mailboxes: list[MailboxIn] = Field(max_length=MAX_ACCOUNTS)
    domain: str | None = Field(default=None, max_length=253, pattern=_DOMAIN)
    #: Every name is a real person who agreed, or the business itself. A made-up
    #: sender is a false "From" line under CAN-SPAM.
    names_confirmed: bool = False


@router.get("")
def get_mailbox_plan(db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)) -> dict:
    return svc.overview(db, user)


@router.get("/quote")
def quote_mailbox_plan(existing: _Count = 0, local: _Count = 0, fresh: _Count = 0,
                       prewarmed_2_4: _Count = 0,
                       prewarmed_4_8: _Count = 0, prewarmed_8: _Count = 0,
                       db: Session = Depends(get_db),
                       user: User = Depends(get_current_user)) -> dict:
    """`existing` counts only mailboxes that are not connected yet."""
    counts = {cat.EXISTING: existing, cat.LOCAL: local, cat.FRESH: fresh,
              cat.PREWARMED_2_4: prewarmed_2_4,
              cat.PREWARMED_4_8: prewarmed_4_8, cat.PREWARMED_8: prewarmed_8}
    return svc.quote(getattr(user.plan, "value", user.plan) or "free", counts,
                     svc.connected_mailboxes(db, user.id))


@router.put("")
def save_mailbox_plan(body: MailboxPlanIn, db: Session = Depends(get_db),
                      user: User = Depends(get_current_user)) -> dict:
    # Every change emails people, so it has the outbound-email sized limit.
    enforce_rate_limit(str(user.id), "mailbox_plan_save", "RATE_LIMIT_MAILBOX_PLAN")
    if body.mailboxes and not body.names_confirmed:
        raise HTTPException(status_code=422, detail={
            "error": "mailbox_names_not_confirmed",
            "message": "Confirm that every name is a real person who agreed, or your business."})
    try:
        row, changed = svc.save(db, user, [m.model_dump() for m in body.mailboxes], body.domain)
    except PlanLimitExceeded as exc:
        raise HTTPException(status_code=402, detail=plan_limit_response(exc)) from None
    except svc.MailboxPlanError as exc:
        raise HTTPException(status_code=422, detail={
            "error": "mailbox_plan_too_large", "message": str(exc)}) from None
    if changed:
        from app.workers import notification_tasks  # noqa: PLC0415

        notification_tasks.enqueue_mail(notification_tasks.mailbox_plan_mail, str(row.id))
    return {**svc.overview(db, user), "changed": changed}
