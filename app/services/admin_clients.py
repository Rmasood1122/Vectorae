"""Admin > Clients: booked meetings and payment status per client workspace.

Spec: docs/features/admin-client-dashboard.md.

WHAT A "CLIENT" IS HERE. A ClientWorkspace -- one client an agency runs
outreach for (app/services/client_workspaces.py). Its meetings are the
meetings of the leads in ITS campaigns (strategies.client_workspace_id), so a
lead in another client's or the agency's own campaign can never appear in this
client's numbers: every query below starts from that client's lead ids.

WHERE A BOOKED MEETING COMES FROM. Three sources, one row each:

  calendar   a booking on a Vectorae booking page (calendar_bookings) whose
             lead is in the client's campaigns. Its status comes from the
             booking (cancelled / no_show), else from the meeting created for
             it (meetings.booking_id: completed / cancelled), else "booked".
  manual     a meeting created by hand for one of the client's leads
             (meetings with no booking).
  calendly   a Calendly booking: a BOOKED outcome on channel "calendly". The
             time comes from its meeting-prep brief when one exists (briefs are
             only written while meeting prep is enabled); a later Calendly
             cancel for the same lead makes it "cancelled"; a second booking
             with no cancel in between is a RESCHEDULE, so only the later one
             is listed. Calendly sends nothing when a call is held or missed,
             so a Calendly row is never "completed" or "no_show".

  Nothing is guessed: a meeting whose time has passed stays "booked" until
  someone marks it, and the UI says it is awaiting an outcome.

PAYMENT. Client invoices are issued by hand outside Vectorae. client_invoices
records that one was issued (charged) and when it was paid, so this module can
say which closed months have billable activity and no invoice yet, and which
invoices are unpaid or overdue. The suggested amount for a month is the
client's retainer plus its per-meeting fee x meetings that were booked or
completed in that month (cancelled and no-shows excluded) -- a suggestion the
admin can change, never an amount charged automatically.

Every function here is read-only except issue_invoice / mark_paid /
void_invoice, which commit and are called only from admin endpoints.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    BookingStatus,
    CalendarBooking,
    ClientInvoice,
    ClientWorkspace,
    Lead,
    MeetingPrepBrief,
    Meeting,
    MeetingStatus,
    Outcome,
    OutcomeEvent,
    Strategy,
    User,
    Workspace,
)

# Meeting statuses as the admin sees them.
BOOKED, COMPLETED, CANCELLED, NO_SHOW = "booked", "completed", "cancelled", "no_show"
MEETING_STATUSES = (BOOKED, COMPLETED, CANCELLED, NO_SHOW)
#: What a suggested invoice charges for. A cancelled meeting or a no-show
#: was not delivered.
BILLABLE = (BOOKED, COMPLETED)

# Invoice statuses.
ISSUED, PAID, VOID = "issued", "paid", "void"

# Client payment status, most urgent first.
OVERDUE = "overdue"
AWAITING_PAYMENT = "awaiting_payment"
NEEDS_INVOICE = "needs_invoice"
PAID_UP = "paid"
NOTHING_TO_BILL = "nothing_to_bill"
PAYMENT_LABELS = {
    OVERDUE: "Payment overdue",
    AWAITING_PAYMENT: "Invoiced, awaiting payment",
    NEEDS_INVOICE: "Invoice needed",
    PAID_UP: "Paid up",
    NOTHING_TO_BILL: "Nothing to bill yet",
}

#: How far back "months without an invoice" looks.
LOOKBACK_MONTHS = 12
#: A Calendly brief is written in the same webhook request as its outcome.
_BRIEF_PAIRING_WINDOW = timedelta(minutes=10)
_MAX_PERIOD_AMOUNT_CENTS = 10**12


class AdminClientError(ValueError):
    """A refused admin write. The message is safe to show."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _aware(value).isoformat()
    return value.isoformat()


def month_start(value: date | datetime) -> date:
    return date(value.year, value.month, 1)


def _shift_month(value: date, months: int) -> date:
    index = value.year * 12 + (value.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def parse_period(raw: str) -> date:
    """'2026-03' (or any date in that month) -> date(2026, 3, 1)."""
    text = (raw or "").strip()
    try:
        if len(text) == 7:
            return date(int(text[:4]), int(text[5:7]), 1)
        return month_start(date.fromisoformat(text))
    except (ValueError, IndexError):
        raise AdminClientError("period must be a month, e.g. 2026-03") from None


# --------------------------------------------------------------------------
# Lookup
# --------------------------------------------------------------------------


def get_client(db: Session, client_id) -> ClientWorkspace | None:
    return db.get(ClientWorkspace, client_id)


def all_clients(db: Session, *, include_archived: bool = False) -> list[ClientWorkspace]:
    query = select(ClientWorkspace).order_by(ClientWorkspace.name)
    if not include_archived:
        query = query.where(ClientWorkspace.status != "archived")
    return list(db.execute(query).scalars())


def _agency_emails(db: Session, workspace_ids: set) -> dict:
    if not workspace_ids:
        return {}
    rows = db.execute(
        select(Workspace.id, User.email)
        .join(User, User.id == Workspace.owner_user_id)
        .where(Workspace.id.in_(workspace_ids))
    ).all()
    return {ws_id: email for ws_id, email in rows}


def _client_leads(db: Session, client: ClientWorkspace) -> dict:
    """{lead_id: Lead} for every lead in this client's campaigns -- the only
    door into a client's meetings."""
    strategy_ids = select(Strategy.id).where(Strategy.client_workspace_id == client.id)
    rows = db.execute(select(Lead).where(Lead.strategy_id.in_(strategy_ids))).scalars()
    return {lead.id: lead for lead in rows}


# --------------------------------------------------------------------------
# Meetings
# --------------------------------------------------------------------------


def _row(*, meeting_id: str, source: str, lead: Lead | None, name, email, start_at,
         end_at, status: str, booked_at, title=None, meeting_url=None) -> dict:
    return {
        "id": meeting_id,
        "source": source,
        "lead_id": str(lead.id) if lead is not None else None,
        "prospect_name": name or (lead.full_name if lead is not None else None),
        "prospect_email": email or (lead.email if lead is not None else None),
        "company": lead.company if lead is not None else None,
        "start_at": _iso(start_at),
        "end_at": _iso(end_at),
        "booked_at": _iso(booked_at),
        "status": status,
        "title": title,
        "meeting_url": meeting_url,
    }


def _calendar_rows(db: Session, leads: dict) -> list[dict]:
    if not leads:
        return []
    bookings = list(db.execute(
        select(CalendarBooking).where(CalendarBooking.lead_id.in_(list(leads)))
    ).scalars())
    meetings_by_booking: dict = {}
    if bookings:
        for meeting in db.execute(select(Meeting).where(
                Meeting.booking_id.in_([b.id for b in bookings]))).scalars():
            meetings_by_booking.setdefault(meeting.booking_id, meeting)
    rows = []
    for booking in bookings:
        meeting = meetings_by_booking.get(booking.id)
        if booking.status is BookingStatus.CANCELLED:
            status = CANCELLED
        elif booking.status is BookingStatus.NO_SHOW:
            status = NO_SHOW
        elif meeting is not None and meeting.status is MeetingStatus.COMPLETED:
            status = COMPLETED
        elif meeting is not None and meeting.status is MeetingStatus.CANCELLED:
            status = CANCELLED
        else:
            status = BOOKED
        rows.append(_row(
            meeting_id=f"booking:{booking.id}", source="calendar",
            lead=leads.get(booking.lead_id), name=booking.invitee_name,
            email=booking.invitee_email, start_at=booking.start_at, end_at=booking.end_at,
            status=status, booked_at=booking.created_at,
            title=meeting.title if meeting is not None else None,
            meeting_url=booking.meeting_link or (meeting.meeting_url if meeting else None),
        ))
    return rows


def _manual_rows(db: Session, leads: dict) -> list[dict]:
    if not leads:
        return []
    meetings = db.execute(select(Meeting).where(
        Meeting.lead_id.in_(list(leads)), Meeting.booking_id.is_(None))).scalars()
    status_map = {MeetingStatus.COMPLETED: COMPLETED, MeetingStatus.CANCELLED: CANCELLED}
    return [_row(
        meeting_id=f"meeting:{meeting.id}", source="manual", lead=leads.get(meeting.lead_id),
        name=None, email=None, start_at=meeting.start_at, end_at=meeting.end_at,
        status=status_map.get(meeting.status, BOOKED), booked_at=meeting.created_at,
        title=meeting.title, meeting_url=meeting.meeting_url,
    ) for meeting in meetings]


def _calendly_rows(db: Session, leads: dict) -> list[dict]:
    if not leads:
        return []
    outcomes = db.execute(
        select(Outcome)
        .where(Outcome.lead_id.in_(list(leads)), Outcome.channel == "calendly",
               Outcome.event.in_([OutcomeEvent.BOOKED, OutcomeEvent.REPLIED]))
        .order_by(Outcome.lead_id, Outcome.ts)
    ).scalars()
    by_lead: dict = defaultdict(list)
    for outcome in outcomes:
        if outcome.event is OutcomeEvent.REPLIED and not (outcome.meta_json or {}).get("canceled"):
            continue
        by_lead[outcome.lead_id].append(outcome)
    if not by_lead:
        return []

    briefs: dict = defaultdict(list)
    for brief in db.execute(
        select(MeetingPrepBrief)
        .where(MeetingPrepBrief.lead_id.in_(list(by_lead)),
               MeetingPrepBrief.source == "calendly")
        .order_by(MeetingPrepBrief.created_at)
    ).scalars():
        briefs[brief.lead_id].append(brief)

    rows = []
    for lead_id, events in by_lead.items():
        lead = leads.get(lead_id)
        unused = list(briefs.get(lead_id, []))
        for index, event in enumerate(events):
            if event.event is not OutcomeEvent.BOOKED:
                continue
            following = events[index + 1] if index + 1 < len(events) else None
            if following is not None and following.event is OutcomeEvent.BOOKED:
                continue  # rescheduled: the later booking is the meeting
            cancelled = following is not None   # the next event is a cancel
            booked_at = _aware(event.ts)
            brief = next((b for b in unused
                          if abs(_aware(b.created_at) - booked_at) <= _BRIEF_PAIRING_WINDOW),
                         None)
            if brief is not None:
                unused.remove(brief)
            rows.append(_row(
                meeting_id=f"calendly:{event.id}", source="calendly", lead=lead,
                name=None, email=None,
                start_at=brief.meeting_start_at if brief is not None else None,
                end_at=None, status=CANCELLED if cancelled else BOOKED, booked_at=booked_at,
                meeting_url=brief.meeting_url if brief is not None else None,
            ))
    return rows


def _sort_key(row: dict) -> str:
    return row["start_at"] or row["booked_at"] or ""


def client_meetings(db: Session, client: ClientWorkspace, *,
                    leads: dict | None = None) -> list[dict]:
    """Every booked meeting for this client, newest meeting time first."""
    leads = _client_leads(db, client) if leads is None else leads
    rows = [*_calendar_rows(db, leads), *_manual_rows(db, leads), *_calendly_rows(db, leads)]
    rows.sort(key=_sort_key, reverse=True)
    return rows


def meeting_counts(rows: list[dict]) -> dict:
    counts = {status: 0 for status in MEETING_STATUSES}
    for row in rows:
        counts[row["status"]] += 1
    return {"total_booked": len(rows), **counts}


def _meeting_month(row: dict) -> date | None:
    value = row["start_at"] or row["booked_at"]
    if not value:
        return None
    return month_start(datetime.fromisoformat(value))


# --------------------------------------------------------------------------
# Invoices and payment status
# --------------------------------------------------------------------------


def _invoices(db: Session, client: ClientWorkspace) -> list[ClientInvoice]:
    return list(db.execute(
        select(ClientInvoice).where(ClientInvoice.client_workspace_id == client.id)
        .order_by(ClientInvoice.period_start.desc(), ClientInvoice.issued_at.desc())
    ).scalars())


def invoice_out(invoice: ClientInvoice, now: datetime | None = None) -> dict:
    now = now or _now()
    due = _aware(invoice.due_at)
    return {
        "id": str(invoice.id),
        "client_id": str(invoice.client_workspace_id),
        "period": invoice.period_start.strftime("%Y-%m"),
        "amount_cents": int(invoice.amount_cents),
        "currency": invoice.currency,
        "meetings_count": invoice.meetings_count,
        "status": invoice.status,
        "reference": invoice.reference,
        "issued_at": _iso(invoice.issued_at),
        "due_at": _iso(invoice.due_at),
        "paid_at": _iso(invoice.paid_at),
        "voided_at": _iso(invoice.voided_at),
        "note": invoice.note,
        "overdue": invoice.status == ISSUED and due is not None and due < now,
    }


def _suggested_months(client: ClientWorkspace, rows: list[dict],
                      invoices: list[ClientInvoice], now: datetime) -> list[dict]:
    """Closed months (before this one) with something to bill and no live
    invoice, oldest first, within LOOKBACK_MONTHS."""
    current = month_start(now)
    earliest = max(month_start(_aware(client.created_at) or now),
                   _shift_month(current, -LOOKBACK_MONTHS))
    billable = defaultdict(int)
    for row in rows:
        if row["status"] in BILLABLE:
            month = _meeting_month(row)
            if month is not None:
                billable[month] += 1
    invoiced = {inv.period_start for inv in invoices if inv.status != VOID}
    retainer = int(client.monthly_fee_cents or 0)
    per_meeting = int(client.per_meeting_fee_cents or 0)

    out = []
    month = earliest
    while month < current:
        count = billable.get(month, 0)
        amount = retainer + per_meeting * count
        if month not in invoiced and amount > 0:
            out.append({"period": month.strftime("%Y-%m"), "billable_meetings": count,
                        "retainer_cents": retainer, "per_meeting_fee_cents": per_meeting,
                        "suggested_amount_cents": amount, "currency": client.currency})
        month = _shift_month(month, 1)
    return out


def payment_summary(client: ClientWorkspace, rows: list[dict],
                    invoices: list[ClientInvoice], now: datetime | None = None) -> dict:
    now = now or _now()
    live = [inv for inv in invoices if inv.status != VOID]
    unpaid = [inv for inv in live if inv.status == ISSUED]
    overdue = [inv for inv in unpaid
               if inv.due_at is not None and _aware(inv.due_at) < now]
    to_invoice = _suggested_months(client, rows, invoices, now)

    if overdue:
        status = OVERDUE
    elif unpaid:
        status = AWAITING_PAYMENT
    elif to_invoice:
        status = NEEDS_INVOICE
    elif live:
        status = PAID_UP
    else:
        status = NOTHING_TO_BILL

    latest = live[0] if live else None
    return {
        "status": status,
        "label": PAYMENT_LABELS[status],
        "currency": client.currency,
        "invoiced_cents": sum(int(inv.amount_cents) for inv in live),
        "paid_cents": sum(int(inv.amount_cents) for inv in live if inv.status == PAID),
        "outstanding_cents": sum(int(inv.amount_cents) for inv in unpaid),
        "unpaid_invoices": len(unpaid),
        "overdue_invoices": len(overdue),
        "months_to_invoice": to_invoice,
        "last_invoice": invoice_out(latest, now) if latest is not None else None,
    }


# --------------------------------------------------------------------------
# Views
# --------------------------------------------------------------------------


def _client_head(client: ClientWorkspace, agency_email: str | None) -> dict:
    return {
        "id": str(client.id),
        "name": client.name,
        "status": client.status,
        "agency_email": agency_email,
        "contact_name": client.contact_name,
        "contact_email": client.contact_email,
        "billing_email": client.billing_email,
        "billing_reference": client.billing_reference,
        "currency": client.currency,
        "monthly_fee_cents": int(client.monthly_fee_cents or 0),
        "per_meeting_fee_cents": int(client.per_meeting_fee_cents or 0),
    }


def overview(db: Session, *, include_archived: bool = False,
             now: datetime | None = None) -> list[dict]:
    """One row per client: meeting counts and payment status."""
    now = now or _now()
    clients = all_clients(db, include_archived=include_archived)
    emails = _agency_emails(db, {c.workspace_id for c in clients})
    out = []
    for client in clients:
        rows = client_meetings(db, client)
        out.append({
            **_client_head(client, emails.get(client.workspace_id)),
            "meetings": meeting_counts(rows),
            "payment": payment_summary(client, rows, _invoices(db, client), now),
        })
    return out


def detail(db: Session, client: ClientWorkspace, *, status: str | None = None,
           now: datetime | None = None) -> dict:
    """One client's dashboard: counts, payment status, every meeting, every invoice."""
    now = now or _now()
    rows = client_meetings(db, client)
    invoices = _invoices(db, client)
    listed = [r for r in rows if r["status"] == status] if status else rows
    return {
        **_client_head(client, _agency_emails(db, {client.workspace_id}).get(
            client.workspace_id)),
        "meetings": meeting_counts(rows),
        "payment": payment_summary(client, rows, invoices, now),
        "meeting_rows": listed,
        "invoices": [invoice_out(inv, now) for inv in invoices],
        "generated_at": now.isoformat(),
    }


# --------------------------------------------------------------------------
# Admin writes
# --------------------------------------------------------------------------


def owned_invoice(db: Session, client: ClientWorkspace, invoice_id) -> ClientInvoice | None:
    invoice = db.get(ClientInvoice, invoice_id)
    if invoice is None or invoice.client_workspace_id != client.id:
        return None
    return invoice


def issue_invoice(db: Session, client: ClientWorkspace, admin: User, *, period: str,
                  amount_cents: int, currency: str | None = None,
                  meetings_count: int | None = None, reference: str | None = None,
                  issued_at: datetime | None = None, due_at: datetime | None = None,
                  note: str | None = None) -> ClientInvoice:
    start = parse_period(period)
    if not 0 < int(amount_cents) <= _MAX_PERIOD_AMOUNT_CENTS:
        raise AdminClientError("amount must be more than 0")
    if meetings_count is not None and meetings_count < 0:
        raise AdminClientError("meetings count cannot be negative")
    existing = db.execute(select(func.count(ClientInvoice.id)).where(
        ClientInvoice.client_workspace_id == client.id,
        ClientInvoice.period_start == start,
        ClientInvoice.status != VOID)).scalar_one()
    if existing:
        raise AdminClientError(
            f"{start:%Y-%m} already has an invoice; void it first to re-issue")
    issued = _aware(issued_at) or _now()
    due = _aware(due_at)
    if due is not None and due < issued:
        raise AdminClientError("the due date cannot be before the issue date")
    code = (currency or client.currency or "USD").strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise AdminClientError("currency must be a 3-letter code, e.g. USD")
    invoice = ClientInvoice(
        id=uuid.uuid4(), client_workspace_id=client.id, period_start=start,
        amount_cents=int(amount_cents), currency=code, meetings_count=meetings_count,
        status=ISSUED, reference=(reference or "").strip() or None, issued_at=issued,
        due_at=due, note=(note or "").strip() or None, issued_by_user_id=admin.id,
    )
    db.add(invoice)
    db.commit()
    return invoice


def mark_paid(db: Session, invoice: ClientInvoice, admin: User, *,
              paid_at: datetime | None = None, note: str | None = None) -> ClientInvoice:
    if invoice.status != ISSUED:
        raise AdminClientError(f"only an issued invoice can be marked paid (this one is "
                               f"{invoice.status})")
    paid = _aware(paid_at) or _now()
    if paid < _aware(invoice.issued_at):
        raise AdminClientError("the payment date cannot be before the issue date")
    invoice.status, invoice.paid_at = PAID, paid
    invoice.paid_recorded_by_user_id = admin.id
    if note and note.strip():
        invoice.note = "\n".join(filter(None, [invoice.note, f"Paid: {note.strip()}"]))
    db.commit()
    return invoice


def void_invoice(db: Session, invoice: ClientInvoice, admin: User, *, note: str) -> ClientInvoice:
    if invoice.status != ISSUED:
        raise AdminClientError(f"only an unpaid invoice can be voided (this one is "
                               f"{invoice.status})")
    if not (note or "").strip():
        raise AdminClientError("say why the invoice is being voided")
    invoice.status, invoice.voided_at = VOID, _now()
    invoice.voided_by_user_id = admin.id
    invoice.note = "\n".join(filter(None, [invoice.note, f"Voided: {note.strip()}"]))
    db.commit()
    return invoice
