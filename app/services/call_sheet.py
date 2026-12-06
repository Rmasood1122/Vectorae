"""The call sheet: which leads a person may phone today, and what to say.

Everything above the "delivery" section chooses, screens and renders: it sends
nothing, writes nothing and reads no clock (docs/features/daily-call-sheet.md). The
boundary that matters: a phone that must stay hidden is removed BEFORE
rendering -- `SheetEntry.phone` is None -- so no template, however it is
changed later, can print it. `send_daily` is the one function that mails and
stores, and it does nothing while CALL_SHEET_ENABLED is off.

A phone is shown only when all four hold: the lead came from an imported
licence file, its US state is on record, the account owner cleared that state
in CALL_SHEET_STATES_CLEARED, and the number is US-shaped. Nothing here checks
a Do Not Call list or the phone type; the mail says so.
"""
from __future__ import annotations

import html as html_lib
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import (
    CallSheetItem,
    CallSheetRun,
    Lead,
    LeadStatus,
    Product,
    Strategy,
    SuppressionEntry,
    User,
)
from app.services import (
    business_dataset,
    call_script,
    do_not_call,
    domain_lookup,
    email_sender,
    lead_status,
    lead_timezone,
    person_names,
    sender_identity,
)

logger = get_logger("services.call_sheet")

#: Builder's constants, not founder decisions (the spec says so).
MAX_LEADS_PER_SHEET = 50
MAX_RECIPIENTS = 10
NEAR_MISS_SPAN = 10
MAX_PRINTED_CHARS = 200
#: Most never-listed leads one run reads and screens. Suppression is asked per
#: lead (two or three queries each), so the run's work is bounded by this, not
#: by how many leads the account has above the bar.
CANDIDATE_CAP = 200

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

def _call_only():
    """A lead the find-emails stage kept for calling: flagged, no email, and
    the `call_only` hold (docs/features/call-only-leads.md). The same three
    facts as `lead_status.is_call_only`, in SQL so the row limits count only
    leads the sheet may list. A flagged lead held for any other reason, or
    one that has an address, is not selected."""
    return and_(
        Lead.status == LeadStatus.FLAGGED,
        or_(Lead.email.is_(None), Lead.email == ""),
        Lead.enrichment_json[lead_status.STATUS_HOLD].as_string() == lead_status.CALL_ONLY,
    )


def _candidates(owner_id: uuid.UUID):
    """Verified leads and call-only leads of ONE account that have a phone
    (R-C4: the owner filter is part of the query, never a later check)."""
    return (
        select(Lead)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == owner_id,
               or_(Lead.status == LeadStatus.VERIFIED, _call_only()),
               Lead.phone.isnot(None), Lead.phone != "")
    )


def _above(owner_id: uuid.UUID, threshold: int):
    return (_candidates(owner_id)
            .where(Lead.ai_booking_likelihood > threshold)
            .order_by(Lead.ai_booking_likelihood.desc(), Lead.created_at, Lead.id))


def _not_suppressed(db: Session, leads: Sequence[Lead]) -> list[Lead]:
    """`leads` without the suppressed ones. Suppression is read now, at call
    time, for every identifier the lead has.

    The phone is asked twice. First in one query for every lead, under every
    form `do_not_call.phone_forms` gives: a "do not call" number is one number
    with or without the US country code or an extension, and `is_suppressed`
    alone compares the digits as written. Then `is_suppressed`, which also
    reads the email, the LinkedIn profile and rows stored in an old format."""
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415

    forms = {lead.id: set(do_not_call.phone_forms(lead.phone)) for lead in leads}
    wanted = sorted(set().union(*forms.values())) if forms else []
    listed: set[str] = set()
    for start in range(0, len(wanted), 500):
        listed.update(db.execute(
            select(SuppressionEntry.phone)
            .where(SuppressionEntry.phone.in_(wanted[start:start + 500]))).scalars())
    return [
        lead for lead in leads
        if (lead.phone or "").strip()
        and not forms[lead.id] & listed
        and not is_suppressed(db, email=lead.email, phone=lead.phone,
                              linkedin=lead.linkedin_url)
    ]


def select_leads(db: Session, owner_id: uuid.UUID, threshold: int) -> list[Lead]:
    """This account's verified leads scored strictly above `threshold`, best
    first, suppressed leads left out. No limit and no memory of what was
    listed before: the daily run uses `sheet_candidates`, which has both."""
    return _not_suppressed(db, db.execute(_above(owner_id, threshold)).scalars().all())


def sheet_candidates(db: Session, owner_id: uuid.UUID, threshold: int,
                     cleared: frozenset[str], cap: int | None = None,
                     ) -> tuple[list[Lead], dict[uuid.UUID, CallSheetItem], bool]:
    """(leads the next sheet may list, the item row of each lead listed
    before, whether more never-listed leads exist than were read).

    A lead whose phone was already shown is never read again: the exclusion is
    part of the query, so a year of listed leads costs a run nothing. A lead
    listed with its phone hidden is read back only to see whether its phone
    may be shown now; that check makes no query. At most `cap` never-listed
    leads are read, best first, and only what is left is screened for
    suppression."""
    cap = CANDIDATE_CAP if cap is None else max(0, cap)
    listed_before = select(CallSheetItem.lead_id).where(CallSheetItem.owner_id == owner_id)
    unlisted = db.execute(
        _above(owner_id, threshold).where(Lead.id.notin_(listed_before)).limit(cap + 1)
    ).scalars().all()
    capped = len(unlisted) > cap
    hidden = db.execute(
        _above(owner_id, threshold)
        .join(CallSheetItem, and_(CallSheetItem.lead_id == Lead.id,
                                  CallSheetItem.owner_id == owner_id))
        .where(CallSheetItem.phone_shown.is_(False))
        .add_columns(CallSheetItem)
    ).all()
    items = {lead.id: item for lead, item in hidden
             if phone_for(lead, cleared)[0] is not None}
    resend = [lead for lead, _ in hidden if lead.id in items][:MAX_LEADS_PER_SHEET]
    items = {lead.id: items[lead.id] for lead in resend}
    return _not_suppressed(db, [*resend, *unlisted[:cap]]), items, capped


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


#: Ten digits, or eleven starting with 1, in the North American shape: the
#: area code and the exchange never start with 0 or 1. ASCII digits only. A
#: shape check, not a check that the number is in service.
_US_NUMBER = re.compile(r"1?[2-9][0-9]{2}[2-9][0-9]{6}")


def phone_for(lead: Lead, cleared: frozenset[str]) -> tuple[str | None, str]:
    """(phone, "") when it may be shown, else (None, why it is hidden)."""
    state = lead_state(lead)
    if state is None:
        return None, HIDDEN_STATE_UNKNOWN
    if state not in cleared:
        return None, HIDDEN_NOT_CLEARED
    if not _US_NUMBER.fullmatch(re.sub(r"[^0-9]", "", lead.phone or "")):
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


#: First words of a name field that are not a given name.
_NOT_A_GIVEN_NAME = frozenset({
    "none", "unknown", "null", "na", "not", "no", "test", "the", "mr", "mrs", "ms", "miss",
    "dr", "sir", "attn", "owner", "manager", "office", "admin", "contact"})


def greeting_name(full_name: str | None) -> str:
    """The first name the caller may greet by, or "" for the plain greeting.

    Stricter than `person_names.greeting_name`, because a person reads this
    aloud to a stranger: a name still holding a comma ("Rivers, Dana") has an
    order nobody settled, and the first word must look like a given name --
    letters only, written "Dana" or "Mary-Ann", at least two letters, and not
    a placeholder or a form of address. A name the licence file wrote family
    name first with no comma cannot be told apart and is still greeted."""
    name = " ".join((full_name or "").split())
    if "," in name:
        return ""
    first = person_names.greeting_name(name)
    parts = re.split(r"[-']", first)
    looks_given = len(first) >= 2 and all(
        part.isalpha() and part[:1].isupper() and (part[1:].islower() or len(part) == 1)
        for part in parts) and len(parts[0]) >= 2
    if not looks_given or first.lower() in _NOT_A_GIVEN_NAME:
        return ""
    return first


def _same_words(one: str, other: str) -> bool:
    return " ".join(one.split()).casefold() == " ".join(other.split()).casefold()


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
                first_name=greeting_name(lead.full_name),
                # a dataset lead with no business name carries the person's
                # name in `company`; that is not a company to ask for
                lead_company="" if _same_words(company, name) else company,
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


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def render(entries: Sequence[SheetEntry], *, run_date: date, threshold: int, near_misses: int,
           held_over: int = 0, scoring_on: bool = True,
           held_over_is_floor: bool = False) -> tuple[str, str, str]:
    """(subject, html, text). Pure. The subject carries the date and a count
    only; the body has no link, no image and nothing that tracks.
    `held_over_is_floor` says the run did not read every waiting lead, so the
    number is printed as "at least"."""
    day = run_date.isoformat()
    total = len(entries)
    if total:
        new = _count(total, "new lead", "new leads")
        subject = f"Vectorae call sheet {day}: {new}"
        head = [f"Call sheet for {day}. {new} scored above {threshold}. "
                "Each lead is listed once."]
        if held_over > 0:
            waiting = _count(held_over, "more lead is", "more leads are")
            head.append(("At least " if held_over_is_floor else "")
                        + f"{waiting} waiting and will be listed tomorrow.")
        elif held_over_is_floor:
            head.append("More leads are waiting and will be listed tomorrow.")
    else:
        subject = f"Vectorae call sheet {day}: no new leads"
        head = [f"No new leads above {threshold} today.",
                f"{_count(near_misses, 'verified lead', 'verified leads')} scored from "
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


# -- delivery -----------------------------------------------------------------

RUN_CLAIMED, RUN_SENT, RUN_EMPTY, RUN_FAILED = "claimed", "sent", "empty", "failed"


def partition(leads: Sequence[Lead], items_by_lead: Mapping[uuid.UUID, Any],
              cleared: frozenset[str], limit: int = MAX_LEADS_PER_SHEET,
              ) -> tuple[list[Lead], list[Lead], int]:
    """(new, resend, held_over). Pure.

    NEW is a lead never listed. RESEND is a lead listed with its phone hidden
    whose phone may be shown now. Every other lead was listed and is skipped.
    Re-sends come first; the total is cut to `limit` and the rest is counted
    as held over (they qualify again on the next date)."""
    new: list[Lead] = []
    resend: list[Lead] = []
    for lead in leads:
        item = items_by_lead.get(lead.id)
        if item is None:
            new.append(lead)
        elif not item.phone_shown and phone_for(lead, cleared)[0] is not None:
            resend.append(lead)
    limit = max(0, limit)
    total = len(new) + len(resend)
    resend = resend[:limit]
    new = new[:limit - len(resend)]
    return new, resend, total - len(new) - len(resend)


def _owner(db: Session) -> tuple[User | None, str]:
    """(the account whose leads are listed, "") or (None, why there is none)."""
    wanted = (settings.call_sheet_owner_email or "").strip().lower()
    if not wanted:
        return None, "no_owner"
    owner = db.execute(
        select(User).where(func.lower(User.email) == wanted)
    ).scalars().first()
    if owner is None:
        return None, "owner_not_found"
    if owner.is_suspended:
        return None, "owner_suspended"
    return owner, ""


def _flag_interrupted_runs(db: Session, owner_id: uuid.UUID, today: date) -> None:
    """A run of an earlier date still at `claimed` was killed part-way (the
    worker has been killed for memory before). Nothing else would ever say
    so: mark it failed and log an error for each."""
    stale = db.execute(
        select(CallSheetRun).where(CallSheetRun.owner_id == owner_id,
                                   CallSheetRun.status == RUN_CLAIMED,
                                   CallSheetRun.run_date < today)).scalars().all()
    for row in stale:
        row.status = RUN_FAILED
        row.finished_at = datetime.now(timezone.utc)
        row.result_json = {"stage": "interrupted"}
        logger.error("call_sheet_run_interrupted", run_id=str(row.id),
                     run_date=row.run_date.isoformat())
    if stale:
        db.commit()


def _fail_run(db: Session, run_id: uuid.UUID, stage: str, exc: BaseException) -> None:
    """Close a claimed run that raised before any mail went out, so the row
    does not sit at `claimed` for good. The class only: exception text can
    quote a row."""
    logger.error("call_sheet_run_failed", run_id=str(run_id), stage=stage,
                 error_class=type(exc).__name__)
    try:
        db.rollback()
        run = db.get(CallSheetRun, run_id)
        if run is not None:
            run.status = RUN_FAILED
            run.finished_at = datetime.now(timezone.utc)
            run.result_json = {"stage": stage, "error_class": type(exc).__name__}
            db.commit()
    except Exception as closing:  # noqa: BLE001 -- the first error is the one to raise
        logger.error("call_sheet_run_not_closed", run_id=str(run_id),
                     error_class=type(closing).__name__)


def send_daily(db: Session, today: date, *,
               send: Callable[..., str] | None = None) -> dict:
    """Mail today's call sheet to every configured recipient, at most once per
    account per date, and remember which leads were listed.

    Returns `{"skipped": <reason>}` when nothing was done, else the counts
    that are also stored on the run row. `send` is `email_sender.send_email`
    unless a caller passes its own (tests do)."""
    if not settings.call_sheet_enabled:
        return {"skipped": "disabled"}
    targets, dropped = recipients(settings.call_sheet_recipients)
    if not targets:
        logger.warning("call_sheet_skipped", reason="no_recipients", dropped=dropped)
        return {"skipped": "no_recipients"}
    owner, reason = _owner(db)
    if owner is None:
        logger.warning("call_sheet_skipped", reason=reason)
        return {"skipped": reason}
    owner_id = owner.id
    _flag_interrupted_runs(db, owner_id, today)

    # The claim. This committed row is the only lock: no row lock is held
    # while mail is sent, and a second run on this date fails the insert.
    run = CallSheetRun(owner_id=owner_id, run_date=today, status=RUN_CLAIMED)
    db.add(run)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        logger.info("call_sheet_skipped", reason="already_run")
        return {"skipped": "already_run"}
    run_id = run.id

    from app.services import system_settings  # noqa: PLC0415

    try:
        scoring_on = bool(system_settings.get(db, "lead_scoring_enabled"))
        bar = threshold(settings.call_sheet_score_threshold)
        cleared = cleared_states(settings.call_sheet_states_cleared)
        leads, items, capped = sheet_candidates(db, owner_id, bar, cleared)
        new, resend, held_over = partition(leads, items, cleared)
        entries = build_entries(db, [*resend, *new], cleared)
        near = near_miss_count(db, owner_id, bar)
        subject, html, text = render(entries, run_date=today, threshold=bar,
                                     near_misses=near, held_over=held_over,
                                     scoring_on=scoring_on, held_over_is_floor=capped)
    except Exception as exc:
        # Nothing was mailed. Without this the row stays `claimed` and the
        # date is lost with no status that says why.
        _fail_run(db, run_id, "build", exc)
        raise

    deliver = send or email_sender.send_email
    sent = failed = 0
    out_of_time: SoftTimeLimitExceeded | None = None
    for target in targets:
        try:
            deliver(to=target, subject=subject, html=html, text=text)
            sent += 1
        except SoftTimeLimitExceeded as exc:
            # The task is out of time: stop sending, store what went out,
            # then raise it again below. It is not one recipient's refusal.
            out_of_time = exc
            failed = len(targets) - sent
            break
        except Exception as exc:  # noqa: BLE001 -- one refusal must not stop the rest
            failed += 1
            # The class only: the exception text can quote the address.
            logger.warning("call_sheet_send_failed", run_id=str(run_id),
                           error_class=type(exc).__name__)

    shown = sum(1 for entry in entries if entry.phone is not None)
    if sent:
        # Written only after a mail went out: when every send failed, no lead
        # is marked as listed, so the same leads are chosen on the next date.
        phone_by_lead = {entry.lead_id: entry.phone for entry in entries}
        for lead in new:
            has_phone = phone_by_lead.get(lead.id) is not None
            db.add(CallSheetItem(owner_id=owner_id, lead_id=lead.id, first_sent_on=today,
                                 phone_shown=has_phone,
                                 phone_shown_on=today if has_phone else None))
        for lead in resend:
            items[lead.id].phone_shown = True
            items[lead.id].phone_shown_on = today

    result = {
        "recipients": len(targets), "dropped_recipients": dropped,
        "sent": sent, "failed": failed,
        "leads_new": len(new), "leads_resent": len(resend),
        "phones_shown": shown, "phones_hidden": len(entries) - shown,
        "near_misses": near, "held_over": held_over, "scoring_on": scoring_on,
    }
    status = RUN_FAILED if not sent else (RUN_SENT if entries else RUN_EMPTY)
    run.status = status
    run.finished_at = datetime.now(timezone.utc)
    run.result_json = dict(result)
    db.commit()
    logger.info("call_sheet_run_finished", run_id=str(run_id), status=status,
                sent=sent, failed=failed, leads_new=len(new), leads_resent=len(resend),
                phones_shown=shown, phones_hidden=len(entries) - shown,
                near_misses=near, held_over=held_over, scoring_on=scoring_on)
    if out_of_time is not None:
        logger.error("call_sheet_run_out_of_time", run_id=str(run_id), sent=sent,
                     not_sent=failed)
        raise out_of_time
    return result
