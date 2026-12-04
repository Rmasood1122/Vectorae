"""Admin > Clients: booked meetings and payment status per client workspace.

  GET  /admin/clients                                       every client: counts + payment status
  GET  /admin/clients/{client_id}?status=                   one client's dashboard
  POST /admin/clients/{client_id}/invoices                  record an invoice as issued
  POST /admin/clients/{client_id}/invoices/{id}/paid        record that it was paid
  POST /admin/clients/{client_id}/invoices/{id}/void        void an unpaid invoice

Admins only (deps.require_admin: no API keys, no suspended admins). /admin/clients
is a new prefix: app/api/admin.py and admin_integrations.py declare nothing under it.
Logic and the meeting-source rules: app/services/admin_clients.py.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.database import get_db
from app.core.logging import get_logger
from app.db.models import User
from app.services import admin_clients as svc

logger = get_logger("api.admin_clients")
router = APIRouter(prefix="/admin/clients", tags=["admin"])


class InvoiceIn(BaseModel):
    period: str = Field(min_length=7, max_length=10, description="Billing month, e.g. 2026-03")
    amount_cents: int = Field(gt=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    meetings_count: int | None = Field(default=None, ge=0)
    reference: str | None = Field(default=None, max_length=100)
    issued_at: datetime | None = None
    due_at: datetime | None = None
    note: str | None = Field(default=None, max_length=2000)


class PaidIn(BaseModel):
    paid_at: datetime | None = None
    note: str | None = Field(default=None, max_length=500)


class VoidIn(BaseModel):
    note: str = Field(min_length=1, max_length=500)


def _client_or_404(db: Session, client_id: uuid.UUID):
    client = svc.get_client(db, client_id)
    if client is None:
        raise HTTPException(status_code=404, detail="client not found")
    return client


def _invoice_or_404(db: Session, client, invoice_id: uuid.UUID):
    invoice = svc.owned_invoice(db, client, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="invoice not found")
    return invoice


@router.get("")
def list_clients(include_archived: bool = Query(default=False),
                 db: Session = Depends(get_db),
                 _admin: User = Depends(require_admin)) -> list[dict]:
    """Every client workspace with its meeting counts and payment status."""
    return svc.overview(db, include_archived=include_archived)


@router.get("/{client_id}")
def client_dashboard(client_id: uuid.UUID,
                     status: str | None = Query(
                         default=None, pattern="^(booked|completed|cancelled|no_show)$"),
                     db: Session = Depends(get_db),
                     _admin: User = Depends(require_admin)) -> dict:
    """One client: totals, payment status, every booked meeting, every invoice."""
    return svc.detail(db, _client_or_404(db, client_id), status=status)


@router.post("/{client_id}/invoices", status_code=201)
def issue_invoice(client_id: uuid.UUID, body: InvoiceIn,
                  db: Session = Depends(get_db),
                  admin: User = Depends(require_admin)) -> dict:
    client = _client_or_404(db, client_id)
    try:
        invoice = svc.issue_invoice(db, client, admin, **body.model_dump())
    except svc.AdminClientError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    logger.info("admin.client_invoice_issued", client_id=str(client.id),
                invoice_id=str(invoice.id), period=body.period,
                amount_cents=invoice.amount_cents, by=str(admin.id))
    return svc.invoice_out(invoice)


@router.post("/{client_id}/invoices/{invoice_id}/paid")
def mark_invoice_paid(client_id: uuid.UUID, invoice_id: uuid.UUID, body: PaidIn,
                      db: Session = Depends(get_db),
                      admin: User = Depends(require_admin)) -> dict:
    invoice = _invoice_or_404(db, _client_or_404(db, client_id), invoice_id)
    try:
        svc.mark_paid(db, invoice, admin, paid_at=body.paid_at, note=body.note)
    except svc.AdminClientError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    logger.info("admin.client_invoice_paid", invoice_id=str(invoice.id), by=str(admin.id))
    return svc.invoice_out(invoice)


@router.post("/{client_id}/invoices/{invoice_id}/void")
def void_invoice(client_id: uuid.UUID, invoice_id: uuid.UUID, body: VoidIn,
                 db: Session = Depends(get_db),
                 admin: User = Depends(require_admin)) -> dict:
    invoice = _invoice_or_404(db, _client_or_404(db, client_id), invoice_id)
    try:
        svc.void_invoice(db, invoice, admin, note=body.note)
    except svc.AdminClientError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    logger.info("admin.client_invoice_voided", invoice_id=str(invoice.id), by=str(admin.id))
    return svc.invoice_out(invoice)
