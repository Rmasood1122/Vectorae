"""Admin > Sales: Vectorae's own customers, churn, plans, and the sales team's
commission. Spec: docs/features/sales-ledger.md. Logic: app/services/sales_ledger.py.

ACCESS: growth-dashboard viewers only (deps.require_growth_viewer: an admin
AND on GROWTH_DASHBOARD_VIEWERS). Revenue and commission are founder data,
the same sensitivity as Admin > Growth. Writes are logged with who made them.
"""

# NOTE: deliberately NO `from __future__ import annotations` (FastAPI).

import uuid
from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import require_growth_viewer
from app.core.logging import get_logger
from app.db.base import get_db
from app.db.models import User
from app.services import sales_ledger as svc

router = APIRouter(prefix="/admin/sales", tags=["admin"])
logger = get_logger("api.admin_sales")


def _fail(exc: svc.SalesError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


class RepIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: Optional[str] = Field(default=None, max_length=320)
    phone: Optional[str] = Field(default=None, max_length=40)
    role: Optional[str] = Field(default=None, max_length=60)
    setter_rate_bp: int = Field(default=svc.DEFAULT_SETTER_BP, ge=0, le=svc.MAX_RATE_BP)
    closer_rate_bp: int = Field(default=svc.DEFAULT_CLOSER_BP, ge=0, le=svc.MAX_RATE_BP)
    payout_method: Optional[str] = Field(default=None, max_length=200)
    joined_on: Optional[date] = None
    notes: Optional[str] = Field(default=None, max_length=5000)


class RepPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    email: Optional[str] = Field(default=None, max_length=320)
    phone: Optional[str] = Field(default=None, max_length=40)
    role: Optional[str] = Field(default=None, max_length=60)
    setter_rate_bp: Optional[int] = Field(default=None, ge=0, le=svc.MAX_RATE_BP)
    closer_rate_bp: Optional[int] = Field(default=None, ge=0, le=svc.MAX_RATE_BP)
    payout_method: Optional[str] = Field(default=None, max_length=200)
    joined_on: Optional[date] = None
    notes: Optional[str] = Field(default=None, max_length=5000)
    active: Optional[bool] = None


class SalePatch(BaseModel):
    setter_rep_id: Optional[uuid.UUID] = None
    closer_rep_id: Optional[uuid.UUID] = None
    setter_rate_bp: Optional[int] = Field(default=None, ge=0, le=svc.MAX_RATE_BP)
    closer_rate_bp: Optional[int] = Field(default=None, ge=0, le=svc.MAX_RATE_BP)
    notes: Optional[str] = Field(default=None, max_length=5000)


class PaymentIn(BaseModel):
    amount_cents: int = Field(gt=0)
    paid_on: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=300)


class PayoutIn(BaseModel):
    role: Literal["setter", "closer"]
    amount_cents: Optional[int] = Field(default=None, gt=0)
    paid_on: Optional[date] = None
    method: Optional[str] = Field(default=None, max_length=200)
    reference: Optional[str] = Field(default=None, max_length=100)


class SettingsIn(BaseModel):
    sales_account_email: str = Field(min_length=3, max_length=320)


@router.get("/overview")
def overview(days: int = Query(30, ge=1, le=365), db: Session = Depends(get_db),
             viewer: User = Depends(require_growth_viewer)) -> dict:
    logger.info("admin.sales_read", by=str(viewer.id), view="overview")
    return svc.overview(db, days=days)


@router.get("/customers")
def customers(db: Session = Depends(get_db),
              viewer: User = Depends(require_growth_viewer)) -> dict:
    logger.info("admin.sales_read", by=str(viewer.id), view="customers")
    return {"items": svc.customer_list(db), "reasons": svc.REASONS}


@router.get("/customers/{customer_id}")
def customer(customer_id: uuid.UUID, db: Session = Depends(get_db),
             viewer: User = Depends(require_growth_viewer)) -> dict:
    logger.info("admin.sales_read", by=str(viewer.id), view="customer", customer=str(customer_id))
    try:
        return svc.customer_profile(db, customer_id)
    except svc.SalesError as exc:
        raise _fail(exc) from exc


@router.patch("/customers/{customer_id}")
def update_customer(customer_id: uuid.UUID, body: SalePatch, db: Session = Depends(get_db),
                    viewer: User = Depends(require_growth_viewer)) -> dict:
    try:
        svc.update_sale(db, customer_id, body.model_dump(exclude_unset=True))
    except svc.SalesError as exc:
        raise _fail(exc) from exc
    logger.info("admin.sales_write", by=str(viewer.id), action="update_sale",
                customer=str(customer_id))
    return svc.customer_profile(db, customer_id)


@router.post("/customers/{customer_id}/payments", status_code=201)
def add_payment(customer_id: uuid.UUID, body: PaymentIn, db: Session = Depends(get_db),
                viewer: User = Depends(require_growth_viewer)) -> dict:
    try:
        svc.add_manual_payment(db, customer_id, amount_cents=body.amount_cents,
                               paid_on=body.paid_on or date.today(), note=body.note,
                               recorded_by=viewer)
    except svc.SalesError as exc:
        raise _fail(exc) from exc
    logger.info("admin.sales_write", by=str(viewer.id), action="manual_payment",
                customer=str(customer_id), amount_cents=body.amount_cents)
    return svc.customer_profile(db, customer_id)


@router.delete("/customers/{customer_id}/payments/{payment_id}", status_code=204)
def remove_payment(customer_id: uuid.UUID, payment_id: uuid.UUID,
                   db: Session = Depends(get_db),
                   viewer: User = Depends(require_growth_viewer)) -> Response:
    try:
        svc.delete_manual_payment(db, customer_id, payment_id)
    except svc.SalesError as exc:
        raise _fail(exc) from exc
    logger.info("admin.sales_write", by=str(viewer.id), action="remove_payment",
                customer=str(customer_id))
    return Response(status_code=204)


@router.post("/customers/{customer_id}/payouts", status_code=201)
def add_payout(customer_id: uuid.UUID, body: PayoutIn, db: Session = Depends(get_db),
               viewer: User = Depends(require_growth_viewer)) -> dict:
    try:
        svc.record_payout(db, customer_id, role=body.role, amount_cents=body.amount_cents,
                          paid_on=body.paid_on or date.today(), method=body.method,
                          reference=body.reference, recorded_by=viewer)
    except svc.SalesError as exc:
        raise _fail(exc) from exc
    logger.info("admin.sales_write", by=str(viewer.id), action="payout",
                customer=str(customer_id), role=body.role)
    return svc.customer_profile(db, customer_id)


@router.delete("/customers/{customer_id}/payouts/{payout_id}", status_code=204)
def remove_payout(customer_id: uuid.UUID, payout_id: uuid.UUID, db: Session = Depends(get_db),
                  viewer: User = Depends(require_growth_viewer)) -> Response:
    try:
        svc.delete_payout(db, customer_id, payout_id)
    except svc.SalesError as exc:
        raise _fail(exc) from exc
    logger.info("admin.sales_write", by=str(viewer.id), action="remove_payout",
                customer=str(customer_id))
    return Response(status_code=204)


@router.get("/reps")
def reps(db: Session = Depends(get_db), viewer: User = Depends(require_growth_viewer)) -> dict:
    logger.info("admin.sales_read", by=str(viewer.id), view="reps")
    return {"items": svc.team(db)}


@router.post("/reps", status_code=201)
def add_rep(body: RepIn, db: Session = Depends(get_db),
            viewer: User = Depends(require_growth_viewer)) -> dict:
    try:
        rep = svc.add_rep(db, body.model_dump())
    except svc.SalesError as exc:
        raise _fail(exc) from exc
    logger.info("admin.sales_write", by=str(viewer.id), action="add_rep", rep=str(rep.id))
    return {"id": str(rep.id), "name": rep.name}


@router.get("/reps/{rep_id}")
def rep(rep_id: uuid.UUID, db: Session = Depends(get_db),
        viewer: User = Depends(require_growth_viewer)) -> dict:
    logger.info("admin.sales_read", by=str(viewer.id), view="rep", rep=str(rep_id))
    try:
        return svc.rep_profile(db, rep_id)
    except svc.SalesError as exc:
        raise _fail(exc) from exc


@router.patch("/reps/{rep_id}")
def update_rep(rep_id: uuid.UUID, body: RepPatch, db: Session = Depends(get_db),
               viewer: User = Depends(require_growth_viewer)) -> dict:
    try:
        svc.update_rep(db, rep_id, body.model_dump(exclude_unset=True))
    except svc.SalesError as exc:
        raise _fail(exc) from exc
    logger.info("admin.sales_write", by=str(viewer.id), action="update_rep", rep=str(rep_id))
    return svc.rep_profile(db, rep_id)


@router.get("/settings")
def get_settings(db: Session = Depends(get_db),
                 _viewer: User = Depends(require_growth_viewer)) -> dict:
    owner = svc.sales_owner(db)
    from app.services import system_settings  # noqa: PLC0415
    return {"sales_account_email": system_settings.get(db, "sales_account_email") or None,
            "found": owner is not None}


@router.put("/settings")
def put_settings(body: SettingsIn, db: Session = Depends(get_db),
                 viewer: User = Depends(require_growth_viewer)) -> dict:
    from sqlalchemy import func, select  # noqa: PLC0415

    from app.services import system_settings  # noqa: PLC0415

    email = body.sales_account_email.strip().lower()
    if db.execute(select(User.id).where(func.lower(User.email) == email)).first() is None:
        raise HTTPException(status_code=422,
                            detail="No Vectorae account uses that email. Sign it up first.")
    system_settings.set(db, "sales_account_email", email, actor_user_id=viewer.id)
    db.commit()
    logger.info("admin.sales_write", by=str(viewer.id), action="set_sales_account")
    svc.sync(db)
    return {"sales_account_email": email, "found": True}
