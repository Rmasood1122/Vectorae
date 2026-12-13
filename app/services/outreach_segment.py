"""Who goes out in THIS send, and how many of them share an employer.

WHY A SEGMENT AND NOT "EVERY VERIFIED LEAD"
Autopilot used to hand `assign()` the whole verified pool, so a strategy that
sourced 1,000 leads launched a 1,000-recipient campaign. Two separate costs
come from that, and neither is visible in the code that caused it:

  * REPLY RATE. Reply rate falls as list size rises -- a near-identical
    message sent to everyone cannot be specific to anyone, and a large
    simultaneous first touch from a young domain is also what mailbox
    providers score as bulk. Small batches are the lever the sender actually
    controls.
  * ONE COMPANY, ONE IMPRESSION. Mailing eleven people at the same employer
    in one morning is read as a vendor blast by the first colleague who
    forwards it, and it burns that account for the other ten. Reaching two or
    three deliberately chosen people is the multi-contact play; reaching
    everyone in the directory is not.

WHAT THIS DOES NOT DO
It never drops a lead. The leads it holds back are simply not enrolled on
this sweep: `autopilot.pool()` excludes already-enrolled leads, so the
remainder is the pool the NEXT sweep sees, and it is never marked
unreachable. A cap here therefore paces a launch; it does not shrink it.

RANKING. Within a company, and then across the segment, the best-evidenced
leads go first: F-P-T-A overall, then ai_booking_likelihood, then the order
the caller gave (which `pool()` sets to created_at, id -- oldest first, so a
lead can never be starved forever by newer arrivals). An unscored lead sorts
LAST rather than as zero, the same rule the columns themselves document.
Note M-53: an unknown title scores ABOVE a known-junior one, so a high Fit on
a titleless lead is not evidence of seniority -- the ranking inherits that and
does not try to correct it here.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Lead, Strategy

logger = get_logger(__name__)

#: Admin settings (app/services/system_settings.py holds the defaults).
SEGMENT_SETTING = "outreach_segment_max_recipients"
COMPANY_SETTING = "outreach_max_contacts_per_company"

#: Either setting at 0 means "no cap". 0 and not -1, for two reasons: the
#: settings table REFUSES a negative integer (system_settings._coerce), so -1
#: could never be stored through the admin UI or the API and would have been a
#: sentinel only the source could see; and 0 is what every other numeric
#: setting here already means by "off" (meetings_ledger_infra_cents_per_1k_sends,
#: min_qualification_score). Nothing is lost by it: "enrol nobody" is not this
#: module's job -- pausing a campaign is Strategy.campaign_state (M-39).
UNCAPPED = 0


def _limit(session: Session, key: str) -> int | None:
    """The configured cap, or None for no cap.

    A value the settings table should never have held (a boolean, a negative)
    falls back to the DEFAULT, never to "unlimited": a junk row must not be
    able to widen a send.
    """
    from app.services import system_settings  # noqa: PLC0415

    default = system_settings.DEFAULTS[key][0]
    raw = system_settings.get(session, key)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raw = default
    return None if raw == UNCAPPED else int(raw)


def company_key(lead: Lead) -> str:
    """The employer two leads share, or a value unique to this lead.

    A lead with no company on file is its OWN group: treating every blank as
    one employer would cap all of them together and starve the segment of the
    dataset leads that have no company name (GAP-LV-03's neighbourhood).
    """
    from app.services.guardrails import normalize_company  # noqa: PLC0415

    # id(lead), not lead.id: an unsaved lead has lead.id None, and None for
    # every one of them would collapse them all into a single "employer" --
    # the exact starving this fallback exists to prevent.
    return normalize_company(lead.company) or f"\x00lead:{lead.id or id(lead)}"


def _rank(leads: list[Lead]) -> list[Lead]:
    """`leads` best-evidenced first, ties keeping the caller's order."""
    def key(pair: tuple[int, Lead]) -> tuple:
        index, lead = pair
        fpta = lead.fpta_overall
        likelihood = lead.ai_booking_likelihood
        # NULL last: scored-ness first, then the score, then arrival order.
        return (fpta is None, -(fpta or 0),
                likelihood is None, -(likelihood or 0), index)

    return [lead for _, lead in sorted(enumerate(leads), key=key)]


def cap_per_company(leads: list[Lead], limit: int | None) -> list[Lead]:
    """At most `limit` leads per employer, best-evidenced first.

    The surviving leads keep the ORDER THEY CAME IN, not the ranked order:
    ranking decides who is kept, the caller's order decides who is reached
    first, and conflating the two would let one high-scoring company's
    contacts monopolise the front of every segment.
    """
    if limit is None:
        return list(leads)
    # Membership is tracked by OBJECT identity, so an unsaved lead (id None)
    # is still one lead rather than merging with every other unsaved one.
    kept: set[int] = set()
    seen: dict[str, int] = {}
    for lead in _rank(leads):
        key = company_key(lead)
        if seen.get(key, 0) >= limit:
            continue
        seen[key] = seen.get(key, 0) + 1
        kept.add(id(lead))
    return [lead for lead in leads if id(lead) in kept]


def score_for_ranking(session: Session, leads: list[Lead]) -> int:
    """Give every unscored candidate its deterministic F-P-T-A baseline, so
    `_rank` has real numbers to order by. Returns how many were scored.

    `_rank` orders on `lead.fpta_overall` with NULL last, and the only
    automatic scorer -- `fpta_scoring.score_for_enrollment` -- runs from
    `sequence_engine.enroll_leads`, AFTER this module has already chosen who to
    enrol. So the ranker read None for every candidate, every lead tied, the
    order fell through to arrival order, and the score landed on leads that had
    already been picked arbitrarily: the score never reached the decision it
    exists for.

    `use_model=False` is the point. Scoring the whole candidate pool rather
    than the chosen few must not multiply model spend, so the ranking pass is
    the deterministic baseline only -- no model call, nothing a spend cap can
    refuse, nothing to meter. The model pass still happens at enrollment, which
    upgrades a baseline-only score (fpta_scoring.score_for_enrollment).

    Deliberately NOT called from `select_for`: `explain()` runs that to preview
    a sweep for the UI and the launch record and promises it does not write.
    The enrolling callers score first, then select.
    """
    from app.services import fpta_scoring  # noqa: PLC0415

    pending = [lead for lead in leads if lead.fpta_scored_at is None]
    if not pending:
        return 0
    strategy = session.get(Strategy, pending[0].strategy_id)
    if strategy is None:
        return 0
    try:
        return fpta_scoring.score_leads(session, strategy, pending, use_model=False)
    except Exception:  # noqa: BLE001 -- ranking is an improvement, never a gate
        logger.exception("ranking-pass scoring failed for strategy %s", strategy.id)
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass
        return 0


def select_for(session: Session, leads: list[Lead]) -> list[Lead]:
    """The leads to enrol on this sweep. The rest wait for the next one."""
    per_company = cap_per_company(leads, _limit(session, COMPANY_SETTING))
    total = _limit(session, SEGMENT_SETTING)
    if total is None:
        return per_company
    # Same split as cap_per_company: rank decides WHO is in the segment, the
    # caller's order decides who is reached first.
    kept = {id(lead) for lead in _rank(per_company)[:total]}
    return [lead for lead in per_company if id(lead) in kept]


def explain(session: Session, leads: list[Lead]) -> dict:
    """What select_for would do, for the launch record and the UI. No writes."""
    chosen = select_for(session, leads)
    return {
        "eligible": len(leads),
        "segment": len(chosen),
        "held_for_next_sweep": len(leads) - len(chosen),
        "max_recipients": _limit(session, SEGMENT_SETTING),
        "max_per_company": _limit(session, COMPANY_SETTING),
        "companies": len({company_key(lead) for lead in chosen}),
    }
