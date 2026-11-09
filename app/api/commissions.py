"""Commissions — who sourced and closed each won deal, what the client paid by
bank transfer, and what commission was sent to each employee.

Spec: docs/features/commissions.md. Logic: app/services/commissions.py.

WHO SEES WHAT. Inside a workspace `current_user` is the OWNER (whose data
this is) and `request.state.actor` is the person signed in. Owners and
managers see and change everything. SDRs and viewers see only the deals they
are the setter or closer on, only their own commission, and change nothing:
money is a manager's decision.

Money crosses the API as integer cents, rates as basis points (1000 = 10%).
"""

# NOTE: deliberately NO `from __future__ import annotations` (FastAPI).

import uuid
from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import commissions as svc
from app.services import rbac

router = APIRouter(prefix="/commissions", tags=["commissions"])

_WRITE_LIMIT = "RATE_LIMIT_CRM_WRITE"


def _role(request: Request) -> str:
    return getattr(request.state, "workspace_role", None) or "owner"


def _actor(request: Request, current_user: User) -> User:
    return getattr(request.state, "actor", None) or current_user


def _require_manager(request: Request, current_user: User) -> None:
    if not rbac.at_least(_role(request), "manager"):
        raise HTTPException(status_code=403,
                            detail="Only an owner or manager can change commissions.")
    enforce_rate_limit(str(current_user.id), "crm_write", _WRITE_LIMIT)


def _scope(request: Request, db: Session, current_user: User) -> Optional[uuid.UUID]:
    """None = sees everything; otherwise the one employee this person is."""
    if rbac.at_least(_role(request), "manager"):
        return None
    svc.sync_members(db, current_user)
    db.commit()
    me = svc.member_for_actor(db, current_user, _actor(request, current_user))
    # Not on the commission team: sees nothing (a random uuid matches no row).
    return me.id if me is not None else uuid.uuid4()


def _fail(exc: svc.CommissionError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


class MemberIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: Optional[str] = Field(default=None, max_length=320)
    setter_rate_bp: int = Field(default=svc.DEFAULT_SETTER_BP, ge=0, le=svc.MAX_RATE_BP)
    closer_rate_bp: int = Field(default=svc.DEFAULT_CLOSER_BP, ge=0, le=svc.MAX_RATE_BP)
    payout_method: Optional[str] = Field(default=None, max_length=200)


class MemberPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    email: Optional[str] = Field(default=None, max_length=320)
    setter_rate_bp: Optional[int] = Field(default=None, ge=0, le=svc.MAX_RATE_BP)
    closer_rate_bp: Optional[int] = Field(default=None, ge=0, le=svc.MAX_RATE_BP)
    payout_method: Optional[str] = Field(default=None, max_length=200)
    active: Optional[bool] = None


class RecordPatch(BaseModel):
    setter_member_id: Optional[uuid.UUID] = None
    closer_member_id: Optional[uuid.UUID] = None
    setter_rate_bp: Optional[int] = Field(default=None, ge=0, le=svc.MAX_RATE_BP)
    closer_rate_bp: Optional[int] = Field(default=None, ge=0, le=svc.MAX_RATE_BP)
    invoice_ref: Optional[str] = Field(default=None, max_length=100)
    due_date: Optional[date] = None
    notes: Optional[str] = Field(default=None, max_length=5000)


class PaymentIn(BaseModel):
    amount_cents: int = Field(gt=0)
    received_on: Optional[date] = None
    reference: Optional[str] = Field(default=None, max_length=100)


class PayoutIn(BaseModel):
    role: Literal["setter", "closer"]
    # Omitted = everything owed for this role right now.
    amount_cents: Optional[int] = Field(default=None, gt=0)
    paid_on: Optional[date] = None
    method: Optional[str] = Field(default=None, max_length=200)
    reference: Optional[str] = Field(default=None, max_length=100)


@router.get("/ledger")
def get_ledger(request: Request, db: Session = Depends(get_db),
               current_user: User = Depends(get_current_user)) -> dict:
    only = _scope(request, db, current_user)
    data = svc.ledger(db, current_user, only_member_id=only)
    data["can_manage"] = only is None
    return data


@router.get("/team")
def get_team(request: Request, db: Session = Depends(get_db),
             current_user: User = Depends(get_current_user)) -> dict:
    only = _scope(request, db, current_user)
    return {"items": svc.team(db, current_user, only_member_id=only),
            "can_manage": only is None}


@router.post("/members", status_code=201)
def add_member(body: MemberIn, request: Request, db: Session = Depends(get_db),
               current_user: User = Depends(get_current_user)) -> dict:
    _require_manager(request, current_user)
    try:
        row = svc.add_member(db, current_user, **body.model_dump())
    except svc.CommissionError as exc:
        raise _fail(exc) from exc
    return {"id": str(row.id), "name": row.name}


@router.patch("/members/{member_id}")
def update_member(member_id: uuid.UUID, body: MemberPatch, request: Request,
                  db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    _require_manager(request, current_user)
    try:
        row = svc.update_member(db, current_user, member_id,
                                body.model_dump(exclude_unset=True))
    except svc.CommissionError as exc:
        raise _fail(exc) from exc
    return {"id": str(row.id), "name": row.name, "active": row.active}


@router.patch("/records/{record_id}")
def update_record(record_id: uuid.UUID, body: RecordPatch, request: Request,
                  db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    _require_manager(request, current_user)
    try:
        record = svc.update_record(db, current_user, record_id,
                                   body.model_dump(exclude_unset=True))
    except svc.CommissionError as exc:
        raise _fail(exc) from exc
    return svc.record_out(db, record)


@router.post("/records/{record_id}/payments", status_code=201)
def add_payment(record_id: uuid.UUID, body: PaymentIn, request: Request,
                db: Session = Depends(get_db),
                current_user: User = Depends(get_current_user)) -> dict:
    _require_manager(request, current_user)
    try:
        svc.record_payment(db, current_user, record_id, amount_cents=body.amount_cents,
                           received_on=body.received_on or date.today(),
                           reference=body.reference,
                           recorded_by=_actor(request, current_user))
    except svc.CommissionError as exc:
        raise _fail(exc) from exc
    return svc.record_out(db, svc.owned_record(db, current_user, record_id))


@router.delete("/records/{record_id}/payments/{payment_id}", status_code=204)
def remove_payment(record_id: uuid.UUID, payment_id: uuid.UUID, request: Request,
                   db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)) -> Response:
    _require_manager(request, current_user)
    try:
        svc.delete_payment(db, current_user, record_id, payment_id)
    except svc.CommissionError as exc:
        raise _fail(exc) from exc
    return Response(status_code=204)


@router.post("/records/{record_id}/payouts", status_code=201)
def add_payout(record_id: uuid.UUID, body: PayoutIn, request: Request,
               db: Session = Depends(get_db),
               current_user: User = Depends(get_current_user)) -> dict:
    _require_manager(request, current_user)
    try:
        svc.record_payout(db, current_user, record_id, role=body.role,
                          amount_cents=body.amount_cents,
                          paid_on=body.paid_on or date.today(), method=body.method,
                          reference=body.reference,
                          recorded_by=_actor(request, current_user))
    except svc.CommissionError as exc:
        raise _fail(exc) from exc
    return svc.record_out(db, svc.owned_record(db, current_user, record_id))


@router.delete("/records/{record_id}/payouts/{payout_id}", status_code=204)
def remove_payout(record_id: uuid.UUID, payout_id: uuid.UUID, request: Request,
                  db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> Response:
    _require_manager(request, current_user)
    try:
        svc.delete_payout(db, current_user, record_id, payout_id)
    except svc.CommissionError as exc:
        raise _fail(exc) from exc
    return Response(status_code=204)
