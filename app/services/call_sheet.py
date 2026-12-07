"""The call sheet: which leads a person may phone today, and what to say.

Everything above the "delivery" section chooses, screens and renders: it sends
nothing, writes nothing and reads no clock (docs/features/daily-call-sheet.md). The
boundary that matters: a phone that must stay hidden is removed BEFORE
rendering -- `SheetEntry.phone` is None -- so no template, however it is
changed later, can print it. `send_daily` is the one function that mails and
stores, and it does nothing while CALL_SHEET_ENABLED is off.

Which leads are listed is decided by the CALL SCORE (app/services/call_score.py),
worked out here each time from the record; `ai_booking_likelihood` is not
read. A lead is listed when its call score is at or above the bar.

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
from zoneinfo import ZoneInfo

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
    call_score,
    call_script,
    do_not_call,
    domain_lookup,
    email_sender,
    guardrails,
    lead_status,
    lead_timezone,
    person_names,
    sender_identity,
)

from app.services.icp_extraction import stored_icp

logger = get_logger("services.call_sheet")

#: Builder's constants, not founder decisions (the spec says so).
MAX_LEADS_PER_SHEET = 50
MAX_RECIPIENTS = 10
NEAR_MISS_SPAN = 10
MAX_PRINTED_CHARS = 200
#: Most never-listed leads one run reads and screens. Suppression is asked per
#: lead (two or three queries each), so the run's work is bounded by this, not
#: by how many leads the account has at or above the bar.
CANDIDATE_CAP = 200
#: Most never-listed leads one run reads and scores. The call score is worked
#: out from the record, not stored, so it cannot be filtered in the query:
#: this bounds the read instead. Half is spent on the newest leads, on every
#: run; the rest goes on from where the last run stopped (`scan`).
SCAN_CAP = 2000
#: The key in a run row's `result_json` for where its read stopped.
SCAN_RESUME = "scan_resume"
_SCAN_PAGE = 200

HIDDEN_NOT_CLEARED = "Phone hidden: calling in this state is not cleared yet."
HIDDEN_STATE_UNKNOWN = "Phone hidden: this lead's state is not on record."
HIDDEN_NOT_US_NUMBER = "Phone hidden: the number on record is not a US number."
HIDDEN_OPEN_PLACE = ("Phone hidden: this number comes from an open place listing and is not "
                     "cleared for any call.")
#: Record-key prefixes scripts/open_places_to_vectorae.py writes (its
#: KEY_PREFIX values; tests/test_open_places_hardening.py holds the two
#: together). A phone from one of those files is a published listing phone of
#: unknown line type and is NEVER shown here, whatever state is cleared
#: (GAP-CALL-01).
OPEN_PLACE_KEY_PREFIXES = ("atp:", "osm:", "overture:")

UNREAD_LINE = ("Not every lead was read today. The rest are read on the next runs, "
               "and any that reach the bar are listed then.")

FOOTER: tuple[str, ...] = (
    "These numbers have not been checked against any Do Not Call list or for phone type "
    "(mobile or landline).",
    "A shown phone means only that calling in that state was switched on by the account owner.",
    "A lead listed with a hidden phone is listed one more time when its state is cleared.",
    "This is an internal message. It was not sent to any lead. Do not forward it. "
    "Delete it when you have finished with it.",
)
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
    score: int                   # the call score (call_score.py), 0-100
    phone: str | None            # None = hidden; a hidden phone is NOT in the object
    hidden_reason: str           # "" or one of the HIDDEN_ constants
    call_window: str
    script: call_script.Script
    #: One line per part of the call score, saying whether it is on record
    #: or a floor. Empty for an entry built by hand.
    score_parts: tuple[str, ...] = ()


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


DEFAULT_THRESHOLD = 77


def threshold(value: object) -> int:
    """CALL_SHEET_SCORE_THRESHOLD as a whole number from 0 to 100, else 77.

    A value outside that range is a mistake, not a wish: "-5" used to become
    0, which lists every lead the account has. It gives the default and a
    warning instead. 0 itself stays allowed; it has to be typed on purpose."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        logger.warning("call_sheet_threshold_unusable", fallback=DEFAULT_THRESHOLD)
        return DEFAULT_THRESHOLD
    return value


# -- when it is due -----------------------------------------------------------

DEFAULT_HOUR_LOCAL = 8
DEFAULT_TIMEZONE = "America/New_York"


def local_hour(value: object) -> int:
    """CALL_SHEET_HOUR_LOCAL as a whole hour from 0 to 23, else 8."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 23:
        return DEFAULT_HOUR_LOCAL
    return value


def zone(name: object) -> ZoneInfo:
    """CALL_SHEET_TIMEZONE as a time zone. A blank or unknown name gives New
    York instead of stopping the job."""
    text = name.strip() if isinstance(name, str) else ""
    if text:
        try:
            return ZoneInfo(text)
        except Exception:  # noqa: BLE001 -- unknown key, bad path, missing zone data
            logger.warning("call_sheet_timezone_unusable", fallback=DEFAULT_TIMEZONE)
    return ZoneInfo(DEFAULT_TIMEZONE)


def due_date(now: datetime, hour: object, zone_name: object) -> date | None:
    """The local date whose sheet is due at `now`, or None when it is not the
    hour. Pure: `now` is passed in and must carry a zone.

    Due means the local clock reads the wanted hour, so the same local hour
    is kept through daylight saving. On the day an hour is skipped (2 a.m.
    when the clocks go forward) the next hour is used, so the day still gets
    a sheet. On the day an hour repeats, both are due for the SAME date; the
    run row lets only the first one send."""
    if now.tzinfo is None:
        raise ValueError("due_date needs a time with a zone")
    tz = zone(zone_name)
    local = now.astimezone(tz)
    # A wall-clock hour that does not exist comes back one hour later after
    # the round trip through UTC.
    wanted = (datetime(local.year, local.month, local.day, local_hour(hour), tzinfo=tz)
              .astimezone(timezone.utc).astimezone(tz))
    if local.hour == wanted.hour and local.date() == wanted.date():
        return local.date()
    return None


def late_date(now: datetime, hour: object, zone_name: object) -> tuple[date, int] | None:
    """(the local date, whole hours late) when the wanted hour of that local
    date has already passed at `now`, else None. Pure.

    The task asks this only when `due_date` said no: a start that was held up
    (worker down, queue behind) past the wanted hour still sends that date's
    sheet, once -- the run row refuses every later start of the same date.
    Before the wanted hour it is None, so nothing is sent early. The hours are
    counted on the real clock, so they stay right on a changeover day."""
    if now.tzinfo is None:
        raise ValueError("late_date needs a time with a zone")
    tz = zone(zone_name)
    local = now.astimezone(tz)
    wanted = (datetime(local.year, local.month, local.day, local_hour(hour), tzinfo=tz)
              .astimezone(timezone.utc))
    behind = now.astimezone(timezone.utc) - wanted
    if behind.total_seconds() < 3600:
        return None
    return local.date(), int(behind.total_seconds() // 3600)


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


def _icps(db: Session, owner_id: uuid.UUID) -> dict[uuid.UUID, dict]:
    """The stored search criteria of each of this account's strategies. Two
    columns only: a strategy row carries a long document."""
    rows = db.execute(
        select(Strategy.id, Strategy.pattern_inputs_json)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == owner_id)).all()
    return {row.id: stored_icp(row) for row in rows}


def out_of_reach(db: Session, owner_id: uuid.UUID, bar: int) -> int:
    """How many of this account's strategies have a lead waiting and can
    never put one on the sheet: their stored criteria name no industry and no
    keyword, so the industry part is always a floor and the best score is
    `call_score.BEST_WITHOUT_INDUSTRY`, under `bar`. 0 when the bar is within
    reach. One query of strategy ids; the score itself is not changed."""
    if bar <= call_score.BEST_WITHOUT_INDUSTRY:
        return 0
    listed_before = select(CallSheetItem.lead_id).where(CallSheetItem.owner_id == owner_id)
    waiting = {row[0] for row in db.execute(
        _candidates(owner_id).where(Lead.id.notin_(listed_before))
        .with_only_columns(Lead.strategy_id).distinct())}
    if not waiting:
        return 0
    icps = _icps(db, owner_id)
    return sum(1 for strategy_id in waiting
               if not (icps.get(strategy_id) or {}).get("industries")
               and not (icps.get(strategy_id) or {}).get("keywords"))


def score_of(lead: Lead, icp: dict | None) -> call_score.CallScore:
    """The lead's call score. Reads the record only; writes nothing."""
    return call_score.score(lead, icp, state=lead_state(lead),
                            us_number=is_us_number(lead.phone))


def _age(lead: Lead) -> datetime:
    """`created_at` as a time every other one can be compared with: a row
    read back by SQLite has no zone, one read by PostgreSQL has."""
    when = lead.created_at
    if when is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _rank(scored: list[tuple[int, Any, uuid.UUID]]) -> list[uuid.UUID]:
    """Lead ids, best first: score, then the older lead, then the id."""
    return [lead_id for _, _, lead_id in
            sorted(scored, key=lambda row: (-row[0], row[1], row[2].int))]


def _scored(db: Session, query, icps: Mapping[uuid.UUID, dict], bar: int,
            most: int | None = None, seen: set[uuid.UUID] | None = None,
            ) -> tuple[list[tuple[int, Any, uuid.UUID]], int, int, Lead | None]:
    """(leads of `query` at or above `bar` as (score, created_at, id), how
    many scored in the NEAR_MISS_SPAN points under it, how many were read,
    the last lead scored).

    `query` must be ordered. It is read a page at a time with LIMIT and
    OFFSET -- plain SQL, the same on SQLite and PostgreSQL -- and only three
    values per lead are kept, so memory is one page of leads. At most `most`
    leads are scored; a row read past that only shows there are more. A lead
    is counted once even if a row added meanwhile moves it to the next page;
    a lead in `seen` (scored by an earlier read of the same run) is passed
    over and not counted."""
    passed: list[tuple[int, Any, uuid.UUID]] = []
    seen = set() if seen is None else seen
    last: Lead | None = None
    near = read = offset = 0
    while most is None or read <= most:
        page = db.execute(query.limit(_SCAN_PAGE).offset(offset)).scalars().all()
        offset += len(page)
        for lead in page:
            if lead.id in seen:
                continue
            read += 1
            if most is not None and read > most:
                break
            seen.add(lead.id)
            last = lead
            total = score_of(lead, icps.get(lead.strategy_id)).total
            if total >= bar:
                passed.append((total, _age(lead), lead.id))
            elif total >= bar - NEAR_MISS_SPAN:
                near += 1
        if len(page) < _SCAN_PAGE:
            break
    return passed, near, read, last


def _load(db: Session, owner_id: uuid.UUID, lead_ids: Sequence[uuid.UUID]) -> list[Lead]:
    """The leads with these ids, in the order given, read through the owner
    filter again (R-C4)."""
    if not lead_ids:
        return []
    found = {lead.id: lead for lead in db.execute(
        _candidates(owner_id).where(Lead.id.in_(list(lead_ids)))).scalars()}
    return [found[lead_id] for lead_id in lead_ids if lead_id in found]


def _excluded(db: Session, owner_id: uuid.UUID, lead: Lead, forms: set[str]) -> bool:
    """Is this lead on the account's own exclusion list (guardrails)? Asked
    with the lead's identifiers as stored and, because that list compares a
    phone digit for digit, once more for each other spelling of its number."""
    if guardrails.exclusion_for_lead(db, lead, user_id=owner_id) is not None:
        return True
    return any(guardrails.find_match(db, owner_id, phone=form) is not None
               for form in sorted(forms))


def _not_suppressed(db: Session, leads: Sequence[Lead],
                    owner_id: uuid.UUID | None = None) -> list[Lead]:
    """`leads` without the suppressed and the excluded ones. Both lists are
    read now, at call time, for every identifier the lead has.

    The phone is asked twice. First in one query for every lead, under every
    form `do_not_call.phone_forms` gives: a "do not call" number is one number
    with or without the US country code or an extension, and `is_suppressed`
    alone compares the digits as written. Then `is_suppressed`, which also
    reads the email, the LinkedIn profile and rows stored in an old format.

    Last, when the exclusion list is switched on for the deployment, the
    account's own list (`owner_id`'s rows only, R-C4): the find-emails stage
    reads it once, and a lead can be excluded after that. Any reason keeps a
    lead off the sheet -- a customer or a competitor is not cold-called
    either. A database error is raised, so the run fails with nothing mailed."""
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415

    forms = {lead.id: set(do_not_call.phone_forms(lead.phone)) for lead in leads}
    wanted = sorted(set().union(*forms.values())) if forms else []
    listed: set[str] = set()
    for start in range(0, len(wanted), 500):
        listed.update(db.execute(
            select(SuppressionEntry.phone)
            .where(SuppressionEntry.phone.in_(wanted[start:start + 500]))).scalars())
    kept = [
        lead for lead in leads
        if (lead.phone or "").strip()
        and not forms[lead.id] & listed
        and not is_suppressed(db, email=lead.email, phone=lead.phone,
                              linkedin=lead.linkedin_url)
    ]
    if owner_id is None or not kept or not guardrails.enabled(db):
        return kept
    return [lead for lead in kept if not _excluded(db, owner_id, lead, forms[lead.id])]


def select_leads(db: Session, owner_id: uuid.UUID, threshold: int) -> list[Lead]:
    """This account's candidate leads whose call score is at or above
    `threshold`, best first, suppressed leads left out. No limit and no
    memory of what was listed before: the daily run uses `scan`, which has
    both."""
    passed, _, _, _ = _scored(db, _candidates(owner_id).order_by(Lead.created_at.desc(), Lead.id),
                              _icps(db, owner_id), threshold)
    return _not_suppressed(db, _load(db, owner_id, _rank(passed)), owner_id)


@dataclass(frozen=True)
class Scan:
    """What one run read: the leads the next sheet may list, the item row of
    each lead listed before, whether more never-listed leads exist than were
    read or screened, how many never-listed leads scored just under the bar,
    whether the read stopped before the oldest lead (`unread`), and where the
    next run goes on from (`resume`, None = from the newest lead)."""

    leads: list[Lead]
    items: dict[uuid.UUID, CallSheetItem]
    capped: bool
    near_misses: int
    unread: bool = False
    resume: dict | None = None
    #: More leads passed the bar than one run screens: those are known to
    #: qualify, so the mail may say they will be listed.
    over_cap: bool = False


def _stopped_at(lead: Lead | None) -> dict | None:
    """Where a read stopped, as stored on the run row: a time and an id,
    nothing about the lead."""
    if lead is None or lead.created_at is None:
        return None
    return {"created_at": lead.created_at.isoformat(), "id": str(lead.id)}


def _older_than(place: object):
    """The SQL condition "comes after `place` in the scan order" (newest
    first, then id), or None when `place` is not one `_stopped_at` wrote."""
    try:
        at = datetime.fromisoformat(place["created_at"])  # type: ignore[index]
        lead_id = uuid.UUID(place["id"])  # type: ignore[index]
    except (KeyError, TypeError, ValueError):
        return None
    return or_(Lead.created_at < at, and_(Lead.created_at == at, Lead.id > lead_id))


def last_resume(db: Session, owner_id: uuid.UUID) -> dict | None:
    """Where this account's last run that mailed a sheet stopped reading. A
    run that failed, or is still claimed, does not move the place: the leads
    it read were shown to nobody."""
    stored = db.execute(
        select(CallSheetRun.result_json)
        .where(CallSheetRun.owner_id == owner_id,
               CallSheetRun.status.in_((RUN_SENT, RUN_EMPTY)))
        .order_by(CallSheetRun.run_date.desc()).limit(1)).scalar_one_or_none()
    place = stored.get(SCAN_RESUME) if isinstance(stored, dict) else None
    return place if _older_than(place) is not None else None


def scan(db: Session, owner_id: uuid.UUID, threshold: int, cleared: frozenset[str],
         cap: int | None = None, scan_cap: int | None = None,
         resume: dict | None = None) -> Scan:
    """Read, score and screen this account's leads for the next sheet.

    A lead whose phone was already shown is never read again: the exclusion is
    part of the query. A lead listed with its phone hidden is read back only
    to see whether its phone may be shown now. The call score is not stored,
    so never-listed leads are scored here, at most `scan_cap` of them, a page
    of 200 at a time, in two reads:

    1. the newest, half of `scan_cap`, on every run: a new lead is scored on
       the first run after it arrives;
    2. the rest, going on from `resume` -- where the last run stopped -- or,
       with no `resume`, from the end of read 1.

    A lead under the bar leaves no row, so without read 2 the same newest
    leads would fill every run and an older lead would never be scored. When
    read 2 stops at the cap, `Scan.resume` is where; when it reaches the
    oldest lead it is None, and the next run starts again below the newest.
    An account with no more than `scan_cap` waiting leads has all of them
    scored on every run. Of the leads at or above the bar at most `cap`, best
    first, are loaded and screened for suppression and exclusion."""
    cap = CANDIDATE_CAP if cap is None else max(0, cap)
    scan_cap = SCAN_CAP if scan_cap is None else max(0, scan_cap)
    icps = _icps(db, owner_id)
    listed_before = select(CallSheetItem.lead_id).where(CallSheetItem.owner_id == owner_id)
    waiting = (_candidates(owner_id).where(Lead.id.notin_(listed_before))
               .order_by(Lead.created_at.desc(), Lead.id))
    seen: set[uuid.UUID] = set()
    newest = scan_cap // 2
    passed, near, read, last = _scored(db, waiting, icps, threshold, most=newest, seen=seen)
    unread = False
    next_place: dict | None = None
    if read > newest:
        after = _older_than(resume)
        if after is None:
            after = _older_than(_stopped_at(last))
        rest = waiting if after is None else waiting.where(after)
        more, near_more, read_more, last_more = _scored(
            db, rest, icps, threshold, most=scan_cap - newest, seen=seen)
        passed += more
        near += near_more
        unread = read_more > scan_cap - newest
        next_place = _stopped_at(last_more) if unread else None
    capped = unread or len(passed) > cap
    unlisted = _load(db, owner_id, _rank(passed)[:cap])

    hidden = db.execute(
        _candidates(owner_id)
        .join(CallSheetItem, and_(CallSheetItem.lead_id == Lead.id,
                                  CallSheetItem.owner_id == owner_id))
        .where(CallSheetItem.phone_shown.is_(False))
        .add_columns(CallSheetItem)
    ).all()
    showable = [(score_of(lead, icps.get(lead.strategy_id)).total, lead, item)
                for lead, item in hidden if phone_for(lead, cleared)[0] is not None]
    showable = sorted((row for row in showable if row[0] >= threshold),
                      key=lambda row: (-row[0], _age(row[1]), row[1].id.int))
    showable = showable[:MAX_LEADS_PER_SHEET]
    items = {lead.id: item for _, lead, item in showable}
    resend = [lead for _, lead, _ in showable]
    return Scan(leads=_not_suppressed(db, [*resend, *unlisted], owner_id), items=items,
                capped=capped, near_misses=near, unread=unread, resume=next_place,
                over_cap=len(passed) > cap)


def sheet_candidates(db: Session, owner_id: uuid.UUID, threshold: int,
                     cleared: frozenset[str], cap: int | None = None,
                     ) -> tuple[list[Lead], dict[uuid.UUID, CallSheetItem], bool]:
    """`scan` as (leads, items, capped)."""
    found = scan(db, owner_id, threshold, cleared, cap)
    return found.leads, found.items, found.capped


def near_miss_count(db: Session, owner_id: uuid.UUID, threshold: int) -> int:
    """How many of this account's never-listed candidate leads have a call
    score in the ten points under the bar. A count only: no name, no
    suppression pass."""
    return scan(db, owner_id, threshold, frozenset(), cap=0).near_misses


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

#: Area codes of the +1 plan that are NOT in the United States or its
#: territories, plus two kinds that are no business line to call: Canada's
#: non-geographic codes and premium rate (900). A number with one of these
#: has the US shape and is not a US number, so it is never shown and gets no
#: phone points. Puerto Rico, the US Virgin Islands, Guam, the Northern
#: Marianas and American Samoa are US territories and are NOT listed.
#:
#: Written from the builder's knowledge of the plan in 2026 and NOT checked
#: against the numbering administrator's published list: a code assigned to
#: Canada or the Caribbean and missing here is still treated as a US number.
#: It is a deny list on purpose -- a list of US codes with one missing would
#: hide a real business's phone and say nothing.
NOT_US_AREA_CODES = frozenset({
    # Canada
    "204", "226", "236", "249", "250", "257", "263", "289", "306", "343", "354", "365",
    "367", "368", "382", "387", "403", "416", "418", "428", "431", "437", "438", "450",
    "460", "468", "474", "506", "514", "519", "548", "579", "581", "584", "587", "604",
    "613", "639", "647", "672", "683", "705", "709", "742", "753", "778", "780", "782",
    "807", "819", "825", "867", "873", "879", "902", "905", "942",
    # Canada, non-geographic
    "600", "622", "633", "644", "655", "677", "688",
    # Caribbean and Atlantic countries in the +1 plan
    "242", "246", "264", "268", "284", "345", "441", "473", "649", "658", "664", "721",
    "758", "767", "784", "809", "829", "849", "868", "869", "876",
    # premium rate
    "900",
})


def is_us_number(phone: str | None) -> bool:
    """Whether `phone` has the North American shape AND an area code that is
    not known to be outside the US (`NOT_US_AREA_CODES`). It does not show
    the number is in service, or that it belongs to the lead's state: a
    number keeps its area code when its owner moves."""
    digits = re.sub(r"[^0-9]", "", phone or "")
    if not _US_NUMBER.fullmatch(digits):
        return False
    return digits[-10:-7] not in NOT_US_AREA_CODES


def phone_for(lead: Lead, cleared: frozenset[str]) -> tuple[str | None, str]:
    """(phone, "") when it may be shown, else (None, why it is hidden)."""
    key = _raw(lead).get("external_key")
    if isinstance(key, str) and key.lower().startswith(OPEN_PLACE_KEY_PREFIXES):
        return None, HIDDEN_OPEN_PLACE
    state = lead_state(lead)
    if state is None:
        return None, HIDDEN_STATE_UNKNOWN
    if state not in cleared:
        return None, HIDDEN_NOT_CLEARED
    if not is_us_number(lead.phone):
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
    `select_leads` or `scan`, which is what scopes them to one account."""
    strategy_ids = {lead.strategy_id for lead in leads}
    strategies = {
        s.id: s for s in db.execute(
            select(Strategy).where(Strategy.id.in_(strategy_ids))).scalars()
    } if strategy_ids else {}
    sellers: dict[uuid.UUID, sender_identity.SenderIdentity] = {}
    icps = {key: stored_icp(value) for key, value in strategies.items()}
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
        scored = score_of(lead, icps.get(lead.strategy_id))
        entries.append(SheetEntry(
            lead_id=lead.id, display_name=name or company, company=company,
            trade=trade, city=city, state=state,
            score=scored.total, score_parts=scored.labels,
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
        f"Call score: {entry.score}",
        *([f"Score parts: {'; '.join(entry.score_parts)}"] if entry.score_parts else []),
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
           held_over: int = 0, held_over_is_floor: bool = False,
           unread: bool = False, out_of_reach: int = 0) -> tuple[str, str, str]:
    """(subject, html, text). Pure. The subject carries the date and a count
    only; the body has no link, no image and nothing that tracks.
    `held_over_is_floor` says more leads passed the bar than the run
    screened, so the number is printed as "at least". `unread` says the run
    stopped before it had scored every waiting lead: nothing is known about
    the rest, so the mail says only that, and promises no lead."""
    day = run_date.isoformat()
    total = len(entries)
    if total:
        new = _count(total, "new lead", "new leads")
        subject = f"Vectorae call sheet {day}: {new}"
        head = [f"Call sheet for {day}. {new} with a call score of {threshold} or more. "
                "Each lead is listed once."]
        if held_over > 0:
            waiting = _count(held_over, "more lead is", "more leads are")
            head.append(("At least " if held_over_is_floor else "")
                        + f"{waiting} waiting and will be listed tomorrow.")
        elif held_over_is_floor:
            head.append("More leads are waiting and will be listed tomorrow.")
    else:
        subject = f"Vectorae call sheet {day}: no new leads"
        head = [f"No new leads with a call score of {threshold} or more today."]
        if threshold > 0:
            head.append(f"{_count(near_misses, 'lead', 'leads')} scored from "
                        f"{max(0, threshold - NEAR_MISS_SPAN)} to {threshold - 1}.")

    if unread:
        head.append(UNREAD_LINE)
    if out_of_reach > 0:
        which = _count(out_of_reach, "strategy with leads waiting names",
                       "strategies with leads waiting name")
        head.append(f"{which} no industry and no keyword in its search criteria. A lead of "
                    f"such a strategy scores {call_score.BEST_WITHOUT_INDUSTRY} at most, so "
                    f"none can reach {threshold}.")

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
        # Leads are marked as listed BEFORE the mail goes out, so a run killed
        # part-way may have marked leads nobody was mailed about. They are not
        # listed again (a second mail could put one person on two sheets);
        # the count says how many to look for, by `first_sent_on`.
        marked = db.execute(
            select(func.count()).select_from(CallSheetItem).where(
                CallSheetItem.owner_id == owner_id,
                or_(CallSheetItem.first_sent_on == row.run_date,
                    CallSheetItem.phone_shown_on == row.run_date))).scalar_one()
        row.status = RUN_FAILED
        row.finished_at = datetime.now(timezone.utc)
        row.result_json = {"stage": "interrupted", "leads_marked": marked}
        logger.error("call_sheet_run_interrupted", run_id=str(row.id),
                     run_date=row.run_date.isoformat(), leads_marked=marked)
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


@dataclass(frozen=True)
class Sheet:
    """One date's sheet for one account, composed and not yet mailed."""

    subject: str
    html: str
    text: str
    entries: list[SheetEntry]
    new: list[Lead]
    resend: list[Lead]
    items: dict[uuid.UUID, CallSheetItem]
    threshold: int
    cleared: frozenset[str]
    near_misses: int
    held_over: int
    capped: bool
    #: Where the next run's read goes on from (`scan`); None = the newest lead.
    resume: dict | None = None
    #: Strategies with leads waiting that cannot reach the bar (`out_of_reach`).
    out_of_reach: int = 0


def compose(db: Session, owner_id: uuid.UUID, today: date) -> Sheet:
    """Choose, screen and render `today`'s sheet for one account. Reads only:
    no mail, no row. The run and the preview both call this, so the preview
    cannot show a text the run would not mail."""
    bar = threshold(settings.call_sheet_score_threshold)
    cleared = cleared_states(settings.call_sheet_states_cleared)
    found = scan(db, owner_id, bar, cleared, resume=last_resume(db, owner_id))
    new, resend, held_over = partition(found.leads, found.items, cleared)
    entries = build_entries(db, [*resend, *new], cleared)
    stuck = out_of_reach(db, owner_id, bar)
    if stuck:
        # Numbers only.
        logger.warning("call_sheet_strategies_out_of_reach", count=stuck,
                       best=call_score.BEST_WITHOUT_INDUSTRY, threshold=bar)
    subject, html, text = render(entries, run_date=today, threshold=bar,
                                 near_misses=found.near_misses, held_over=held_over,
                                 held_over_is_floor=found.over_cap, unread=found.unread,
                                 out_of_reach=stuck)
    return Sheet(subject=subject, html=html, text=text, entries=entries, new=new,
                 resend=resend, items=found.items, threshold=bar, cleared=cleared,
                 near_misses=found.near_misses, held_over=held_over, capped=found.capped,
                 resume=found.resume, out_of_reach=stuck)


class NotConfigured(Exception):
    """The preview has no account to read. `reason` is one of `_owner`'s."""

    code = "call_sheet_not_configured"
    _MESSAGES = {
        "no_owner": "CALL_SHEET_OWNER_EMAIL is not set, so there is no account whose "
                    "leads the call sheet lists.",
        "owner_not_found": "CALL_SHEET_OWNER_EMAIL does not match any account.",
        "owner_suspended": "The account named by CALL_SHEET_OWNER_EMAIL is suspended.",
    }

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.message = self._MESSAGES.get(reason, self._MESSAGES["no_owner"])


def local_date(now: datetime, zone_name: object) -> date:
    """The date the clock of CALL_SHEET_TIMEZONE shows at `now`. Pure."""
    if now.tzinfo is None:
        raise ValueError("local_date needs a time with a zone")
    return now.astimezone(zone(zone_name)).date()


def preview(db: Session, today: date) -> dict:
    """The sheet a run on `today` would mail, for a person to read first.

    Sends nothing and writes nothing: no run row, no item row, so the date is
    not claimed and no lead is marked as listed. It works with the switch off
    and with no recipient set; it needs only the owner account
    (`NotConfigured` otherwise). The body is lead data, shown phones included:
    return it to an administrator only and never log it."""
    owner, reason = _owner(db)
    if owner is None:
        raise NotConfigured(reason)
    sheet = compose(db, owner.id, today)
    targets, dropped = recipients(settings.call_sheet_recipients)
    already_run = db.execute(
        select(CallSheetRun.id).where(CallSheetRun.owner_id == owner.id,
                                      CallSheetRun.run_date == today)).first() is not None
    shown = sum(1 for entry in sheet.entries if entry.phone is not None)
    return {
        # For the route's audit row; the route removes it from the answer.
        "owner_id": owner.id,
        "run_date": today.isoformat(),
        "subject": sheet.subject, "text": sheet.text, "html": sheet.html,
        "leads_new": len(sheet.new), "leads_resent": len(sheet.resend),
        "phones_shown": shown, "phones_hidden": len(sheet.entries) - shown,
        "near_misses": sheet.near_misses, "held_over": sheet.held_over,
        "held_over_is_floor": sheet.capped,
        "strategies_out_of_reach": sheet.out_of_reach,
        "threshold": sheet.threshold, "states_cleared": sorted(sheet.cleared),
        "enabled": bool(settings.call_sheet_enabled),
        "recipients": len(targets), "dropped_recipients": dropped,
        "already_run": already_run,
    }


def send_daily(db: Session, today: date, *,
               send: Callable[..., str] | None = None,
               quiet_if_done: bool = False) -> dict:
    """Mail today's call sheet to every configured recipient, at most once per
    account per date, and remember which leads were listed.

    Returns `{"skipped": <reason>}` when nothing was done, else the counts
    that are also stored on the run row. `send` is `email_sender.send_email`
    unless a caller passes its own (tests do). `quiet_if_done` is set by the
    task for a start after the wanted hour: a date that already has its run
    is then answered from one read, with no log line."""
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
    if quiet_if_done and db.execute(
            select(CallSheetRun.id).where(CallSheetRun.owner_id == owner_id,
                                          CallSheetRun.run_date == today)).first() is not None:
        # A start after the wanted hour, on a date that has its run: the
        # usual case for every later hour of the day. One read, no log line.
        return {"skipped": "already_run"}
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

    try:
        sheet = compose(db, owner_id, today)
    except Exception as exc:
        # Nothing was mailed. Without this the row stays `claimed` and the
        # date is lost with no status that says why.
        _fail_run(db, run_id, "build", exc)
        raise

    new, resend, items, entries = sheet.new, sheet.resend, sheet.items, sheet.entries
    subject, html, text = sheet.subject, sheet.html, sheet.text
    near, held_over = sheet.near_misses, sheet.held_over

    # Mark the leads as listed BEFORE the first send, in its own commit. The
    # rows used to be written in the last commit, after every send, so a run
    # that died in between (worker killed, database gone) left no trace and
    # the next date mailed the same lead and phone again. Now a run that dies
    # after this commit never lists them twice; it is reported by the next
    # run (`_flag_interrupted_runs`) with the number of leads it had marked.
    phone_by_lead = {entry.lead_id: entry.phone for entry in entries}
    added: list[CallSheetItem] = []
    before = {lead.id: (items[lead.id].phone_shown, items[lead.id].phone_shown_on)
              for lead in resend}
    try:
        for lead in new:
            has_phone = phone_by_lead.get(lead.id) is not None
            item = CallSheetItem(owner_id=owner_id, lead_id=lead.id, first_sent_on=today,
                                 phone_shown=has_phone,
                                 phone_shown_on=today if has_phone else None)
            db.add(item)
            added.append(item)
        for lead in resend:
            items[lead.id].phone_shown = True
            items[lead.id].phone_shown_on = today
        db.commit()
    except Exception as exc:
        _fail_run(db, run_id, "mark", exc)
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
    if not sent:
        # Every send was refused, so nobody was mailed: take the marks back,
        # in the same commit that closes the run, so the same leads are
        # chosen on the next date.
        for item in added:
            db.delete(item)
        for lead in resend:
            items[lead.id].phone_shown, items[lead.id].phone_shown_on = before[lead.id]

    result = {
        "recipients": len(targets), "dropped_recipients": dropped,
        "sent": sent, "failed": failed,
        "leads_new": len(new), "leads_resent": len(resend),
        "phones_shown": shown, "phones_hidden": len(entries) - shown,
        "near_misses": near, "held_over": held_over,
        "strategies_out_of_reach": sheet.out_of_reach,
        # A time and an id, read back by `last_resume` on the next run.
        SCAN_RESUME: sheet.resume,
    }
    status = RUN_FAILED if not sent else (RUN_SENT if entries else RUN_EMPTY)
    run.status = status
    run.finished_at = datetime.now(timezone.utc)
    run.result_json = dict(result)
    db.commit()
    logger.info("call_sheet_run_finished", run_id=str(run_id), status=status,
                sent=sent, failed=failed, leads_new=len(new), leads_resent=len(resend),
                phones_shown=shown, phones_hidden=len(entries) - shown,
                near_misses=near, held_over=held_over)
    if out_of_time is not None:
        logger.error("call_sheet_run_out_of_time", run_id=str(run_id), sent=sent,
                     not_sent=failed)
        raise out_of_time
    return result
