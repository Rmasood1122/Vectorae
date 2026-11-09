"""Admin > Sales: Vectorae's own customers and the sales team that sold them.

Spec: docs/features/sales-ledger.md. API: app/api/admin_sales.py (growth
dashboard viewers only).

WHO IS A CUSTOMER. Every account that is not an admin, not erased, and not a
sales rep's own login. Their plan and status come from billing_subscriptions.

WHO SOLD THEM. The "sales account" (system setting `sales_account_email`) is
the Vectorae account the sales team prospects from. A customer's sign-up email
is matched to a lead in that account; the setter is the rep who chatted with
that lead and the closer is the rep who hosted its meeting, by the same rules
as the Commissions feature (app/services/commissions.py::find_setter /
find_closer). Members of the sales account's workspace become reps
automatically; more can be added by hand. Unmatched customers show "needs
assignment" and an admin picks the reps.

COMMISSION is paid once, on the customer's FIRST payment: setter_rate x first
payment for the setter, closer_rate x first payment for the closer (defaults
10% / 15%). Nothing is owed until that payment exists. Rates are copied onto
the sale when a rep is assigned.

PAYMENTS are recorded from Stripe (paid invoices, credit purchases: see
app/services/billing.py) and can be added by hand for bank transfers.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    BillingSubscription, CancellationFeedback, CustomerPayment, CustomerSale, Lead, Meeting,
    Message, MessageStatus, Product, SalesPayout, SalesRep, Strategy, User, Workspace,
    WorkspaceMember, InboundReply,
)

ROLES = ("setter", "closer")
DEFAULT_SETTER_BP = 1000
DEFAULT_CLOSER_BP = 1500
MAX_RATE_BP = 10000
GRANTING = ("trialing", "active", "past_due")

REASONS: dict[str, str] = {
    "too_expensive": "Too expensive",
    "not_enough_meetings": "Not enough meetings booked",
    "missing_features": "Missing a feature I need",
    "switched_tool": "Switched to another tool",
    "not_needed_now": "Don't need it right now",
    "technical_issues": "Technical problems",
    "too_complex": "Too hard to use",
    "customer_service": "Support didn't help",
    "other": "Other",
}
# Stripe cancellation_details.feedback -> our reason codes.
STRIPE_FEEDBACK = {
    "too_expensive": "too_expensive", "missing_features": "missing_features",
    "switched_service": "switched_tool", "unused": "not_needed_now",
    "too_complex": "too_complex", "low_quality": "not_enough_meetings",
    "customer_service": "customer_service", "other": "other",
}
PAYMENT_SOURCES = ("subscription", "meeting", "credits", "manual")


class SalesError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _commission(cents: int, bp: int) -> int:
    return (cents * bp + 5000) // 10000


def _display_name(user: User) -> str:
    return (user.full_name or "").strip() or user.email.split("@", 1)[0]


# --------------------------------------------------------------------------
# Recording (called from billing; never raises into the payment path)
# --------------------------------------------------------------------------


def record_payment(db: Session, *, user_id: uuid.UUID, amount_cents: int, currency: str | None,
                   paid_at: datetime | None, source: str, external_ref: str | None,
                   note: str | None = None, recorded_by: User | None = None
                   ) -> CustomerPayment | None:
    """Add one payment. Idempotent on `external_ref`. Does not commit."""
    if amount_cents is None or amount_cents <= 0 or source not in PAYMENT_SOURCES:
        return None
    if external_ref:
        exists = db.execute(select(CustomerPayment.id).where(
            CustomerPayment.external_ref == external_ref)).first()
        if exists:
            return None
    row = CustomerPayment(user_id=user_id, amount_cents=int(amount_cents),
                          currency=(currency or "USD").upper()[:3],
                          paid_at=_aware(paid_at) or _now(), source=source,
                          external_ref=external_ref,
                          note=(note or "").strip()[:300] or None,
                          recorded_by_user_id=recorded_by.id if recorded_by else None)
    db.add(row)
    db.flush()
    return row


def record_cancellation(db: Session, *, user_id: uuid.UUID, reason: str,
                        comment: str | None, source: str, tier: str | None) -> CancellationFeedback:
    """Add one cancellation reason. Unknown codes become "other". Does not commit."""
    row = CancellationFeedback(user_id=user_id,
                               reason=reason if reason in REASONS else "other",
                               comment=(comment or "").strip()[:2000] or None,
                               source=source, tier=tier)
    db.add(row)
    db.flush()
    return row


def stripe_cancellation(obj: dict) -> tuple[str, str | None] | None:
    """(reason, comment) from a Stripe subscription's cancellation_details,
    or None when the customer gave no feedback."""
    details = obj.get("cancellation_details") or {}
    feedback, comment = details.get("feedback"), details.get("comment")
    if not feedback and not comment:
        return None
    return STRIPE_FEEDBACK.get(feedback or "other", "other"), comment


# --------------------------------------------------------------------------
# Sales account and reps
# --------------------------------------------------------------------------


def sales_owner(db: Session) -> User | None:
    from app.services import system_settings  # noqa: PLC0415

    email = (system_settings.get(db, "sales_account_email") or "").strip().lower()
    if not email:
        return None
    return db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()


def _sales_logins(db: Session, owner: User | None) -> list[User]:
    if owner is None:
        return []
    ws = db.execute(select(Workspace).where(Workspace.owner_user_id == owner.id)
                    ).scalar_one_or_none()
    logins = {owner.id: owner}
    if ws is not None:
        for user in db.execute(select(User).join(WorkspaceMember,
                                                 WorkspaceMember.user_id == User.id)
                               .where(WorkspaceMember.workspace_id == ws.id)).scalars():
            logins[user.id] = user
    return list(logins.values())


def sync_reps(db: Session) -> None:
    """Every login on the sales account's workspace has a rep row."""
    for login in _sales_logins(db, sales_owner(db)):
        rep = db.execute(select(SalesRep).where(SalesRep.user_id == login.id)).scalar_one_or_none()
        if rep is None:
            db.add(SalesRep(user_id=login.id, name=_display_name(login), email=login.email,
                            setter_rate_bp=DEFAULT_SETTER_BP, closer_rate_bp=DEFAULT_CLOSER_BP))
            db.flush()


def _check_rate(bp) -> None:
    if bp is not None and not 0 <= bp <= MAX_RATE_BP:
        raise SalesError("a commission rate must be between 0% and 100%")


def get_rep(db: Session, rep_id: uuid.UUID) -> SalesRep:
    rep = db.get(SalesRep, rep_id)
    if rep is None:
        raise SalesError("sales rep not found", 404)
    return rep


def add_rep(db: Session, fields: dict) -> SalesRep:
    name = (fields.get("name") or "").strip()
    if not name:
        raise SalesError("enter the rep's name")
    for key in ("setter_rate_bp", "closer_rate_bp"):
        _check_rate(fields.get(key))
    rep = SalesRep(name=name[:120],
                   setter_rate_bp=fields.get("setter_rate_bp") or DEFAULT_SETTER_BP,
                   closer_rate_bp=fields.get("closer_rate_bp") or DEFAULT_CLOSER_BP)
    for key in ("email", "phone", "role", "payout_method", "notes"):
        setattr(rep, key, (fields.get(key) or "").strip() or None)
    rep.joined_on = fields.get("joined_on")
    db.add(rep)
    db.commit()
    return rep


def update_rep(db: Session, rep_id: uuid.UUID, changes: dict) -> SalesRep:
    rep = get_rep(db, rep_id)
    if "name" in changes:
        name = (changes["name"] or "").strip()
        if not name:
            raise SalesError("enter the rep's name")
        rep.name = name[:120]
    for key in ("setter_rate_bp", "closer_rate_bp"):
        if changes.get(key) is not None:
            _check_rate(changes[key])
            setattr(rep, key, changes[key])
    for key in ("email", "phone", "role", "payout_method", "notes"):
        if key in changes:
            setattr(rep, key, (changes[key] or "").strip() or None)
    if "joined_on" in changes:
        rep.joined_on = changes["joined_on"]
    if changes.get("active") is not None:
        rep.active = bool(changes["active"])
    db.commit()
    return rep


# --------------------------------------------------------------------------
# Customers and attribution
# --------------------------------------------------------------------------


def _is_tombstone(user: User) -> bool:
    from app.services import account_erasure  # noqa: PLC0415
    return account_erasure.is_tombstone(user)


def customers(db: Session) -> list[User]:
    rep_logins = {u for (u,) in db.execute(select(SalesRep.user_id).where(
        SalesRep.user_id.is_not(None)))}
    rows = db.execute(select(User).where(User.is_admin.is_(False))
                      .order_by(User.created_at.desc())).scalars().all()
    return [u for u in rows if u.id not in rep_logins and not _is_tombstone(u)]


def _sales_lead(db: Session, owner: User | None, email: str) -> Lead | None:
    if owner is None or not email:
        return None
    return db.execute(
        select(Lead).join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == owner.id, func.lower(Lead.email) == email.strip().lower())
        .order_by(Lead.created_at.desc()).limit(1)).scalar_one_or_none()


def _rep_for_login(db: Session, login_id: uuid.UUID | None) -> SalesRep | None:
    if login_id is None:
        return None
    return db.execute(select(SalesRep).where(SalesRep.user_id == login_id)).scalar_one_or_none()


def first_payment(db: Session, user_id: uuid.UUID) -> CustomerPayment | None:
    return db.execute(select(CustomerPayment).where(CustomerPayment.user_id == user_id)
                      .order_by(CustomerPayment.paid_at, CustomerPayment.created_at)
                      .limit(1)).scalar_one_or_none()


def _attribute(db: Session, owner: User | None, sale: CustomerSale, customer: User) -> None:
    from app.services import commissions  # noqa: PLC0415

    lead = _sales_lead(db, owner, customer.email)
    if lead is None:
        return
    sale.lead_id = lead.id
    first = first_payment(db, customer.id)
    close_on = (_aware(first.paid_at) if first else _aware(customer.created_at) or _now()).date()
    for role, (login, source) in (("setter", commissions.find_setter(db, lead.id)),
                                  ("closer", commissions.find_closer(db, lead.id, close_on))):
        if getattr(sale, f"{role}_source") == "manual":
            continue
        rep = _rep_for_login(db, login)
        if rep is not None:
            setattr(sale, f"{role}_rep_id", rep.id)
            setattr(sale, f"{role}_source", source)
            setattr(sale, f"{role}_rate_bp", getattr(rep, f"{role}_rate_bp"))


def sync(db: Session) -> None:
    """Reps for the sales workspace; a sale record for every customer; try to
    attribute any sale that is not yet attributed (the sales account may have
    been configured, or the lead added, after the customer signed up)."""
    sync_reps(db)
    owner = sales_owner(db)
    existing = {s.customer_user_id: s for s in db.execute(select(CustomerSale)).scalars()}
    for customer in customers(db):
        sale = existing.get(customer.id)
        if sale is None:
            sale = CustomerSale(customer_user_id=customer.id, setter_rate_bp=DEFAULT_SETTER_BP,
                                closer_rate_bp=DEFAULT_CLOSER_BP)
            db.add(sale)
            db.flush()
        if sale.lead_id is None and not (sale.setter_rep_id and sale.closer_rep_id):
            _attribute(db, owner, sale, customer)
    db.commit()


# --------------------------------------------------------------------------
# Read models
# --------------------------------------------------------------------------


@dataclass
class Line:
    role: str
    rep: SalesRep | None
    rate_bp: int
    owed_total: int
    paid: int

    @property
    def outstanding(self) -> int:
        return max(0, self.owed_total - self.paid)

    @property
    def status(self) -> str:
        if self.rep is None:
            return "needs_assignment"
        if self.owed_total == 0:
            return "awaiting_first_payment"
        return "paid" if self.outstanding == 0 else "unpaid"


def _subscription(db: Session, user_id) -> BillingSubscription | None:
    return db.execute(select(BillingSubscription).where(BillingSubscription.user_id == user_id)
                      .order_by(BillingSubscription.created_at.desc()).limit(1)
                      ).scalar_one_or_none()


def customer_status(sub: BillingSubscription | None) -> str:
    if sub is None:
        return "no_plan"
    if sub.status in GRANTING and sub.cancel_at_period_end:
        return "cancelling"
    return sub.status


def _payouts(db: Session, sale: CustomerSale) -> list[SalesPayout]:
    return list(db.execute(select(SalesPayout).where(SalesPayout.customer_sale_id == sale.id)
                           .order_by(SalesPayout.paid_on)).scalars())


def lines(db: Session, sale: CustomerSale, first_cents: int) -> list[Line]:
    payouts = _payouts(db, sale)
    out = []
    for role in ROLES:
        rep_id = getattr(sale, f"{role}_rep_id")
        rep = db.get(SalesRep, rep_id) if rep_id else None
        bp = getattr(sale, f"{role}_rate_bp")
        out.append(Line(role=role, rep=rep, rate_bp=bp,
                        owed_total=_commission(first_cents, bp) if rep else 0,
                        paid=sum(p.amount_cents for p in payouts if p.role == role)))
    return out


def _rep_out(rep: SalesRep | None) -> dict | None:
    return None if rep is None else {"id": str(rep.id), "name": rep.name, "active": rep.active}


def customer_row(db: Session, customer: User, sale: CustomerSale) -> dict:
    sub = _subscription(db, customer.id)
    payments = list(db.execute(select(CustomerPayment).where(
        CustomerPayment.user_id == customer.id).order_by(CustomerPayment.paid_at)).scalars())
    first = payments[0] if payments else None
    first_cents = first.amount_cents if first else 0
    ls = lines(db, sale, first_cents)
    last_reason = db.execute(select(CancellationFeedback).where(
        CancellationFeedback.user_id == customer.id)
        .order_by(CancellationFeedback.created_at.desc()).limit(1)).scalar_one_or_none()
    return {
        "id": str(customer.id),
        "email": customer.email,
        "name": customer.full_name,
        "company": customer.company_name,
        "country": customer.company_country or customer.personal_country,
        "signed_up_at": _aware(customer.created_at).isoformat() if customer.created_at else None,
        "last_active_at": _aware(customer.last_active_at).isoformat() if customer.last_active_at else None,
        "plan": sub.tier if sub else None,
        "billing_model": sub.billing_model if sub else None,
        "status": customer_status(sub),
        "canceled_at": _aware(sub.canceled_at).isoformat() if sub and sub.canceled_at else None,
        "price_cents": (sub.price_unit_amount_cents or sub.consent_price_cents) if sub else None,
        "price_interval": (sub.price_interval or sub.consent_interval) if sub else None,
        "first_payment_cents": first.amount_cents if first else None,
        "first_paid_at": _aware(first.paid_at).isoformat() if first else None,
        "total_paid_cents": sum(p.amount_cents for p in payments),
        "cancel_reason": last_reason.reason if last_reason else None,
        "sale_id": str(sale.id),
        "lines": [{"role": ln.role, "rep": _rep_out(ln.rep), "rate_bp": ln.rate_bp,
                   "owed_total_cents": ln.owed_total, "paid_cents": ln.paid,
                   "outstanding_cents": ln.outstanding, "status": ln.status} for ln in ls],
    }


def customer_list(db: Session) -> list[dict]:
    sync(db)
    sales = {s.customer_user_id: s for s in db.execute(select(CustomerSale)).scalars()}
    return [customer_row(db, c, sales[c.id]) for c in customers(db) if c.id in sales]


def get_customer(db: Session, customer_id: uuid.UUID) -> tuple[User, CustomerSale]:
    sync(db)
    customer = db.get(User, customer_id)
    sale = db.execute(select(CustomerSale).where(CustomerSale.customer_user_id == customer_id)
                      ).scalar_one_or_none()
    if customer is None or sale is None:
        raise SalesError("customer not found", 404)
    return customer, sale


def customer_profile(db: Session, customer_id: uuid.UUID) -> dict:
    customer, sale = get_customer(db, customer_id)
    row = customer_row(db, customer, sale)
    sub = _subscription(db, customer.id)
    row["subscription"] = None if sub is None else {
        "tier": sub.tier, "billing_model": sub.billing_model, "status": sub.status,
        "trial_ends_at": _aware(sub.trial_ends_at).isoformat() if sub.trial_ends_at else None,
        "current_period_end": (_aware(sub.current_period_end).isoformat()
                               if sub.current_period_end else None),
        "cancel_at_period_end": sub.cancel_at_period_end,
        "started_at": _aware(sub.created_at).isoformat() if sub.created_at else None,
    }
    row["payments"] = [{
        "id": str(p.id), "amount_cents": p.amount_cents, "currency": p.currency,
        "paid_at": _aware(p.paid_at).isoformat(), "source": p.source, "note": p.note,
    } for p in db.execute(select(CustomerPayment).where(CustomerPayment.user_id == customer.id)
                          .order_by(CustomerPayment.paid_at.desc())).scalars()]
    row["cancellations"] = [{
        "reason": f.reason, "label": REASONS.get(f.reason, f.reason), "comment": f.comment,
        "source": f.source, "tier": f.tier, "at": _aware(f.created_at).isoformat(),
    } for f in db.execute(select(CancellationFeedback).where(
        CancellationFeedback.user_id == customer.id)
        .order_by(CancellationFeedback.created_at.desc())).scalars()]
    row["payouts"] = [{
        "id": str(p.id), "role": p.role, "rep_id": str(p.rep_id) if p.rep_id else None,
        "amount_cents": p.amount_cents, "paid_on": p.paid_on.isoformat(), "method": p.method,
        "reference": p.reference,
    } for p in _payouts(db, sale)]
    row["setter_source"], row["closer_source"] = sale.setter_source, sale.closer_source
    row["notes"] = sale.notes
    row["sales_lead"] = _lead_story(db, sale.lead_id)
    row["usage"] = {
        "products": db.execute(select(func.count(Product.id)).where(
            Product.user_id == customer.id)).scalar_one(),
        "leads": db.execute(select(func.count(Lead.id)).join(Strategy, Strategy.id == Lead.strategy_id)
                            .join(Product, Product.id == Strategy.product_id)
                            .where(Product.user_id == customer.id)).scalar_one(),
    }
    return row


def _lead_story(db: Session, lead_id: uuid.UUID | None) -> dict | None:
    """How the sales team won this customer: the lead in the sales account,
    messages sent, replies received and meetings, with who hosted."""
    if lead_id is None:
        return None
    lead = db.get(Lead, lead_id)
    if lead is None:
        return None
    meetings = db.execute(select(Meeting).where(Meeting.lead_id == lead.id)
                          .order_by(Meeting.start_at)).scalars().all()
    hosts = {u.id: _display_name(u) for u in db.execute(select(User).where(
        User.id.in_([m.host_user_id for m in meetings] or [uuid.uuid4()]))).scalars()}
    return {
        "lead_id": str(lead.id), "name": lead.full_name, "company": lead.company,
        "status": lead.status.value if lead.status else None,
        "messages_sent": db.execute(select(func.count(Message.id)).where(
            Message.lead_id == lead.id, Message.status == MessageStatus.SENT)).scalar_one(),
        "replies": db.execute(select(func.count(InboundReply.id)).where(
            InboundReply.lead_id == lead.id)).scalar_one(),
        "meetings": [{"at": _aware(m.start_at).isoformat(), "host": hosts.get(m.host_user_id),
                      "title": m.title} for m in meetings],
    }


def rep_profile(db: Session, rep_id: uuid.UUID) -> dict:
    sync(db)
    rep = get_rep(db, rep_id)
    rows = []
    for c in customer_list(db):
        mine = [ln for ln in c["lines"] if ln["rep"] and ln["rep"]["id"] == str(rep.id)]
        for ln in mine:
            rows.append({"customer_id": c["id"], "email": c["email"], "company": c["company"],
                         "plan": c["plan"], "status": c["status"], "role": ln["role"],
                         "first_payment_cents": c["first_payment_cents"],
                         "owed_total_cents": ln["owed_total_cents"], "paid_cents": ln["paid_cents"],
                         "outstanding_cents": ln["outstanding_cents"], "line_status": ln["status"]})
    out = rep_out(rep, rows)
    out["customers"] = rows
    out["payouts"] = [{
        "amount_cents": p.amount_cents, "paid_on": p.paid_on.isoformat(), "role": p.role,
        "method": p.method, "reference": p.reference, "customer_sale_id": str(p.customer_sale_id),
    } for p in db.execute(select(SalesPayout).where(SalesPayout.rep_id == rep.id)
                          .order_by(SalesPayout.paid_on.desc())).scalars()]
    return out


def rep_out(rep: SalesRep, rows: list[dict]) -> dict:
    return {
        "id": str(rep.id), "name": rep.name, "email": rep.email, "phone": rep.phone,
        "role": rep.role, "linked_login": rep.user_id is not None, "active": rep.active,
        "setter_rate_bp": rep.setter_rate_bp, "closer_rate_bp": rep.closer_rate_bp,
        "payout_method": rep.payout_method, "notes": rep.notes,
        "joined_on": rep.joined_on.isoformat() if rep.joined_on else None,
        "customers_set": sum(1 for r in rows if r["role"] == "setter"),
        "customers_closed": sum(1 for r in rows if r["role"] == "closer"),
        "earned_cents": sum(r["owed_total_cents"] for r in rows),
        "paid_cents": sum(r["paid_cents"] for r in rows),
        "outstanding_cents": sum(r["outstanding_cents"] for r in rows),
    }


def team(db: Session) -> list[dict]:
    rows = customer_list(db)
    out = []
    for rep in db.execute(select(SalesRep).order_by(SalesRep.active.desc(), SalesRep.name)).scalars():
        mine = [{**ln, "role": ln["role"], "owed_total_cents": ln["owed_total_cents"]}
                for c in rows for ln in c["lines"] if ln["rep"] and ln["rep"]["id"] == str(rep.id)]
        out.append(rep_out(rep, mine))
    return out


def _month(dt: datetime) -> str:
    return f"{dt.year:04d}-{dt.month:02d}"


def overview(db: Session, *, days: int = 30, now: datetime | None = None) -> dict:
    now = now or _now()
    rows = customer_list(db)
    since = now - timedelta(days=days)
    start = (now.replace(day=1) - timedelta(days=150)).replace(day=1)
    months = []
    cursor = start
    while cursor <= now:
        months.append(_month(cursor))
        cursor = (cursor + timedelta(days=32)).replace(day=1)
    series = {m: {"month": m, "signups": 0, "new_paying": 0, "churned": 0} for m in months}

    def _in(ts: str | None, after: datetime) -> bool:
        return bool(ts) and datetime.fromisoformat(ts) >= after

    for r in rows:
        for key, field in (("signups", "signed_up_at"), ("new_paying", "first_paid_at"),
                           ("churned", "canceled_at")):
            if r[field]:
                m = r[field][:7]
                if m in series:
                    series[m][key] += 1
    status = Counter(r["status"] for r in rows)
    using = [r for r in rows if r["status"] in GRANTING or r["status"] == "cancelling"]
    plans_active = Counter(r["plan"] for r in using if r["plan"])
    plans_all = Counter(r["plan"] for r in rows if r["plan"])
    reasons = Counter(f.reason for f in db.execute(select(CancellationFeedback).where(
        CancellationFeedback.created_at >= since)).scalars())
    reasons_all = Counter(f.reason for f in db.execute(select(CancellationFeedback)).scalars())
    revenue_period = db.execute(select(func.coalesce(func.sum(CustomerPayment.amount_cents), 0))
                                .where(CustomerPayment.paid_at >= since)).scalar_one()
    revenue_all = db.execute(select(func.coalesce(func.sum(CustomerPayment.amount_cents), 0))
                             ).scalar_one()
    all_lines = [ln for r in rows for ln in r["lines"]]
    churned_period = sum(1 for r in rows if _in(r["canceled_at"], since))
    start_base = sum(1 for r in rows if r["first_paid_at"] or r["status"] != "no_plan")
    return {
        "days": days,
        "customers": len(rows),
        "using_now": len(using),
        "paying_now": status.get("active", 0) + status.get("past_due", 0)
                      + sum(1 for r in using if r["status"] == "cancelling"),
        "trialing": status.get("trialing", 0),
        "cancelling": status.get("cancelling", 0),
        "no_plan": status.get("no_plan", 0),
        "churned_total": status.get("canceled", 0),
        "churned_period": churned_period,
        "churn_rate_period": round(churned_period / start_base, 4) if start_base else 0,
        "signups_period": sum(1 for r in rows if _in(r["signed_up_at"], since)),
        "revenue_period_cents": int(revenue_period),
        "revenue_all_cents": int(revenue_all),
        "monthly": list(series.values()),
        "plans_using": [{"plan": k, "count": v} for k, v in plans_active.most_common()],
        "plans_all": [{"plan": k, "count": v} for k, v in plans_all.most_common()],
        "churn_reasons_period": [{"reason": k, "label": REASONS.get(k, k), "count": v}
                                 for k, v in reasons.most_common()],
        "churn_reasons_all": [{"reason": k, "label": REASONS.get(k, k), "count": v}
                              for k, v in reasons_all.most_common()],
        "commission_earned_cents": sum(ln["owed_total_cents"] for ln in all_lines),
        "commission_paid_cents": sum(ln["paid_cents"] for ln in all_lines),
        "commission_outstanding_cents": sum(ln["outstanding_cents"] for ln in all_lines),
        "needs_assignment": sum(1 for ln in all_lines if ln["status"] == "needs_assignment"),
        "sales_account_configured": sales_owner(db) is not None,
    }


# --------------------------------------------------------------------------
# Writes
# --------------------------------------------------------------------------


def update_sale(db: Session, customer_id: uuid.UUID, changes: dict) -> None:
    _, sale = get_customer(db, customer_id)
    paid_roles = {p.role for p in _payouts(db, sale)}
    for role in ROLES:
        key = f"{role}_rep_id"
        if key in changes:
            if role in paid_roles:
                raise SalesError(f"commission was already paid to the {role}; it can't change", 409)
            rep = get_rep(db, uuid.UUID(str(changes[key]))) if changes[key] else None
            setattr(sale, key, rep.id if rep else None)
            setattr(sale, f"{role}_source", "manual" if rep else None)
            if rep is not None:
                setattr(sale, f"{role}_rate_bp", getattr(rep, f"{role}_rate_bp"))
        rate_key = f"{role}_rate_bp"
        if changes.get(rate_key) is not None:
            if role in paid_roles:
                raise SalesError(f"commission was already paid to the {role}; the rate can't change",
                                 409)
            _check_rate(changes[rate_key])
            setattr(sale, rate_key, changes[rate_key])
    if "notes" in changes:
        sale.notes = (changes["notes"] or "").strip() or None
    db.commit()


def add_manual_payment(db: Session, customer_id: uuid.UUID, *, amount_cents: int,
                       paid_on: date, note: str | None, recorded_by: User) -> None:
    customer, _ = get_customer(db, customer_id)
    if amount_cents <= 0:
        raise SalesError("the amount must be more than zero")
    record_payment(db, user_id=customer.id, amount_cents=amount_cents, currency="USD",
                   paid_at=datetime(paid_on.year, paid_on.month, paid_on.day, tzinfo=timezone.utc),
                   source="manual", external_ref=None, note=note, recorded_by=recorded_by)
    db.commit()


def delete_manual_payment(db: Session, customer_id: uuid.UUID, payment_id: uuid.UUID) -> None:
    customer, sale = get_customer(db, customer_id)
    payment = db.execute(select(CustomerPayment).where(
        CustomerPayment.id == payment_id, CustomerPayment.user_id == customer.id)
    ).scalar_one_or_none()
    if payment is None:
        raise SalesError("payment not found", 404)
    if payment.source != "manual":
        raise SalesError("only payments entered by hand can be removed; Stripe payments are "
                         "recorded by Stripe", 409)
    db.delete(payment)
    db.flush()
    first = first_payment(db, customer.id)
    for ln in lines(db, sale, first.amount_cents if first else 0):
        if ln.paid > ln.owed_total:
            db.rollback()
            raise SalesError("commission already paid depends on this payment; remove that "
                             "payout first", 409)
    db.commit()


def record_payout(db: Session, customer_id: uuid.UUID, *, role: str, amount_cents: int | None,
                  paid_on: date, method: str | None, reference: str | None,
                  recorded_by: User) -> None:
    if role not in ROLES:
        raise SalesError("role must be setter or closer")
    customer, sale = get_customer(db, customer_id)
    first = first_payment(db, customer.id)
    line = next(ln for ln in lines(db, sale, first.amount_cents if first else 0) if ln.role == role)
    if line.rep is None:
        raise SalesError(f"assign the {role} before recording a payout")
    if line.owed_total == 0:
        raise SalesError("nothing is owed until the customer's first payment", 409)
    amount = line.outstanding if amount_cents is None else amount_cents
    if amount <= 0:
        raise SalesError("this commission is already fully paid", 409)
    if amount > line.outstanding:
        raise SalesError(f"that is more than is owed ({line.outstanding / 100:,.2f})")
    db.add(SalesPayout(customer_sale_id=sale.id, rep_id=line.rep.id, role=role,
                       amount_cents=amount, paid_on=paid_on,
                       method=(method or "").strip()[:200] or line.rep.payout_method,
                       reference=(reference or "").strip()[:100] or None,
                       recorded_by_user_id=recorded_by.id))
    db.commit()


def delete_payout(db: Session, customer_id: uuid.UUID, payout_id: uuid.UUID) -> None:
    _, sale = get_customer(db, customer_id)
    payout = db.execute(select(SalesPayout).where(
        SalesPayout.id == payout_id, SalesPayout.customer_sale_id == sale.id)).scalar_one_or_none()
    if payout is None:
        raise SalesError("payout not found", 404)
    db.delete(payout)
    db.commit()
