"""Is the Pain we found for a lead live NOW, or old and already fixed?

docs/features/run-pipeline-v2-pain-freshness.md. P7 of
docs/program/run-pipeline-v2/STEPS.yaml. The owner's requirement, verbatim:

    "it check The Problem The Problems It get the Pain it found is that real
    time or not because many time AI find Pain in leads but those are 3 -5
    years old and already fixed Vectorae do no this Vectorae move forward with
    those leads who have Pain not solved yet and have fresh leads"

WHAT IT IS. A reader over `lead_evidence` (dated, sourced observations) that
sorts each pain observation into one of five verdicts and, from those, says
which leads move forward to enrichment and scoring. No model, no network, no
clock (`now` is handed in), and NO WRITES: not a row, not a `Lead.status`.

WHAT IT CAN AND CANNOT KNOW -- read this before trusting a verdict.
`observed_at` is when the thing was SEEN to be true. It is NOT when the pain
BEGAN. A broken booking form first noticed this morning may have been broken
for five years. So this module can prove exactly two things:

  * "seen unsolved within the last 90 days" (`fresh_unsolved`), and
  * "we saw it fixed" / "the source says it is closed" (`solved`).

It CANNOT prove how old a pain is. The nearest it gets is a source that
carries its own date -- a job post's employer-published `datePosted`
(`basis="employer_posted"`, `source_dated=True`) -- and even that dates the
POST, not the need behind it. A vendor's first-seen date
(`basis="vendor_first_seen"`) is when a crawler first met the post, which can
be long after it went up; it is labelled as that and never presented as the
posting date. Likewise `stale` means "nobody has seen it unsolved for 90 days
or more", not "it is fixed": an old problem nobody re-checked is stale, and
may be very much alive.

NOT A SEND GATE (R-L1). This decides which leads a PIPELINE STAGE carries
forward. It is not imported by the dispatch path, cancels and holds no
message, and must stay that way: every freshness concept in this repo is a
ranking or selection input that never blocks a send
(app/services/signal_radar.py, "NEVER BLOCKS A SEND"). A test fails if the
send path mentions this module or this module imports from it.

NOTHING CALLS IT YET. See the spec's WIRING section.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from sqlalchemy import select as sa_select
from sqlalchemy.orm import Session

from app.db.models import Lead, LeadEvidence, Product, Strategy

# --------------------------------------------------------------------------
# The switch. This module registers nothing: see the spec's WIRING section.
# --------------------------------------------------------------------------

#: The stage's on/off flag, for `system_settings.DEFAULTS`. Off, and absent
#: from DEFAULTS today, which `enabled` reads as off.
FLAG = "pain_freshness_enabled"
FLAG_DEFAULT = False

# --------------------------------------------------------------------------
# The owner's window
# --------------------------------------------------------------------------

#: The owner, 2026-12-13: "< 90 days is correct". STRICTLY under: a pain last
#: seen 89 days ago is fresh, one last seen exactly 90 days ago is not.
FRESH_WINDOW_DAYS = 90

#: A date-only stamp is midnight in the SOURCE's zone, which can be most of a
#: day ahead of UTC. Further into the future than this is not a date. The same
#: allowance as `job_posts._FUTURE_SKEW` (asserted equal in the tests).
FUTURE_SKEW = timedelta(days=1)

# --------------------------------------------------------------------------
# Vocabulary
# --------------------------------------------------------------------------

# The verdict on ONE observation.
FRESH_UNSOLVED = "fresh_unsolved"   # seen unsolved under 90 days ago
STALE = "stale"                     # not seen unsolved for 90 days or more
SOLVED = "solved"                   # seen fixed, or reported closed by its source
UNDATED = "undated"                 # no date anybody stands behind: never fresh
FUTURE_DATED = "future_dated"       # dated after `now`: not a date, never fresh
VERDICTS = (FRESH_UNSOLVED, STALE, SOLVED, UNDATED, FUTURE_DATED)

# What the date IS. The last three are `job_posts.BASES`, word for word
# (asserted equal in the tests; literals so this module imports no fetcher).
BASIS_OBSERVED = "observed_at"           # when WE saw it; says nothing of onset
BASIS_EMPLOYER = "employer_posted"       # the source's own publication date
BASIS_VENDOR = "vendor_first_seen"       # when a vendor's crawler first saw it
BASIS_NONE = "none"                      # no date
_STATED_BASES = (BASIS_EMPLOYER, BASIS_VENDOR, BASIS_NONE)

# Why an observation is `solved`.
SOLVED_FIXED_AT = "fixed_at"             # lead_evidence.mark_fixed recorded it
SOLVED_SOURCE_CLOSED = "source_closed"   # detail_json["still_open"] is False

#: The `lead_evidence.kind` values that are a PAIN. Funding, tech stack and
#: news are dated evidence about a company, not a problem it has. Literals of
#: `lead_evidence.PAIN`, `WEBSITE_PROBLEM`, `HIRING_SIGNAL` (asserted equal).
PAIN_KINDS: tuple[str, ...] = ("pain", "website_problem", "hiring_signal")

# The decision on ONE lead.
ADVANCE = "advance"
HOLD_BACK = "hold_back"

REASON_FRESH = "fresh_unsolved"      # at least one fresh, unsolved pain
REASON_NO_EVIDENCE = "no_evidence"   # no pain observation on record at all
REASON_ALL_SOLVED = "all_solved"     # every pain on record was seen fixed
#: Once the solved ones are set aside, at least one DATED pain remains and
#: none of what remains is fresh.
REASON_ALL_STALE = "all_stale"
#: Once the solved ones are set aside, nothing that remains has a usable date
#: (undated, or dated in the future).
REASON_ONLY_UNDATED = "only_undated"
REASONS = (REASON_FRESH, REASON_NO_EVIDENCE, REASON_ALL_SOLVED, REASON_ALL_STALE,
           REASON_ONLY_UNDATED)

# --------------------------------------------------------------------------
# OWNER DECISION, NOT TAKEN HERE: the lead with no pain evidence at all.
# --------------------------------------------------------------------------
# That is the COMMON case today -- nothing writes `lead_evidence` yet, and job
# posts will be sparse for small contractors. His sentence, read literally
# ("move forward with those leads who have Pain not solved yet"), holds such a
# lead back, which with today's evidence supply holds back nearly EVERY lead
# (the GAP-LV-16 shape: a gate whose evidence the source cannot supply). The
# other reading lets a lead we know nothing about go on, and holds back only
# those whose pain is known to be solved, stale or undated.
POLICY_HOLD_BACK = "hold_back"
POLICY_ADVANCE = "advance"
POLICIES = (POLICY_HOLD_BACK, POLICY_ADVANCE)
#: The conservative, literal reading. A parameter of `lead_verdict` and
#: `select`; changing this default is the owner's call, not a refactor.
NO_EVIDENCE_POLICY = POLICY_HOLD_BACK

#: The most evidence rows read for one call. A batch is a few hundred leads.
MAX_ROWS = 20_000


class LeadNotOwned(LookupError):
    """The lead is not this owner's (or does not exist). Raised BEFORE any of
    its evidence is read (R-C4). A route turns this into a 404."""


# --------------------------------------------------------------------------
# One observation
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Classification:
    verdict: str                 # one of VERDICTS
    basis: str                   # what the date is: BASIS_*
    #: True ONLY when the source carries its own date (`employer_posted`).
    #: False means the date is a sighting -- ours or a vendor's -- and the
    #: thing may be far older than it.
    source_dated: bool
    age_days: int | None         # whole days since the date; None when unusable
    solved_by: str | None        # SOLVED_* when verdict is `solved`
    evidence_id: Any = None
    lead_id: Any = None
    kind: str | None = None
    source: str | None = None

    def as_dict(self) -> dict:
        """No summary, no reference: nothing a prospect wrote (R-S5)."""
        return {"verdict": self.verdict, "basis": self.basis,
                "source_dated": self.source_dated, "age_days": self.age_days,
                "solved_by": self.solved_by, "kind": self.kind, "source": self.source,
                "evidence_id": str(self.evidence_id) if self.evidence_id else None}


def _aware(now: datetime) -> datetime:
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("now must be a timezone-aware datetime")
    return now.astimezone(timezone.utc)


def _utc(value: Any) -> datetime | None:
    """A stored timestamp as aware UTC. SQLite hands a UTC instant back with no
    offset, so a naive value is read as UTC. Anything else is not a date."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _detail(row: Any) -> dict:
    detail = getattr(row, "detail_json", None)
    return detail if isinstance(detail, dict) else {}


def classify(evidence_row: Any, *, now: datetime,
             window_days: int = FRESH_WINDOW_DAYS) -> Classification:
    """The verdict on one observation, and the basis of the date it used.

    Order matters. `solved` is decided first: a problem seen fixed is not a
    live pain however recently it was seen. Then the date must be one somebody
    stands behind, then not in the future, and only then is its age compared
    with the window."""
    now = _aware(now)
    detail = _detail(evidence_row)
    stated = detail.get("date_basis")
    basis = stated if stated in _STATED_BASES else BASIS_OBSERVED
    observed = _utc(getattr(evidence_row, "observed_at", None))
    if observed is None:
        basis = BASIS_NONE

    def result(verdict: str, *, age: int | None = None,
               solved_by: str | None = None) -> Classification:
        return Classification(
            verdict=verdict, basis=basis, source_dated=basis == BASIS_EMPLOYER,
            age_days=age, solved_by=solved_by,
            evidence_id=getattr(evidence_row, "id", None),
            lead_id=getattr(evidence_row, "lead_id", None),
            kind=getattr(evidence_row, "kind", None),
            source=getattr(evidence_row, "source", None))

    if getattr(evidence_row, "fixed_at", None) is not None:
        return result(SOLVED, solved_by=SOLVED_FIXED_AT)
    if detail.get("still_open") is False:
        return result(SOLVED, solved_by=SOLVED_SOURCE_CLOSED)
    if basis == BASIS_NONE:
        return result(UNDATED)
    age = now - observed
    if age < -FUTURE_SKEW:
        return result(FUTURE_DATED)
    days = max(age.days, 0)
    if age < timedelta(days=window_days):
        return result(FRESH_UNSOLVED, age=days)
    return result(STALE, age=days)


# --------------------------------------------------------------------------
# One lead, and a batch of them
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class LeadVerdict:
    lead_id: Any
    decision: str                        # ADVANCE | HOLD_BACK
    reason: str                          # one of REASONS
    items: tuple[Classification, ...]    # the pain observations, newest first
    counts: dict                         # verdict -> how many
    no_evidence_policy: str


@dataclass(frozen=True)
class Selection:
    advance: tuple[LeadVerdict, ...]
    hold_back: tuple[LeadVerdict, ...]
    counts: dict
    no_evidence_policy: str


def _policy(value: str) -> str:
    if value not in POLICIES:
        raise ValueError(f"unknown no-evidence policy: {value!r}")
    return value


def _decide(lead_id: Any, items: tuple[Classification, ...], policy: str) -> LeadVerdict:
    counts = {verdict: sum(1 for item in items if item.verdict == verdict)
              for verdict in VERDICTS}
    if not items:
        # The ONLY place the policy applies: a lead we know nothing about.
        return LeadVerdict(lead_id, policy, REASON_NO_EVIDENCE, items, counts, policy)
    if counts[FRESH_UNSOLVED] > 0:
        return LeadVerdict(lead_id, ADVANCE, REASON_FRESH, items, counts, policy)
    if counts[SOLVED] == len(items):
        reason = REASON_ALL_SOLVED
    elif counts[STALE] > 0:
        reason = REASON_ALL_STALE
    else:
        reason = REASON_ONLY_UNDATED
    return LeadVerdict(lead_id, HOLD_BACK, reason, items, counts, policy)


def _owned_ids(db: Session, lead_ids: list, owner_user_id: uuid.UUID | None) -> set:
    """Which of these leads belong to this owner, by the same path as
    `crm_service.owned_leads_select`: lead -> strategy -> product -> user."""
    if owner_user_id is None or not lead_ids:
        return set()
    return set(db.execute(
        sa_select(Lead.id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == owner_user_id, Lead.id.in_(lead_ids))).scalars().all())


def _pain_items(db: Session, lead_ids: list, now: datetime, window_days: int) -> dict:
    """lead id -> its pain observations, classified, newest observation first.
    Called with OWNED ids only."""
    by_lead: dict = {lead_id: [] for lead_id in lead_ids}
    if not lead_ids:
        return by_lead
    rows = db.execute(
        sa_select(LeadEvidence)
        .where(LeadEvidence.lead_id.in_(lead_ids), LeadEvidence.kind.in_(PAIN_KINDS))
        .order_by(LeadEvidence.observed_at.desc(), LeadEvidence.id)
        .limit(MAX_ROWS)).scalars().all()
    for row in rows:
        by_lead[row.lead_id].append(classify(row, now=now, window_days=window_days))
    return by_lead


def lead_verdict(db: Session, lead: Lead, *, now: datetime,
                 owner_user_id: uuid.UUID,
                 no_evidence_policy: str = NO_EVIDENCE_POLICY,
                 window_days: int = FRESH_WINDOW_DAYS) -> LeadVerdict:
    """`advance` when the lead has at least one fresh, unsolved pain; else
    `hold_back` with the reason. A lead with NO pain on record follows
    `no_evidence_policy` and keeps the reason `no_evidence` either way, so an
    `advance` under that policy is never mistaken for a fresh pain.

    Raises `LeadNotOwned` before reading anything about another account's
    lead. Reads only; decides nothing about sending."""
    now = _aware(now)
    policy = _policy(no_evidence_policy)
    if lead.id not in _owned_ids(db, [lead.id], owner_user_id):
        raise LeadNotOwned("lead not found")
    items = _pain_items(db, [lead.id], now, window_days)[lead.id]
    return _decide(lead.id, tuple(items), policy)


def select(db: Session, leads: Iterable[Lead], *, now: datetime,
           owner_user_id: uuid.UUID,
           no_evidence_policy: str = NO_EVIDENCE_POLICY,
           window_days: int = FRESH_WINDOW_DAYS) -> Selection:
    """Partition a batch into the leads that move forward and those held back,
    in the order given. Two queries for the whole batch. A lead that is not
    this owner's is in NEITHER list, is counted under `not_owned`, and none of
    its evidence is read (R-C4).

    Returns a partition and nothing else: the caller decides what "held back"
    means for its stage. It must not mean a status change or a cancelled
    message."""
    now = _aware(now)
    policy = _policy(no_evidence_policy)
    ids = [lead.id for lead in leads]
    owned = _owned_ids(db, ids, owner_user_id)
    mine = [lead_id for lead_id in ids if lead_id in owned]
    items = _pain_items(db, mine, now, window_days)
    verdicts = [_decide(lead_id, tuple(items[lead_id]), policy) for lead_id in mine]
    advance = tuple(v for v in verdicts if v.decision == ADVANCE)
    hold_back = tuple(v for v in verdicts if v.decision == HOLD_BACK)
    reasons = {reason: sum(1 for v in verdicts if v.reason == reason) for reason in REASONS}
    counts = {"considered": len(ids), ADVANCE: len(advance), HOLD_BACK: len(hold_back),
              "not_owned": len(ids) - len(mine),
              "reasons": {reason: n for reason, n in reasons.items() if n}}
    return Selection(advance, hold_back, counts, policy)


# --------------------------------------------------------------------------
# The switch, read defensively
# --------------------------------------------------------------------------


def enabled(db: Session, *, read: Callable[[Session, str], Any] | None = None) -> bool:
    """True only for a stored, real `True`. The key is not registered in
    `system_settings.DEFAULTS` yet, which raises KeyError there and reads as
    OFF here; so does any other failure and any value that is not the bool."""
    if read is None:
        from app.services import system_settings  # noqa: PLC0415
        read = system_settings.get
    try:
        return read(db, FLAG) is True
    except Exception:  # noqa: BLE001 -- a switch that cannot be read is off
        return FLAG_DEFAULT
