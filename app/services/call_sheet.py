"""The call sheet: which leads a person may phone today, and what to say.

This module chooses, screens and renders. It sends nothing, writes nothing and
reads no clock (docs/features/daily-call-sheet.md). The boundary that matters:
a phone that must stay hidden is removed BEFORE rendering -- `SheetEntry.phone`
is None -- so no template, however it is changed later, can print it.

A phone is shown only when all four hold: the lead came from an imported
licence file, its US state is on record, the account owner cleared that state
in CALL_SHEET_STATES_CLEARED, and the number is US-shaped. Nothing here checks
a Do Not Call list or the phone type; the mail says so.
"""
from __future__ import annotations

import html as html_lib
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Lead, LeadStatus, Product, Strategy
from app.services import (
    business_dataset,
    call_script,
    domain_lookup,
    lead_timezone,
    person_names,
    sender_identity,
)

#: Builder's constants, not founder decisions (the spec says so).
MAX_LEADS_PER_SHEET = 50
MAX_RECIPIENTS = 10
NEAR_MISS_SPAN = 10
MAX_PRINTED_CHARS = 200

HIDDEN_NOT_CLEARED = "Phone hidden: calling in this state is not cleared yet."
HIDDEN_STATE_UNKNOWN = "Phone hidden: this lead's state is not on record."
HIDDEN_NOT_US_NUMBER = "Phone hidden: the number on record is not a US number."

FOOTER: tuple[str, ...] = (
    "These numbers have not been checked against any Do Not Call list or for phone type "
    "(mobile or landline).",
    "A shown phone means only that calling in that state was switched on by the account owner.",
    "A lead listed with a hidden phone is listed one more time when its state is cleared.",
    "This is an internal message. It was not sent to any lead. Do not forward it. "
    "Delete it when you have finished with it.",
)
_SCORING_OFF = "Lead scoring is switched off, so new leads are not being scored."
_NOT_ON_RECORD = "not on record"
_ADDRESS = re.compile(r'^[^@\s,;<>"]+@[^@\s,;<>"]+\.[a-z]{2,}$')


@dataclass(frozen=True)
class SheetEntry:
    """One lead as the mail may show it. Holds no email address and no title."""

    lead_id: uuid.UUID
    display_name: str
    company: str
    trade: str
    city: str
    state: str | None            # two letters, lower case
    score: int
    phone: str | None            # None = hidden; a hidden phone is NOT in the object
    hidden_reason: str           # "" or one of the three HIDDEN_ constants
    call_window: str
    script: call_script.Script


# -- settings parsing ---------------------------------------------------------

def cleared_states(raw: str | None) -> frozenset[str]:
    """Two-letter US state codes only. '*', 'all' and state names are dropped,
    so no single value can clear every state."""
    codes = (part.strip().lower() for part in (raw or "").split(","))
    return frozenset(code for code in codes if code in business_dataset._STATE_CODES)


def recipients(raw: str | None) -> tuple[list[str], int]:
    """(addresses to mail, how many values were dropped). A repeat is not a drop."""
    kept: list[str] = []
    dropped = 0
    for part in (raw or "").split(","):
        value = part.strip().lower()
        if not value or value in kept:
            continue
        if _ADDRESS.match(value) and len(kept) < MAX_RECIPIENTS:
            kept.append(value)
        else:
            dropped += 1
    return kept, dropped


def threshold(value: int) -> int:
    return max(0, min(100, int(value)))


# -- selection ----------------------------------------------------------------

def _candidates(owner_id: uuid.UUID):
    """Verified leads of ONE account that have a phone (R-C4: the owner filter
    is part of the query, never a later check)."""
    return (
        select(Lead)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == owner_id,
               Lead.status == LeadStatus.VERIFIED,
               Lead.phone.isnot(None), Lead.phone != "")
    )


def select_leads(db: Session, owner_id: uuid.UUID, threshold: int) -> list[Lead]:
    """This account's verified leads scored strictly above `threshold`, best
    first. Suppression is read now, at call time, for every identifier the
    lead has. No limit: the cut to one sheet is the delivery step's."""
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415

    rows = db.execute(
        _candidates(owner_id)
        .where(Lead.ai_booking_likelihood > threshold)
        .order_by(Lead.ai_booking_likelihood.desc(), Lead.created_at, Lead.id)
    ).scalars().all()
    return [
        lead for lead in rows
        if (lead.phone or "").strip()
        and not is_suppressed(db, email=lead.email, phone=lead.phone,
                              linkedin=lead.linkedin_url)
    ]


def near_miss_count(db: Session, owner_id: uuid.UUID, threshold: int) -> int:
    """How many of this account's verified leads sit in the ten points at or
    under the bar. A count only: no name, no suppression pass."""
    query = select(func.count()).select_from(
        _candidates(owner_id)
        .where(Lead.ai_booking_likelihood >= threshold - NEAR_MISS_SPAN,
               Lead.ai_booking_likelihood <= threshold)
        .subquery())
    return int(db.execute(query).scalar_one())


# -- the phone gate -----------------------------------------------------------

def _raw(lead: Lead) -> dict:
    """The stored source row of a licence-file lead, else {}."""
    if lead.source != business_dataset.SOURCE or not isinstance(lead.enrichment_json, dict):
        return {}
    raw = lead.enrichment_json.get("raw")
    return raw if isinstance(raw, dict) else {}


def lead_state(lead: Lead) -> str | None:
    """The lead's US state code, or None unless the record itself proves it."""
    raw = _raw(lead)
    value = raw.get("state")
    state = business_dataset.normalise_state(value if isinstance(value, str) else None)
    if state not in business_dataset._STATE_CODES:
        return None
    return state if domain_lookup.lead_country(lead) == "us" else None


def phone_for(lead: Lead, cleared: frozenset[str]) -> tuple[str | None, str]:
    """(phone, "") when it may be shown, else (None, why it is hidden)."""
    state = lead_state(lead)
    if state is None:
        return None, HIDDEN_STATE_UNKNOWN
    if state not in cleared:
        return None, HIDDEN_NOT_CLEARED
    digits = re.sub(r"\D", "", lead.phone or "")
    if not (len(digits) == 10 or (len(digits) == 11 and digits.startswith("1"))):
        return None, HIDDEN_NOT_US_NUMBER
    return (lead.phone or "").strip(), ""


def call_window(state: str | None) -> str:
    """Never a guessed zone: lead_timezone.resolve falls back to the strategy,
    the account and a default, so only the state table is asked."""
    zone = lead_timezone.zone_for("us", state) if state else None
    if zone:
        return (f"Call only between 8 a.m. and 9 p.m. their time ({zone}). Some states have "
                "more than one time zone. Check the local time before you call.")
    return ("Local time is not known. Find the local time before you call. Never call before "
            "8 a.m. or after 9 p.m. their time.")


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def build_entries(db: Session, leads: Sequence[Lead],
                  cleared: frozenset[str]) -> list[SheetEntry]:
    """`leads` as sheet entries, in the order given. `leads` must come from
    `select_leads`, which is what scopes them to one account."""
    strategy_ids = {lead.strategy_id for lead in leads}
    strategies = {
        s.id: s for s in db.execute(
            select(Strategy).where(Strategy.id.in_(strategy_ids))).scalars()
    } if strategy_ids else {}
    sellers: dict[uuid.UUID, sender_identity.SenderIdentity] = {}
    entries: list[SheetEntry] = []
    for lead in leads:
        if lead.strategy_id not in sellers:
            sellers[lead.strategy_id] = sender_identity.for_strategy(
                db, strategies.get(lead.strategy_id))
        seller = sellers[lead.strategy_id]
        raw = _raw(lead)
        trade, city = _text(raw.get("industry")), _text(raw.get("city"))
        name, company = _text(lead.full_name), _text(lead.company)
        state = lead_state(lead)
        phone, hidden = phone_for(lead, cleared)
        entries.append(SheetEntry(
            lead_id=lead.id, display_name=name or company, company=company,
            trade=trade, city=city, state=state,
            score=int(lead.ai_booking_likelihood or 0),
            phone=phone, hidden_reason=hidden, call_window=call_window(state),
            script=call_script.build(
                first_name=person_names.greeting_name(lead.full_name),
                # a dataset lead with no business name carries the person's
                # name in `company`; that is not a company to ask for
                lead_company="" if company == name else company,
                trade=trade, city=city,
                product=seller.product, seller_company=seller.company),
        ))
    return entries


# -- rendering ----------------------------------------------------------------

def _shown(value: str | None) -> str:
    """One line, at most MAX_PRINTED_CHARS: a line break in lead data cannot
    start a line of its own in the mail."""
    return " ".join((value or "").split())[:MAX_PRINTED_CHARS]


def _place(entry: SheetEntry) -> str:
    parts = [_shown(entry.city), (entry.state or "").upper()]
    return ", ".join(part for part in parts if part)


def _entry_lines(entry: SheetEntry, index: int, total: int) -> list[str]:
    lines = [
        f"Lead {index} of {total}",
        f"Name: {_shown(entry.display_name) or _NOT_ON_RECORD}",
        f"Company: {_shown(entry.company) or _NOT_ON_RECORD}",
        f"Trade: {_shown(entry.trade) or _NOT_ON_RECORD}",
        f"Place: {_place(entry) or _NOT_ON_RECORD}",
        f"Score: {entry.score}",
        f"Phone: {_shown(entry.phone) if entry.phone else entry.hidden_reason}",
        f"When to call: {entry.call_window}",
        "What to say:",
    ]
    lines += [f"  {n}. {line}" for n, line in enumerate(entry.script.spoken, start=1)]
    lines.append("For the caller, do not read aloud:")
    lines += [f"  - {note}" for note in entry.script.notes]
    return lines


def render(entries: Sequence[SheetEntry], *, run_date: date, threshold: int, near_misses: int,
           held_over: int = 0, scoring_on: bool = True) -> tuple[str, str, str]:
    """(subject, html, text). Pure. The subject carries the date and a count
    only; the body has no link, no image and nothing that tracks."""
    day = run_date.isoformat()
    total = len(entries)
    if total:
        subject = f"Vectorae call sheet {day}: {total} new leads"
        head = [f"Call sheet for {day}. {total} new leads scored above {threshold}. "
                "Each lead is listed once."]
        if held_over > 0:
            head.append(f"{held_over} more leads are waiting and will be listed tomorrow.")
    else:
        subject = f"Vectorae call sheet {day}: no new leads"
        head = [f"No new leads above {threshold} today.",
                f"{near_misses} verified leads scored from "
                f"{max(0, threshold - NEAR_MISS_SPAN)} to {threshold}."]
    if not scoring_on:
        head.append(_SCORING_OFF)

    blocks = [head]
    blocks += [_entry_lines(entry, i, total) for i, entry in enumerate(entries, start=1)]
    blocks.append(list(FOOTER))

    text = "\n\n".join("\n".join(block) for block in blocks) + "\n"
    html = "\n".join(
        "<p>" + "<br>\n".join(html_lib.escape(line) for line in block) + "</p>"
        for block in blocks)
    return subject, html, text
