"""The rule-based scoring gate: every lead it is given gets a score.

docs/features/run-pipeline-v2-scoring-gate.md. P9 of
docs/program/run-pipeline-v2/STEPS.yaml -- "a rule based gate score every lead".

WHAT IT IS. Five deterministic rules over facts already on the lead: no model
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

ONE FRESHNESS RULE. Whether an observation is fresh, stale or solved is decided
by `pain_freshness.classify` and nowhere else: this module imports it and
calls it, both when it reads the rows (`inputs_from`) and when a rule runs on
its recorded inputs (`rule_live_evidence`). It holds no window of its own, so
the gate and the freshness reader cannot disagree about a lead. A row that
reader calls `solved` -- seen fixed, or reported closed by its source -- is
not live evidence here; a row it calls `stale` scores nothing.

NOTHING PERSONAL IN A BREAKDOWN. The recorded inputs hold a status, a job
title, scores, dates and counts -- never an address, a name, a phone number or
an evidence row's text (R-S5).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.db.models import Lead, LeadEvidence, LeadStatus, User
from app.services import (
    crm_service,
    fpta_scoring,
    lead_evidence,
    lead_scoring,
    pain_freshness,
    system_settings,
)

#: The breakdown's shape. Raise it when a rule, a weight or the threshold
#: changes, so a stored breakdown says which gate produced it.
#: 2: the live-evidence rule takes its freshness from `pain_freshness.classify`
#: (strictly under 90 days, aged from the last unsolved sighting, source-closed
#: rows excluded) and stale evidence scores nothing. Was 180 days, 3 and 1.
VERSION = 2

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
#: 95, not 100: a sixth rule worth 5 read the website reader's stored record
#: and was removed, because that RECORD feeds no score (the reader's own
#: guard test pins it). The owner's decision of 2026-12-13 is that
#: website FINDINGS do count -- as dated `website_problem` rows in
#: `lead_evidence`, scored by the live-evidence rule, never read off the
#: record (docs/features/run-pipeline-v2-scoring-gate.md).
#: The other weights were left as chosen rather than re-scaled to hide the gap.
MAX_TOTAL = MAX_EMAIL + MAX_TITLE + MAX_INDUSTRY + MAX_FPTA + MAX_EVIDENCE

#: A lead passes at this total or above. Chosen, not measured.
PASS_THRESHOLD = 50

EMAIL_FLAGGED_POINTS = 10          # a risky address: reachable, not safely

INDUSTRY_COMPANY_POINTS = 11       # matched on the company's own words, not its industry

#: NOT a second window: the owner's "< 90 days", read from the one module
#: that owns it. Kept as a name so a reader of this file finds the number.
EVIDENCE_FRESH_DAYS = pain_freshness.FRESH_WINDOW_DAYS

# Which kinds earn which points. ONE list of what a pain is --
# `pain_freshness.PAIN_KINDS` -- and this module derives from it.
#
# `hiring_signal` is DELIBERATELY BOTH: for `pain_freshness` it is a pain (a
# fresh, open vacancy is a reason to move a lead forward), and for this gate's
# POINTS it is a timing signal (5, beside funding and news) rather than a
# problem (10), because a vacancy says "now" more than it says "broken".
# `PAIN_AND_TIMING_KINDS` names that overlap so it is a stated fact and not a
# drift; tests/test_run_pipeline_v2_cross_module.py pins all three tuples.
TIMING_KINDS = (lead_evidence.HIRING_SIGNAL, lead_evidence.FUNDING, lead_evidence.NEWS)
PROBLEM_KINDS = tuple(k for k in pain_freshness.PAIN_KINDS if k not in TIMING_KINDS)
PAIN_AND_TIMING_KINDS = tuple(k for k in pain_freshness.PAIN_KINDS if k in TIMING_KINDS)
PROBLEM_FRESH_POINTS = 10
TIMING_FRESH_POINTS = 5
#: What `pain_freshness` calls stale scores NOTHING: the owner's complaint is
#: exactly a pain "3 -5 years old and already fixed" being counted.
STALE_POINTS = 0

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


@dataclass(frozen=True)
class _Sighting:
    """The least `pain_freshness.classify` reads, rebuilt from ONE recorded
    stamp so a rule can be run again on a stored breakdown. Never solved: a
    solved row is left out when the inputs are read (`inputs_from`)."""
    observed_at: datetime
    fixed_at: None = None
    detail_json: None = None


def _freshest(newest: dict, kinds: tuple[str, ...],
              as_of: datetime) -> tuple[bool, int] | None:
    """(is it fresh, age in days) for the best-placed of `kinds`, or None when
    none has a date the freshness rule can age. The verdict is
    `pain_freshness.classify`'s, looked up on the module at call time."""
    fresh: list[int] = []
    stale: list[int] = []
    for kind in kinds:
        seen = _moment(newest.get(kind))
        if seen is None:
            continue
        got = pain_freshness.classify(_Sighting(seen), now=as_of)
        if got.verdict == pain_freshness.FRESH_UNSOLVED:
            fresh.append(got.age_days or 0)
        elif got.verdict == pain_freshness.STALE:
            stale.append(got.age_days or 0)
        # future-dated or undated: not an observation that can be aged.
    if fresh:
        return True, min(fresh)
    if stale:
        return False, min(stale)
    return None


def rule_live_evidence(inputs: dict) -> Outcome:
    """Unsolved observations in `lead_evidence`: for the problem kinds and for
    the timing kinds, the most recent sighting, judged fresh or stale by
    `pain_freshness.classify` at `as_of`. Fresh scores; stale scores nothing
    and says so."""
    as_of = _moment(inputs.get("as_of"))
    newest = inputs.get("newest")
    newest = newest if isinstance(newest, dict) else {}
    if as_of is None:
        return 0, False, "No scoring moment recorded: evidence cannot be aged"
    points, parts = 0, []
    for label, kinds, worth in (("live problem", PROBLEM_KINDS, PROBLEM_FRESH_POINTS),
                                ("timing signal", TIMING_KINDS, TIMING_FRESH_POINTS)):
        found = _freshest(newest, kinds, as_of)
        if found is None:
            continue
        is_fresh, days = found
        points += worth if is_fresh else STALE_POINTS
        parts.append(f"{label}, fresh ({days} days)" if is_fresh
                     else f"{label}, stale ({days} days, not counted)")
    if not parts:
        if newest:
            return 0, False, "Live evidence on file, none of a kind and date this rule scores"
        return 0, False, "No live evidence on file"
    return min(MAX_EVIDENCE, points), True, "; ".join(parts).capitalize()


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
         "unsolved lead_evidence rows: per kind, the most recent sighting of it "
         "still unsolved (pain_freshness.classify)", rule_live_evidence),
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
    Reads no table and changes nothing.

    Each row is put to `pain_freshness.classify`. One it calls `solved` (seen
    fixed, or `still_open` False from its source) is NOT live: it is left out
    of `newest` and of `live_count`. For the rest, the stamp recorded per kind
    is the date that rule aged the row from -- the last time it was seen
    unsolved, which for a re-sighted website problem is later than its
    `observed_at`. A dated row is preferred to a future-dated one."""
    status = lead.status.value if isinstance(lead.status, LeadStatus) else lead.status
    factors = lead.ai_score_factors if isinstance(lead.ai_score_factors, dict) else {}
    reasons = lead.fpta_reasons_json if isinstance(lead.fpta_reasons_json, dict) else {}

    dated: dict[str, datetime] = {}
    undatable: dict[str, datetime] = {}
    live_count = 0
    for row in live_evidence:
        got = pain_freshness.classify(row, now=now)
        if got.verdict == pain_freshness.SOLVED:
            continue
        live_count += 1
        if got.seen_at is None:
            continue                      # no date anybody stands behind
        ages = got.verdict in (pain_freshness.FRESH_UNSOLVED, pain_freshness.STALE)
        into = dated if ages else undatable
        if row.kind not in into or got.seen_at > into[row.kind]:
            into[row.kind] = got.seen_at
    chosen = {**undatable, **dated}
    newest = {kind: _stamp(chosen[kind]) for kind in sorted(chosen)}

    return {
        RULE_EMAIL: {"status": status, "has_email": bool((lead.email or "").strip())},
        RULE_TITLE: {"title": lead.title},
        RULE_INDUSTRY: {"industry_match": factors.get("industry_match")},
        RULE_FPTA: {"dimensions": {
            name: {"score": getattr(lead, f"fpta_{name}"),
                   "evidence": _dimension_evidence(name, reasons.get(name))}
            for name in fpta_scoring.DIMENSIONS}},
        RULE_EVIDENCE: {"as_of": _stamp(now), "live_count": live_count,
                        "newest": newest},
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
