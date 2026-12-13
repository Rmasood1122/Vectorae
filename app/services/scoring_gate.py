"""The rule-based scoring gate: every lead it is given gets a score.

docs/features/run-pipeline-v2-scoring-gate.md. P9 of
docs/program/run-pipeline-v2/STEPS.yaml -- "a rule based gate score every lead".

WHAT IT IS. Six deterministic rules over facts already on the lead: no model
call, no network, no clock of its own (`now` is an argument). Each rule turns
a small dict of recorded inputs into (points, evidence, reason), and the
result keeps those inputs beside the points, so anything that reads a
breakdown can run the rule again and see whether the points follow from them
(`recompute`). That is the contract the later AI verifier (P10) audits.

WHAT IT IS NOT. It moves no `Lead.status`, writes no row, is called by nothing
yet and is no send gate (R-L1). `FLAG` names the switch its future caller is
to read; it is off.

UNKNOWNS. A rule that had nothing to go on scores ZERO, the rule's minimum,
with `evidence: False` and a reason that says what was missing. An unknown
therefore never outranks a known-bad value inside any rule here. That is the
opposite of `lead_scoring.seniority` (0.4 for no title, above a known junior
title's 0.3) and of the F-P-T-A floors (MEMORY M-53, GAP-LV-02), which are
left as they are: this gate reuses their outputs only where they record a
measurement, and never the value they give for "nothing on file".

OWNERSHIP. `load_inputs` and `score_lead` are the only functions that read the
database, and both find the lead through `crm_service.owned_leads_select`
(R-C4): another account's lead answers `None`, exactly as an id that does not
exist. `inputs_from` and `evaluate` read nothing; they take a lead the caller
already holds.

NOTHING PERSONAL IN A BREAKDOWN. The recorded inputs hold a status, a job
title, scores, dates and counts -- never an address, a name, a phone number or
an evidence row's text (R-S5).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.db.models import Lead, LeadEvidence, LeadStatus, User
from app.services import crm_service, fpta_scoring, lead_evidence, lead_scoring, system_settings

#: The breakdown's shape. Raise it when a rule, a weight or the threshold
#: changes, so a stored breakdown says which gate produced it.
VERSION = 1

#: The switch a future caller reads. Not registered in
#: `system_settings.DEFAULTS` by this change, so `enabled` reads it
#: defensively. Off.
FLAG = "scoring_gate_enabled"
FLAG_DEFAULT = False

RULE_EMAIL = "email_verification"
RULE_TITLE = "title"
RULE_INDUSTRY = "industry"
RULE_FPTA = "fpta"
RULE_EVIDENCE = "live_evidence"
RULE_WEBSITE = "website"

# --------------------------------------------------------------------------
# Weights and the threshold. CHOSEN, NOT MEASURED: no meeting has been booked
# through this system (GAP-PRICE-04), so there is no outcome to fit a weight
# to. They state an order of importance -- can the person be reached, are they
# the buyer, is the company the kind the strategy wants, is there a live
# reason to write -- and nothing more. Changing any of them is a product
# decision; raise VERSION with it.
# --------------------------------------------------------------------------
MAX_EMAIL = 25
MAX_TITLE = 15
MAX_INDUSTRY = 15
MAX_FPTA = 25
MAX_EVIDENCE = 15
MAX_WEBSITE = 5
MAX_TOTAL = MAX_EMAIL + MAX_TITLE + MAX_INDUSTRY + MAX_FPTA + MAX_EVIDENCE + MAX_WEBSITE

#: A lead passes at this total or above. Chosen, not measured.
PASS_THRESHOLD = 50

EMAIL_FLAGGED_POINTS = 10          # a risky address: reachable, not safely

INDUSTRY_COMPANY_POINTS = 11       # matched on the company's own words, not its industry

#: A live observation this many days old or newer is fresh. Chosen, not
#: measured; `lead_evidence` itself holds no freshness rule.
EVIDENCE_FRESH_DAYS = 180
PROBLEM_KINDS = (lead_evidence.PAIN, lead_evidence.WEBSITE_PROBLEM)
TIMING_KINDS = (lead_evidence.HIRING_SIGNAL, lead_evidence.FUNDING, lead_evidence.NEWS)
PROBLEM_FRESH_POINTS = 10
PROBLEM_STALE_POINTS = 3
TIMING_FRESH_POINTS = 5
TIMING_STALE_POINTS = 1

WEBSITE_KEY = "website"            # enrichment_json key (lead_website.KEY)
WEBSITE_OK = "ok"                  # lead_website.OK

#: `lead_scoring.industry_match` answers exactly this when it had nothing to
#: compare (no industry on the lead, or none declared by the ICP).
_INDUSTRY_UNKNOWN = 0.5

Outcome = tuple[int, bool, str]


@dataclass(frozen=True)
class Rule:
    rule_id: str
    max_points: int
    reads: str
    fn: Callable[[dict], Outcome]


@dataclass(frozen=True)
class RuleResult:
    rule_id: str
    points: int
    max_points: int
    evidence: bool
    reason: str
    inputs: dict

    def to_json(self) -> dict:
        return {"rule_id": self.rule_id, "points": self.points,
                "max_points": self.max_points, "evidence": self.evidence,
                "reason": self.reason, "inputs": self.inputs}


@dataclass(frozen=True)
class GateResult:
    lead_id: str
    as_of: str
    total: int
    max_total: int
    threshold: int
    passed: bool
    rules: tuple[RuleResult, ...]

    def to_json(self) -> dict:
        return {
            "version": VERSION, "lead_id": self.lead_id, "as_of": self.as_of,
            "total": self.total, "max_total": self.max_total,
            "threshold": self.threshold, "passed": self.passed,
            "unknown_rules": [r.rule_id for r in self.rules if not r.evidence],
            "rules": [r.to_json() for r in self.rules],
        }


# --------------------------------------------------------------------------
# The rules. Each is a pure function of the dict it is handed.
# --------------------------------------------------------------------------

def rule_email_verification(inputs: dict) -> Outcome:
    """`Lead.status` as the verifier left it, and whether an address is held."""
    status = inputs.get("status")
    has_email = inputs.get("has_email") is True
    if status == LeadStatus.DROPPED.value:
        return 0, True, "Dropped: the address was refused, suppressed or never found"
    if status == LeadStatus.VERIFIED.value and has_email:
        return MAX_EMAIL, True, "Email address verified as deliverable"
    if status == LeadStatus.FLAGGED.value and has_email:
        return EMAIL_FLAGGED_POINTS, True, "Email address held, flagged as risky"
    if not has_email:
        return 0, False, "No email address on file"
    return 0, False, (f"Email address held, but status '{status}' records no "
                      f"verification result")


def rule_title(inputs: dict) -> Outcome:
    """The job title, ranked by `lead_scoring.seniority` -- for a title that
    exists. A missing title is never passed to it (M-53)."""
    title = inputs.get("title")
    title = title.strip() if isinstance(title, str) else ""
    if not title:
        return 0, False, "No job title on file"
    rank = lead_scoring.seniority(title)
    points = max(0, min(MAX_TITLE, int(MAX_TITLE * rank + 0.5)))
    return points, True, f"Job title on file, seniority {rank:.2f}"


def rule_industry(inputs: dict) -> Outcome:
    """The `industry_match` factor `lead_scoring` stored in `ai_score_factors`."""
    value = inputs.get("industry_match")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0, False, "No industry-match factor on file: the lead was never scored"
    if value == _INDUSTRY_UNKNOWN:
        return 0, False, ("Industry match had nothing to compare: no industry on the "
                          "lead, or none declared by the strategy")
    if value >= 1.0:
        return MAX_INDUSTRY, True, "The lead's industry is one the strategy targets"
    if value > _INDUSTRY_UNKNOWN:
        return INDUSTRY_COMPANY_POINTS, True, "The company's own words match the strategy"
    return 0, True, "The lead's industry is on file and is not one the strategy targets"


def _fpta_share() -> dict[str, int]:
    return {name: int(round(fpta_scoring.WEIGHTS[name] * 100))
            for name in fpta_scoring.DIMENSIONS}


def rule_fpta(inputs: dict) -> Outcome:
    """The F-P-T-A sub-scores, counting ONLY dimensions recorded as resting on
    evidence. A dimension on its no-evidence floor contributes nothing."""
    dimensions = inputs.get("dimensions")
    dimensions = dimensions if isinstance(dimensions, dict) else {}
    share = _fpta_share()
    weighted, counted = 0, []
    for name in fpta_scoring.DIMENSIONS:
        entry = dimensions.get(name)
        entry = entry if isinstance(entry, dict) else {}
        score = entry.get("score")
        if entry.get("evidence") is not True:
            continue
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            continue
        weighted += share[name] * max(0, min(100, int(score)))
        counted.append(name)
    if not counted:
        return 0, False, "No F-P-T-A dimension recorded as measured from evidence"
    points = max(0, min(MAX_FPTA, (MAX_FPTA * weighted) // 10000))
    return points, True, "F-P-T-A, measured dimensions only: " + ", ".join(counted)


def _moment(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _newest_age(newest: dict, kinds: tuple[str, ...], as_of: datetime) -> timedelta | None:
    ages = []
    for kind in kinds:
        seen = _moment(newest.get(kind))
        # Dated after the moment of scoring: not an observation of the past,
        # so it is not counted either way.
        if seen is not None and seen <= as_of:
            ages.append(as_of - seen)
    return min(ages) if ages else None


def rule_live_evidence(inputs: dict) -> Outcome:
    """Observations in `lead_evidence` not yet seen to be fixed: the newest
    problem and the newest timing signal, by age at `as_of`."""
    as_of = _moment(inputs.get("as_of"))
    newest = inputs.get("newest")
    newest = newest if isinstance(newest, dict) else {}
    if as_of is None:
        return 0, False, "No scoring moment recorded: evidence cannot be aged"
    fresh = timedelta(days=EVIDENCE_FRESH_DAYS)
    points, parts = 0, []
    problem = _newest_age(newest, PROBLEM_KINDS, as_of)
    if problem is not None:
        is_fresh = problem <= fresh
        points += PROBLEM_FRESH_POINTS if is_fresh else PROBLEM_STALE_POINTS
        parts.append(f"live problem, {'fresh' if is_fresh else 'stale'} ({problem.days} days)")
    timing = _newest_age(newest, TIMING_KINDS, as_of)
    if timing is not None:
        is_fresh = timing <= fresh
        points += TIMING_FRESH_POINTS if is_fresh else TIMING_STALE_POINTS
        parts.append(f"timing signal, {'fresh' if is_fresh else 'stale'} ({timing.days} days)")
    if not parts:
        if newest:
            return 0, False, "Live evidence on file, none of a kind and date this rule scores"
        return 0, False, "No live evidence on file"
    return min(MAX_EVIDENCE, points), True, "; ".join(parts).capitalize()


def rule_website(inputs: dict) -> Outcome:
    """The stored website record's status (`enrichment_json['website']`)."""
    status = inputs.get("status")
    if status == WEBSITE_OK:
        return MAX_WEBSITE, True, "The company's website was read"
    if isinstance(status, str) and status:
        return 0, False, f"The website was not read: {status}"
    return 0, False, "No website record on file"


RULES: tuple[Rule, ...] = (
    Rule(RULE_EMAIL, MAX_EMAIL, "Lead.status, whether Lead.email is set",
         rule_email_verification),
    Rule(RULE_TITLE, MAX_TITLE, "Lead.title", rule_title),
    Rule(RULE_INDUSTRY, MAX_INDUSTRY, "Lead.ai_score_factors['industry_match']",
         rule_industry),
    Rule(RULE_FPTA, MAX_FPTA,
         "Lead.fpta_fit/problem/timing/access and each dimension's evidence flag "
         "in Lead.fpta_reasons_json", rule_fpta),
    Rule(RULE_EVIDENCE, MAX_EVIDENCE,
         "live lead_evidence rows: newest observed_at per kind", rule_live_evidence),
    Rule(RULE_WEBSITE, MAX_WEBSITE, "Lead.enrichment_json['website'] status",
         rule_website),
)
_BY_ID = {rule.rule_id: rule for rule in RULES}


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------

def _stamp(moment: datetime) -> str:
    # The offline suite's SQLite gives a stored UTC timestamp back naive.
    aware = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).isoformat()


def _dimension_evidence(name: str, record) -> bool | None:
    if not isinstance(record, dict):
        return None
    flag = record.get("evidence")
    if isinstance(flag, bool):
        return flag
    signals = record.get("signals")
    if isinstance(signals, list):
        # A row stored before the flag existed: the same question, asked of
        # the signals it kept.
        return fpta_scoring.has_evidence(name, [str(s) for s in signals])
    return None


def inputs_from(lead: Lead, live_evidence: list[LeadEvidence], now: datetime) -> dict:
    """What each rule reads, for a lead the caller already holds.

    `live_evidence` is `lead_evidence.live_for_lead`'s answer for this lead.
    Reads no table and changes nothing."""
    status = lead.status.value if isinstance(lead.status, LeadStatus) else lead.status
    factors = lead.ai_score_factors if isinstance(lead.ai_score_factors, dict) else {}
    reasons = lead.fpta_reasons_json if isinstance(lead.fpta_reasons_json, dict) else {}
    enrichment = lead.enrichment_json if isinstance(lead.enrichment_json, dict) else {}
    website = enrichment.get(WEBSITE_KEY)
    website = website if isinstance(website, dict) else {}

    newest: dict[str, str] = {}
    for row in live_evidence:
        stamp = _stamp(row.observed_at)
        if row.kind not in newest or stamp > newest[row.kind]:
            newest[row.kind] = stamp

    return {
        RULE_EMAIL: {"status": status, "has_email": bool((lead.email or "").strip())},
        RULE_TITLE: {"title": lead.title},
        RULE_INDUSTRY: {"industry_match": factors.get("industry_match")},
        RULE_FPTA: {"dimensions": {
            name: {"score": getattr(lead, f"fpta_{name}"),
                   "evidence": _dimension_evidence(name, reasons.get(name))}
            for name in fpta_scoring.DIMENSIONS}},
        RULE_EVIDENCE: {"as_of": _stamp(now), "live_count": len(live_evidence),
                        "newest": newest},
        RULE_WEBSITE: {"status": website.get("status"), "reason": website.get("reason")},
    }


def load_inputs(db: Session, lead_id: uuid.UUID, user: User, now: datetime) -> dict | None:
    """The rule inputs for one of `user`'s leads, or None.

    Another account's lead and an id that exists nowhere both answer None,
    and no evidence row is read for either (R-C4)."""
    lead = db.execute(crm_service.owned_leads_select(user)
                      .where(Lead.id == lead_id)).scalars().first()
    if lead is None:
        return None
    return inputs_from(lead, lead_evidence.live_for_lead(db, lead.id), now)


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

def score(lead_id, inputs: dict, now: datetime) -> GateResult:
    """Run every rule over `inputs` ({rule id: what that rule reads})."""
    results = []
    for rule in RULES:
        read = inputs.get(rule.rule_id)
        read = read if isinstance(read, dict) else {}
        points, evidence, reason = rule.fn(read)
        results.append(RuleResult(rule.rule_id, points, rule.max_points, evidence,
                                  reason, read))
    total = sum(r.points for r in results)
    return GateResult(lead_id=str(lead_id), as_of=_stamp(now), total=total,
                      max_total=MAX_TOTAL, threshold=PASS_THRESHOLD,
                      passed=total >= PASS_THRESHOLD, rules=tuple(results))


def evaluate(lead: Lead, live_evidence: list[LeadEvidence], now: datetime) -> GateResult:
    """Score a lead the caller already holds. Reads no table, writes nothing."""
    return score(lead.id, inputs_from(lead, live_evidence, now), now)


def score_lead(db: Session, lead_id: uuid.UUID, user: User, now: datetime) -> GateResult | None:
    """Score one of `user`'s leads, or None when it is not theirs to score."""
    inputs = load_inputs(db, lead_id, user, now)
    if inputs is None:
        return None
    return score(lead_id, inputs, now)


def recompute(payload: dict) -> list[str]:
    """Does a stored breakdown follow from the inputs it records?

    Runs each rule again on its recorded inputs and compares. Returns one line
    per thing that does not follow; an empty list means the breakdown is
    consistent with this version of the rules. Says nothing about whether the
    recorded inputs were TRUE of the lead -- that is the verifier's question."""
    problems: list[str] = []
    rows = payload.get("rules")
    rows = rows if isinstance(rows, list) else []
    seen: list[str] = []
    total = 0
    for row in rows:
        row = row if isinstance(row, dict) else {}
        rule_id = row.get("rule_id")
        rule = _BY_ID.get(rule_id)
        if rule is None:
            problems.append(f"unknown rule: {rule_id!r}")
            continue
        seen.append(rule_id)
        read = row.get("inputs")
        points, evidence, reason = rule.fn(read if isinstance(read, dict) else {})
        if row.get("points") != points:
            problems.append(f"{rule_id}: points {row.get('points')!r}, the inputs give {points}")
        if row.get("evidence") is not evidence:
            problems.append(f"{rule_id}: evidence {row.get('evidence')!r}, "
                            f"the inputs give {evidence}")
        if row.get("reason") != reason:
            problems.append(f"{rule_id}: reason does not match the inputs")
        if row.get("max_points") != rule.max_points:
            problems.append(f"{rule_id}: max_points {row.get('max_points')!r}, "
                            f"the rule's is {rule.max_points}")
        total += points
    for rule in RULES:
        if seen.count(rule.rule_id) != 1:
            problems.append(f"{rule.rule_id}: missing or repeated in the breakdown")
    if payload.get("total") != total:
        problems.append(f"total {payload.get('total')!r}, the rules give {total}")
    if payload.get("threshold") != PASS_THRESHOLD:
        problems.append(f"threshold {payload.get('threshold')!r}, the gate's is {PASS_THRESHOLD}")
    if payload.get("passed") is not (total >= PASS_THRESHOLD):
        problems.append(f"passed {payload.get('passed')!r}, the total gives "
                        f"{total >= PASS_THRESHOLD}")
    return problems


def enabled(db: Session) -> bool:
    """The flag, read defensively: unknown to `system_settings` means off."""
    try:
        return system_settings.get(db, FLAG) is True
    except KeyError:
        return FLAG_DEFAULT
