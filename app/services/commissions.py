"""Commissions: who earned what on each won deal, and what has been sent.

Spec: docs/features/commissions.md.

THE FLOW. A deal is marked won (app/api/deals.py, a meeting outcome, or a
HubSpot/Salesforce sync). The next time the ledger is read, `sync` gives it a
CommissionDeal with:

  setter  the employee who chatted with the client. The EARLIEST of:
            - a Reply Copilot answer they approved or copied for the lead
              (ReplyDraft.decided_by_user_id)        -> source "reply_sent"
            - a reply from the lead they handled in the Inbox
              (InboundReply.handled_by_user_id)      -> source "reply_handled"
          and, when neither exists, the lead's CRM owner
              (CrmLeadMeta.owner_user_id)            -> source "lead_owner"
  closer  the host of the lead's last meeting on or before the close date
          (Meeting.host_user_id; any meeting when none is that early)
                                                     -> source "meeting_host"

Either can be empty ("needs assignment") and a manager can override either
(source "manual"). The rates are copied from the employee onto the record.

MONEY. Commission is earned only on money the client has actually paid:
earned = received x rate. A client who has paid half has unlocked half of
each person's commission. Payouts can never exceed what is earned.

OWNERSHIP. Everything is scoped by the workspace OWNER's user id -- the
principal get_current_user returns -- and every lookup by id filters on it
(CLAUDE.md: never query tenant-owned rows without an ownership filter).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    CommissionClientPayment, CommissionDeal, CommissionMember, CommissionPayout,
    CrmLeadMeta, Deal, DealStage, InboundReply, Lead, Meeting, ReplyDraft, User,
    Workspace, WorkspaceMember,
)

ROLES = ("setter", "closer")
DEFAULT_SETTER_BP = 1000   # 10%
DEFAULT_CLOSER_BP = 1500   # 15%
MAX_RATE_BP = 10000        # 100%
SENT_DRAFT_STATUSES = ("approved", "copied")

PAID, PARTIAL, UNPAID, OVERDUE = "paid", "partially_paid", "unpaid", "overdue"
DISTRIBUTED, PENDING, AWAITING = "distributed", "pending_payout", "awaiting_client_payment"


class CommissionError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _display_name(user: User) -> str:
    return (user.full_name or "").strip() or user.email.split("@", 1)[0]


# --------------------------------------------------------------------------
# Employees
# --------------------------------------------------------------------------


def _member_for_login(db: Session, owner_id: uuid.UUID,
                      login_id: uuid.UUID | None) -> CommissionMember | None:
    if login_id is None:
        return None
    return db.execute(select(CommissionMember).where(
        CommissionMember.user_id == owner_id,
        CommissionMember.member_user_id == login_id)).scalar_one_or_none()


def _ensure_login_member(db: Session, owner_id: uuid.UUID,
                         login: User) -> CommissionMember:
    row = _member_for_login(db, owner_id, login.id)
    if row is None:
        row = CommissionMember(user_id=owner_id, member_user_id=login.id,
                               name=_display_name(login), email=login.email,
                               setter_rate_bp=DEFAULT_SETTER_BP,
                               closer_rate_bp=DEFAULT_CLOSER_BP)
        db.add(row)
        db.flush()
    return row


def sync_members(db: Session, owner: User) -> None:
    """Every workspace member (and the owner) is an employee automatically.
    Existing rows are never changed here: a renamed or deactivated employee
    stays the way a manager left them."""
    _ensure_login_member(db, owner.id, owner)
    ws = db.execute(select(Workspace).where(Workspace.owner_user_id == owner.id)
                    ).scalar_one_or_none()
    if ws is None:
        return
    logins = db.execute(
        select(User).join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .where(WorkspaceMember.workspace_id == ws.id)).scalars().all()
    for login in logins:
        _ensure_login_member(db, owner.id, login)


def members(db: Session, owner: User) -> list[CommissionMember]:
    return list(db.execute(select(CommissionMember).where(
        CommissionMember.user_id == owner.id).order_by(CommissionMember.created_at,
                                                        CommissionMember.name)).scalars())


def owned_member(db: Session, owner: User, member_id: uuid.UUID) -> CommissionMember:
    row = db.execute(select(CommissionMember).where(
        CommissionMember.id == member_id,
        CommissionMember.user_id == owner.id)).scalar_one_or_none()
    if row is None:
        raise CommissionError("employee not found", 404)
    return row


def _check_rate(bp: int | None) -> None:
    if bp is not None and not 0 <= bp <= MAX_RATE_BP:
        raise CommissionError("a commission rate must be between 0% and 100%")


def add_member(db: Session, owner: User, *, name: str, email: str | None = None,
               setter_rate_bp: int = DEFAULT_SETTER_BP,
               closer_rate_bp: int = DEFAULT_CLOSER_BP,
               payout_method: str | None = None) -> CommissionMember:
    name = (name or "").strip()
    if not name:
        raise CommissionError("enter the employee's name")
    _check_rate(setter_rate_bp)
    _check_rate(closer_rate_bp)
    row = CommissionMember(user_id=owner.id, name=name[:120],
                           email=(email or "").strip() or None,
                           setter_rate_bp=setter_rate_bp, closer_rate_bp=closer_rate_bp,
                           payout_method=(payout_method or "").strip() or None)
    db.add(row)
    db.commit()
    return row


def update_member(db: Session, owner: User, member_id: uuid.UUID,
                  changes: dict) -> CommissionMember:
    row = owned_member(db, owner, member_id)
    if "name" in changes:
        name = (changes["name"] or "").strip()
        if not name:
            raise CommissionError("enter the employee's name")
        row.name = name[:120]
    for key in ("setter_rate_bp", "closer_rate_bp"):
        if key in changes and changes[key] is not None:
            _check_rate(changes[key])
            setattr(row, key, changes[key])
    for key in ("email", "payout_method"):
        if key in changes:
            setattr(row, key, (changes[key] or "").strip() or None)
    if "active" in changes and changes["active"] is not None:
        row.active = bool(changes["active"])
    db.commit()
    return row


# --------------------------------------------------------------------------
# Attribution: who chatted, who closed
# --------------------------------------------------------------------------


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def find_setter(db: Session, lead_id: uuid.UUID | None) -> tuple[uuid.UUID | None, str | None]:
    """(login user id, source) of the employee who chatted with the lead."""
    if lead_id is None:
        return None, None
    touches: list[tuple[datetime, uuid.UUID, str]] = []
    for who, when in db.execute(select(ReplyDraft.decided_by_user_id, ReplyDraft.decided_at)
                                .where(ReplyDraft.lead_id == lead_id,
                                       ReplyDraft.status.in_(SENT_DRAFT_STATUSES),
                                       ReplyDraft.decided_by_user_id.is_not(None))):
        if when is not None:
            touches.append((_aware(when), who, "reply_sent"))
    for who, when in db.execute(select(InboundReply.handled_by_user_id,
                                       InboundReply.handled_at)
                                .where(InboundReply.lead_id == lead_id,
                                       InboundReply.handled_by_user_id.is_not(None))):
        if when is not None:
            touches.append((_aware(when), who, "reply_handled"))
    if touches:
        when, who, source = min(touches, key=lambda t: t[0])
        return who, source
    owner = db.execute(select(CrmLeadMeta.owner_user_id).where(
        CrmLeadMeta.lead_id == lead_id)).scalar_one_or_none()
    if owner is not None:
        return owner, "lead_owner"
    return None, None


def find_closer(db: Session, lead_id: uuid.UUID | None,
                close_date: date | None) -> tuple[uuid.UUID | None, str | None]:
    """(login user id, source) of the employee who ran the closing meeting."""
    if lead_id is None:
        return None, None
    meetings = db.execute(select(Meeting.host_user_id, Meeting.start_at)
                          .where(Meeting.lead_id == lead_id)
                          .order_by(Meeting.start_at)).all()
    if not meetings:
        return None, None
    if close_date is not None:
        earlier = [m for m in meetings if _aware(m.start_at).date() <= close_date]
        if earlier:
            return earlier[-1].host_user_id, "meeting_host"
    return meetings[-1].host_user_id, "meeting_host"


def _deal_lead_belongs(db: Session, owner: User, deal: Deal) -> bool:
    """A deal's lead_id is trusted only if the lead is the owner's own."""
    from app.db.models import Product, Strategy  # noqa: PLC0415
    if deal.lead_id is None:
        return False
    found = db.execute(
        select(Lead.id).join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Lead.id == deal.lead_id, Product.user_id == owner.id)).first()
    return found is not None


def _new_record(db: Session, owner: User, deal: Deal) -> CommissionDeal:
    lead_id = deal.lead_id if _deal_lead_belongs(db, owner, deal) else None
    setter_login, setter_source = find_setter(db, lead_id)
    closer_login, closer_source = find_closer(db, lead_id, deal.close_date)
    setter = _member_for_login(db, owner.id, setter_login)
    closer = _member_for_login(db, owner.id, closer_login)
    # A login that is not (or no longer) on the team does not get paid by
    # default; the record says "needs assignment" instead of guessing.
    if setter is None:
        setter_source = None
    if closer is None:
        closer_source = None
    record = CommissionDeal(
        user_id=owner.id, deal_id=deal.id,
        setter_member_id=setter.id if setter else None, setter_source=setter_source,
        closer_member_id=closer.id if closer else None, closer_source=closer_source,
        setter_rate_bp=setter.setter_rate_bp if setter else DEFAULT_SETTER_BP,
        closer_rate_bp=closer.closer_rate_bp if closer else DEFAULT_CLOSER_BP,
    )
    db.add(record)
    db.flush()
    return record


def sync(db: Session, owner: User) -> int:
    """Create the commission record of every won deal that has none.
    Returns how many were created. Safe to call on every read."""
    sync_members(db, owner)
    missing = db.execute(
        select(Deal).outerjoin(CommissionDeal, CommissionDeal.deal_id == Deal.id)
        .where(Deal.user_id == owner.id, Deal.stage == DealStage.WON,
               CommissionDeal.id.is_(None))).scalars().all()
    for deal in missing:
        _new_record(db, owner, deal)
    db.commit()
    return len(missing)


# --------------------------------------------------------------------------
# The ledger
# --------------------------------------------------------------------------


@dataclass
class Line:
    role: str
    member: CommissionMember | None
    rate_bp: int
    total_cents: int
    earned_cents: int
    paid_cents: int

    @property
    def owed_cents(self) -> int:
        return max(0, self.earned_cents - self.paid_cents)

    @property
    def status(self) -> str:
        if self.earned_cents == 0:
            return AWAITING
        return DISTRIBUTED if self.owed_cents == 0 else PENDING


def _commission(cents: int, bp: int) -> int:
    """cents x rate, rounded half up to the cent (integer arithmetic)."""
    return (cents * bp + 5000) // 10000


def owned_record(db: Session, owner: User, record_id: uuid.UUID) -> CommissionDeal:
    row = db.execute(select(CommissionDeal).where(
        CommissionDeal.id == record_id,
        CommissionDeal.user_id == owner.id)).scalar_one_or_none()
    if row is None:
        raise CommissionError("commission record not found", 404)
    return row


def _payments(db: Session, record: CommissionDeal) -> list[CommissionClientPayment]:
    return list(db.execute(select(CommissionClientPayment).where(
        CommissionClientPayment.commission_deal_id == record.id,
        CommissionClientPayment.user_id == record.user_id)
        .order_by(CommissionClientPayment.received_on)).scalars())


def _payouts(db: Session, record: CommissionDeal) -> list[CommissionPayout]:
    return list(db.execute(select(CommissionPayout).where(
        CommissionPayout.commission_deal_id == record.id,
        CommissionPayout.user_id == record.user_id)
        .order_by(CommissionPayout.paid_on)).scalars())


def payment_status(value_cents: int, received_cents: int, due: date | None,
                   today: date) -> str:
    if value_cents > 0 and received_cents >= value_cents:
        return PAID
    if received_cents > 0:
        return OVERDUE if due is not None and due < today else PARTIAL
    return OVERDUE if due is not None and due < today else UNPAID


def lines(db: Session, record: CommissionDeal, received_cents: int,
          payouts: list[CommissionPayout]) -> list[Line]:
    value = record.deal.value_cents
    out = []
    for role in ROLES:
        member_id = getattr(record, f"{role}_member_id")
        member = db.get(CommissionMember, member_id) if member_id else None
        if member is not None and member.user_id != record.user_id:
            member = None
        bp = getattr(record, f"{role}_rate_bp")
        paid = sum(p.amount_cents for p in payouts if p.role == role)
        out.append(Line(role=role, member=member, rate_bp=bp,
                        total_cents=_commission(value, bp),
                        earned_cents=_commission(min(received_cents, value), bp),
                        paid_cents=paid))
    return out


def _member_out(member: CommissionMember | None) -> dict | None:
    if member is None:
        return None
    return {"id": str(member.id), "name": member.name, "active": member.active}


def record_out(db: Session, record: CommissionDeal, today: date | None = None) -> dict:
    today = today or _today()
    deal = record.deal
    payments = _payments(db, record)
    payouts = _payouts(db, record)
    received = sum(p.amount_cents for p in payments)
    ls = lines(db, record, received, payouts)
    lead = db.get(Lead, deal.lead_id) if deal.lead_id else None
    if received == 0:
        payout_status = AWAITING
    elif all(line.owed_cents == 0 for line in ls):
        payout_status = DISTRIBUTED
    else:
        payout_status = PENDING
    return {
        "id": str(record.id),
        "deal_id": str(deal.id),
        "deal_name": deal.name,
        "deal_stage": deal.stage.value,
        "client_name": (lead.company or lead.full_name) if lead else deal.name,
        "contact_name": lead.full_name if lead else None,
        "contact_email": lead.email if lead else None,
        "close_date": deal.close_date.isoformat() if deal.close_date else None,
        "currency": deal.currency,
        "value_cents": deal.value_cents,
        "received_cents": received,
        "balance_cents": max(0, deal.value_cents - received),
        "payment_status": payment_status(deal.value_cents, received, record.due_date, today),
        "payout_status": payout_status,
        "invoice_ref": record.invoice_ref,
        "due_date": record.due_date.isoformat() if record.due_date else None,
        "notes": record.notes,
        "setter_source": record.setter_source,
        "closer_source": record.closer_source,
        "lines": [{
            "role": line.role, "member": _member_out(line.member), "rate_bp": line.rate_bp,
            "total_cents": line.total_cents, "earned_cents": line.earned_cents,
            "paid_cents": line.paid_cents, "owed_cents": line.owed_cents,
            "status": line.status,
        } for line in ls],
        "payments": [{"id": str(p.id), "amount_cents": p.amount_cents,
                      "received_on": p.received_on.isoformat(), "reference": p.reference}
                     for p in payments],
        "payouts": [{"id": str(p.id), "role": p.role, "amount_cents": p.amount_cents,
                     "member_id": str(p.member_id) if p.member_id else None,
                     "paid_on": p.paid_on.isoformat(), "method": p.method,
                     "reference": p.reference} for p in payouts],
    }


def ledger(db: Session, owner: User, *, only_member_id: uuid.UUID | None = None,
           today: date | None = None) -> dict:
    """Every commission record of a currently won deal, newest first, with
    totals. `only_member_id` restricts it to the deals that employee is on
    (what an SDR or viewer is allowed to see)."""
    sync(db, owner)
    records = db.execute(
        select(CommissionDeal).join(Deal, Deal.id == CommissionDeal.deal_id)
        .where(CommissionDeal.user_id == owner.id, Deal.user_id == owner.id,
               Deal.stage == DealStage.WON)
        .order_by(Deal.close_date.desc().nulls_last(), CommissionDeal.created_at.desc())
    ).scalars().all()
    if only_member_id is not None:
        records = [r for r in records
                   if only_member_id in (r.setter_member_id, r.closer_member_id)]
    rows = [record_out(db, r, today) for r in records]
    if only_member_id is not None:
        mid = str(only_member_id)
        for row in rows:
            row["lines"] = [ln for ln in row["lines"]
                            if ln["member"] and ln["member"]["id"] == mid]
            row["payouts"] = [p for p in row["payouts"] if p["member_id"] == mid]
    all_lines = [ln for row in rows for ln in row["lines"]]
    summary = {
        "clients": len(rows),
        "value_cents": sum(r["value_cents"] for r in rows),
        "received_cents": sum(r["received_cents"] for r in rows),
        "overdue_cents": sum(r["balance_cents"] for r in rows
                             if r["payment_status"] == OVERDUE),
        "commission_total_cents": sum(ln["total_cents"] for ln in all_lines),
        "commission_earned_cents": sum(ln["earned_cents"] for ln in all_lines),
        "commission_paid_cents": sum(ln["paid_cents"] for ln in all_lines),
        "commission_owed_cents": sum(ln["owed_cents"] for ln in all_lines),
        "needs_assignment": sum(1 for r in rows for ln in r["lines"] if ln["member"] is None),
    }
    return {"summary": summary, "rows": rows}


def team(db: Session, owner: User, *, only_member_id: uuid.UUID | None = None) -> list[dict]:
    """Per employee: commission distributed, owed now, and still waiting on
    a client payment."""
    data = ledger(db, owner)
    out = []
    for member in members(db, owner):
        if only_member_id is not None and member.id != only_member_id:
            continue
        mine = [ln for row in data["rows"] for ln in row["lines"]
                if ln["member"] and ln["member"]["id"] == str(member.id)]
        total = sum(ln["total_cents"] for ln in mine)
        earned = sum(ln["earned_cents"] for ln in mine)
        paid = sum(ln["paid_cents"] for ln in mine)
        out.append({
            "id": str(member.id), "name": member.name, "email": member.email,
            "linked_login": member.member_user_id is not None,
            "active": member.active, "setter_rate_bp": member.setter_rate_bp,
            "closer_rate_bp": member.closer_rate_bp, "payout_method": member.payout_method,
            "deals": len(mine), "total_cents": total, "earned_cents": earned,
            "paid_cents": paid, "owed_cents": max(0, earned - paid),
            "awaiting_client_cents": max(0, total - earned),
        })
    return out


# --------------------------------------------------------------------------
# Writes: overrides, client payments, payouts
# --------------------------------------------------------------------------


def update_record(db: Session, owner: User, record_id: uuid.UUID, changes: dict) -> CommissionDeal:
    record = owned_record(db, owner, record_id)
    paid_out = {p.role for p in _payouts(db, record)}
    for role in ROLES:
        key = f"{role}_member_id"
        if key in changes:
            if role in paid_out:
                raise CommissionError(
                    f"commission was already sent to the {role}; the {role} can't change")
            value = changes[key]
            member = owned_member(db, owner, uuid.UUID(str(value))) if value else None
            setattr(record, key, member.id if member else None)
            setattr(record, f"{role}_source", "manual" if member else None)
            if member is not None and f"{role}_rate_bp" not in changes:
                setattr(record, f"{role}_rate_bp", getattr(member, f"{role}_rate_bp"))
        rate_key = f"{role}_rate_bp"
        if rate_key in changes and changes[rate_key] is not None:
            if role in paid_out:
                raise CommissionError(
                    f"commission was already sent to the {role}; the rate can't change")
            _check_rate(changes[rate_key])
            setattr(record, rate_key, changes[rate_key])
    if "invoice_ref" in changes:
        record.invoice_ref = (changes["invoice_ref"] or "").strip()[:100] or None
    if "due_date" in changes:
        record.due_date = changes["due_date"]
    if "notes" in changes:
        record.notes = (changes["notes"] or "").strip() or None
    db.commit()
    return record


def record_payment(db: Session, owner: User, record_id: uuid.UUID, *, amount_cents: int,
                   received_on: date, reference: str | None,
                   recorded_by: User | None) -> CommissionClientPayment:
    record = owned_record(db, owner, record_id)
    if amount_cents <= 0:
        raise CommissionError("the amount must be more than zero")
    received = sum(p.amount_cents for p in _payments(db, record))
    balance = record.deal.value_cents - received
    if amount_cents > balance:
        raise CommissionError(
            f"that is more than the client still owes ({balance / 100:,.2f} {record.deal.currency})")
    row = CommissionClientPayment(user_id=owner.id, commission_deal_id=record.id,
                                  amount_cents=amount_cents, received_on=received_on,
                                  reference=(reference or "").strip()[:100] or None,
                                  recorded_by_user_id=recorded_by.id if recorded_by else None)
    db.add(row)
    db.commit()
    return row


def delete_payment(db: Session, owner: User, record_id: uuid.UUID,
                   payment_id: uuid.UUID) -> None:
    """Remove a payment entered by mistake. Refused when commission already
    sent would then exceed what is earned."""
    record = owned_record(db, owner, record_id)
    payment = db.execute(select(CommissionClientPayment).where(
        CommissionClientPayment.id == payment_id,
        CommissionClientPayment.commission_deal_id == record.id,
        CommissionClientPayment.user_id == owner.id)).scalar_one_or_none()
    if payment is None:
        raise CommissionError("payment not found", 404)
    remaining = sum(p.amount_cents for p in _payments(db, record)) - payment.amount_cents
    for line in lines(db, record, remaining, _payouts(db, record)):
        if line.paid_cents > line.earned_cents:
            raise CommissionError(
                "commission already sent depends on this payment; remove that payout first",
                409)
    db.delete(payment)
    db.commit()


def record_payout(db: Session, owner: User, record_id: uuid.UUID, *, role: str,
                  amount_cents: int | None, paid_on: date, method: str | None,
                  reference: str | None, recorded_by: User | None) -> CommissionPayout:
    """Record commission sent for one role. With no amount, everything owed
    now is recorded."""
    if role not in ROLES:
        raise CommissionError("role must be setter or closer")
    record = owned_record(db, owner, record_id)
    received = sum(p.amount_cents for p in _payments(db, record))
    line = next(ln for ln in lines(db, record, received, _payouts(db, record))
                if ln.role == role)
    if line.member is None:
        raise CommissionError(f"assign the {role} before recording a payout")
    amount = line.owed_cents if amount_cents is None else amount_cents
    if amount <= 0:
        raise CommissionError("nothing is owed for this role right now", 409)
    if amount > line.owed_cents:
        raise CommissionError(
            f"that is more than is owed ({line.owed_cents / 100:,.2f}); commission is "
            "earned only on what the client has paid")
    row = CommissionPayout(user_id=owner.id, commission_deal_id=record.id,
                           member_id=line.member.id, role=role, amount_cents=amount,
                           paid_on=paid_on,
                           method=(method or "").strip()[:200] or line.member.payout_method,
                           reference=(reference or "").strip()[:100] or None,
                           recorded_by_user_id=recorded_by.id if recorded_by else None)
    db.add(row)
    db.commit()
    return row


def delete_payout(db: Session, owner: User, record_id: uuid.UUID,
                  payout_id: uuid.UUID) -> None:
    record = owned_record(db, owner, record_id)
    payout = db.execute(select(CommissionPayout).where(
        CommissionPayout.id == payout_id, CommissionPayout.commission_deal_id == record.id,
        CommissionPayout.user_id == owner.id)).scalar_one_or_none()
    if payout is None:
        raise CommissionError("payout not found", 404)
    db.delete(payout)
    db.commit()


def member_for_actor(db: Session, owner: User, actor: User | None) -> CommissionMember | None:
    if actor is None:
        return None
    return _member_for_login(db, owner.id, actor.id)
