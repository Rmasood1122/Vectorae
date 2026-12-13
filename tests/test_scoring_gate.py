"""The rule-based scoring gate (docs/features/run-pipeline-v2-scoring-gate.md).

P9 of docs/program/run-pipeline-v2/STEPS.yaml: "a rule based gate score every
lead". What is pinned here:

  * every rule's boundaries, and a lead about which nothing is known;
  * an unknown never outranks a known-bad value inside any rule (MEMORY M-53);
  * the breakdown can be re-computed from the inputs it records, which is the
    contract a later verifier audits;
  * a lead of another account answers as missing (R-C4);
  * the gate writes to no table and does not move `Lead.status`;
  * the module imports nothing from the send path, the workers or the model
    client.

Offline: SQLite, no network, a pinned clock (M-69), synthetic names and
`example.com` only (R-S5).
"""

from __future__ import annotations

import ast
import copy
import inspect
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db import models as m
from app.db.base import Base
from app.services import auth as auth_svc
from app.services import fpta_scoring
from app.services import lead_evidence as le
from app.services import lead_scoring
from app.services import pain_freshness
from app.services import scoring_gate as sg

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
STAMP = "2026-12-13T09:00:00+00:00"


def _rule(result: sg.GateResult, rule_id: str) -> sg.RuleResult:
    return next(r for r in result.rules if r.rule_id == rule_id)


def _iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


# --------------------------------------------------------------------------
# The shape of the gate
# --------------------------------------------------------------------------

def test_the_rules_add_up_to_one_hundred_and_have_unique_ids():
    ids = [rule.rule_id for rule in sg.RULES]
    assert len(ids) == len(set(ids)) == 5
    assert sum(rule.max_points for rule in sg.RULES) == sg.MAX_TOTAL == 95
    assert 0 < sg.PASS_THRESHOLD <= sg.MAX_TOTAL
    assert sg.FLAG_DEFAULT is False


def test_a_lead_with_nothing_known_is_scored_zero_with_a_reason_per_rule():
    """Every lead gets a result. Nothing known is zero points on every rule,
    each one saying it had no evidence and why -- never a silent default."""
    lead = m.Lead(id=uuid.uuid4(), source="manual", status=m.LeadStatus.SOURCED)
    result = sg.evaluate(lead, [], NOW)
    assert result.total == 0
    assert result.passed is False
    assert [r.rule_id for r in result.rules] == [rule.rule_id for rule in sg.RULES]
    for rule in result.rules:
        assert rule.points == 0
        assert rule.evidence is False
        assert rule.reason.strip()
    payload = result.to_json()
    assert payload["unknown_rules"] == [rule.rule_id for rule in sg.RULES]
    json.dumps(payload)                     # JSON-safe as it stands


# --------------------------------------------------------------------------
# Rule boundaries
# --------------------------------------------------------------------------

@pytest.mark.parametrize("inputs, points, evidence", [
    ({"status": "verified", "has_email": True}, 25, True),
    ({"status": "flagged", "has_email": True}, 10, True),
    ({"status": "dropped", "has_email": True}, 0, True),
    ({"status": "dropped", "has_email": False}, 0, True),
    ({"status": "email_found", "has_email": True}, 0, False),
    ({"status": "sourced", "has_email": False}, 0, False),
    ({"status": "verified", "has_email": False}, 0, False),
    ({"status": "contacted", "has_email": True}, 0, False),
    ({"status": None, "has_email": False}, 0, False),
])
def test_email_verification_rule(inputs, points, evidence):
    got = sg.rule_email_verification(inputs)
    assert (got[0], got[1]) == (points, evidence)
    assert got[2]


@pytest.mark.parametrize("title, points, evidence", [
    ("Owner", 15, True),
    ("Co-Founder and CEO", 15, True),
    ("Director of Operations", 12, True),
    ("Service Manager", 8, True),
    ("Dispatcher", 5, True),
    ("", 0, False),
    ("   ", 0, False),
    (None, 0, False),
])
def test_title_rule(title, points, evidence):
    got = sg.rule_title({"title": title})
    assert (got[0], got[1]) == (points, evidence)
    assert got[2]


def test_the_title_rule_never_asks_lead_scoring_about_a_missing_title(monkeypatch):
    """`lead_scoring.seniority(None)` answers 0.4, above a known junior title's
    0.3 (M-53). The gate reuses the function for a title it HAS and never for
    one it has not, so that inversion cannot reach a gate score."""
    asked = []
    real = lead_scoring.seniority

    def spy(title):
        asked.append(title)
        return real(title)

    monkeypatch.setattr(lead_scoring, "seniority", spy)
    sg.rule_title({"title": None})
    sg.rule_title({"title": "  "})
    assert asked == []
    sg.rule_title({"title": "Dispatcher"})
    assert asked == ["Dispatcher"]


@pytest.mark.parametrize("value, points, evidence", [
    (1.0, 15, True),
    (0.75, 11, True),
    (0.15, 0, True),       # their industry is on file and is not the ICP's
    (0.0, 0, True),
    (0.5, 0, False),       # lead_scoring's "nothing to go on"
    (None, 0, False),
    ("high", 0, False),
    (True, 0, False),
])
def test_industry_rule(value, points, evidence):
    got = sg.rule_industry({"industry_match": value})
    assert (got[0], got[1]) == (points, evidence)
    assert got[2]


def _dims(**scores) -> dict:
    """{dimension: {"score": n, "evidence": bool}} from fit=(n, bool) pairs."""
    out = {name: {"score": None, "evidence": None} for name in fpta_scoring.DIMENSIONS}
    for name, (score, evidence) in scores.items():
        out[name] = {"score": score, "evidence": evidence}
    return {"dimensions": out}


@pytest.mark.parametrize("inputs, points, evidence", [
    (_dims(fit=(100, True), problem=(100, True), timing=(100, True), access=(100, True)),
     25, True),
    (_dims(fit=(100, True)), 7, True),                       # 0.30 x 100 -> 30 -> 7.5 -> 7
    (_dims(fit=(100, False), problem=(100, False)), 0, False),   # floors do not count
    (_dims(fit=(100, None), access=(60, True)), 3, True),    # 0.20 x 60 -> 12 -> 3
    (_dims(fit=(0, True)), 0, True),                         # measured, and bad
    (_dims(), 0, False),
    ({"dimensions": {}}, 0, False),
    ({}, 0, False),
])
def test_fpta_rule(inputs, points, evidence):
    got = sg.rule_fpta(inputs)
    assert (got[0], got[1]) == (points, evidence)
    assert got[2]


def _ev(**newest) -> dict:
    return {"as_of": STAMP, "live_count": len(newest), "newest": newest}


# REQUIREMENT CHANGED (M-62), review fix 2: the gate no longer has a window of
# its own. It used to call 180 days (inclusive) fresh and give a stale problem
# 3 and a stale timing signal 1, while `pain_freshness` -- the owner's
# "< 90 days is correct" -- called the same row stale and held the lead back.
# Now the verdict is `pain_freshness.classify`'s: STRICTLY under 90 days is
# fresh, and stale scores nothing. The four rows marked "was" are the ones
# whose expected points changed for that reason and no other.
@pytest.mark.parametrize("inputs, points, evidence", [
    (_ev(), 0, False),
    (_ev(pain=_iso(1)), 10, True),
    (_ev(website_problem=_iso(sg.EVIDENCE_FRESH_DAYS - 1)), 10, True),    # the last fresh day
    (_ev(website_problem=_iso(sg.EVIDENCE_FRESH_DAYS)), 0, True),         # was 10: on the edge
    (_ev(website_problem=_iso(sg.EVIDENCE_FRESH_DAYS + 1)), 0, True),     # was 3
    (_ev(website_problem=_iso(180)), 0, True),                            # the old window
    (_ev(hiring_signal=_iso(2)), 5, True),
    (_ev(news=_iso(400)), 0, True),                                       # was 1
    (_ev(pain=_iso(3), funding=_iso(3)), 15, True),
    (_ev(pain=_iso(900), funding=_iso(3)), 5, True),                      # was 8
    (_ev(pain=_iso(900), website_problem=_iso(3)), 10, True),             # the newest counts
    (_ev(tech_stack=_iso(1)), 0, False),                                  # not a scored kind
    (_ev(pain=_iso(-5)), 0, False),                                       # dated after as_of
    ({"as_of": STAMP, "live_count": 1, "newest": {"pain": "not a date"}}, 0, False),
])
def test_live_evidence_rule(inputs, points, evidence):
    got = sg.rule_live_evidence(inputs)
    assert (got[0], got[1]) == (points, evidence)
    assert got[2]


def test_the_gate_has_no_window_of_its_own():
    assert sg.EVIDENCE_FRESH_DAYS == pain_freshness.FRESH_WINDOW_DAYS == 90
    assert sg.STALE_POINTS == 0
    assert not hasattr(sg, "PROBLEM_STALE_POINTS") and not hasattr(sg, "TIMING_STALE_POINTS")
    stale = sg.rule_live_evidence(_ev(pain=_iso(120)))
    assert stale[0] == 0 and "stale (120 days, not counted)" in stale[2].lower()


def test_a_row_its_source_reports_closed_is_not_live_evidence():
    """`still_open` False is `solved` for `pain_freshness`; the gate used to
    score it as a fresh timing signal. Also: `fixed_at`, and a re-sighting."""
    lead = SimpleNamespace(id=uuid.uuid4(), status=m.LeadStatus.VERIFIED, email="p@example.com",
                           title="Owner", ai_score_factors=None, fpta_reasons_json=None,
                           fpta_fit=None, fpta_problem=None, fpta_timing=None,
                           fpta_access=None)

    def row(kind, days, detail=None, fixed=None):
        return SimpleNamespace(id=uuid.uuid4(), lead_id=lead.id, kind=kind, source="s",
                               observed_at=NOW - timedelta(days=days), fixed_at=fixed,
                               detail_json=detail)

    rows = [row(le.HIRING_SIGNAL, 3, {"date_basis": "employer_posted", "still_open": False}),
            row(le.PAIN, 2, fixed=NOW),
            row(le.WEBSITE_PROBLEM, 300, {"last_seen_at": (NOW - timedelta(days=4)).isoformat()}),
            row(le.NEWS, 500)]
    result = sg.evaluate(lead, rows, NOW)
    rule = _rule(result, sg.RULE_EVIDENCE)
    assert rule.inputs["live_count"] == 2                 # the closed and the fixed are out
    assert rule.inputs["newest"] == {
        le.NEWS: (NOW - timedelta(days=500)).isoformat(),
        # The LAST unsolved sighting, not the first one 300 days ago.
        le.WEBSITE_PROBLEM: (NOW - timedelta(days=4)).isoformat()}
    assert rule.points == 10
    assert sg.recompute(result.to_json()) == []


def test_the_pass_threshold_boundary():
    """One point under the threshold fails, the threshold itself passes."""
    base = {
        sg.RULE_EMAIL: {"status": "verified", "has_email": True},            # 25
        sg.RULE_TITLE: {"title": "Owner"},                                   # 15
        sg.RULE_INDUSTRY: {"industry_match": None},
        sg.RULE_FPTA: _dims(),
        sg.RULE_EVIDENCE: _ev(pain=_iso(1)),                                 # 10
    }
    assert sg.PASS_THRESHOLD == 50
    at = sg.score("lead-a", base, NOW)
    assert (at.total, at.passed) == (50, True)
    under = copy.deepcopy(base)
    under[sg.RULE_EVIDENCE] = _ev(pain=_iso(sg.EVIDENCE_FRESH_DAYS + 1), hiring_signal=_iso(1))
    below = sg.score("lead-a", under, NOW)
    # REQUIREMENT CHANGED (M-62), review fix 2: a stale problem scored 3, so
    # this total was 48. Stale now scores nothing: 25 + 15 + 0 + 5 = 45, still
    # under the threshold, which is what the line is for.
    assert (below.total, below.passed) == (45, False)
    over = copy.deepcopy(base)
    over[sg.RULE_INDUSTRY] = {"industry_match": 1.0}
    assert sg.score("lead-a", over, NOW).total == 65


# --------------------------------------------------------------------------
# Unknown never outranks known-bad
# --------------------------------------------------------------------------

UNKNOWN_AND_KNOWN = {
    "email_verification": ({"status": "email_found", "has_email": True},
                           [{"status": "dropped", "has_email": True},
                            {"status": "flagged", "has_email": True},
                            {"status": "verified", "has_email": True}]),
    "title": ({"title": None}, [{"title": "Dispatcher"}, {"title": "Intern"},
                                {"title": "Owner"}]),
    "industry": ({"industry_match": 0.5}, [{"industry_match": 0.15},
                                           {"industry_match": 0.75},
                                           {"industry_match": 1.0}]),
    "fpta": (_dims(fit=(40, False), problem=(25, False), timing=(30, False)),
             [_dims(fit=(5, True)), _dims(fit=(0, True), problem=(0, True)),
              _dims(fit=(90, True))]),
    "live_evidence": (_ev(), [_ev(pain=_iso(2000)), _ev(news=_iso(2000)),
                              _ev(pain=_iso(1))]),
}


def test_the_table_below_covers_every_rule():
    assert set(UNKNOWN_AND_KNOWN) == {rule.rule_id for rule in sg.RULES}


@pytest.mark.parametrize("rule", sg.RULES, ids=lambda rule: rule.rule_id)
def test_an_unknown_never_outranks_a_known_value(rule):
    """M-53, inside this gate: missing data scores the rule's minimum, so a
    lead we know something bad about is never placed below one we know nothing
    about by that rule."""
    unknown, knowns = UNKNOWN_AND_KNOWN[rule.rule_id]
    points, evidence, _ = rule.fn(unknown)
    assert evidence is False
    assert points == 0
    for known in knowns:
        known_points, known_evidence, _ = rule.fn(known)
        assert known_evidence is True
        assert known_points >= points


def test_a_floor_fit_does_not_outrank_a_measured_low_fit():
    """F-P-T-A's own floor for 'nothing on file' is 40 (`NEUTRAL`). Counted as
    given, a lead with no title, industry or headcount would outscore one
    measured at 10. The gate counts only dimensions recorded as evidence."""
    floor = sg.rule_fpta(_dims(fit=(40, False), access=(45, True)))
    measured = sg.rule_fpta(_dims(fit=(10, True), access=(45, True)))
    assert measured[0] >= floor[0]


# --------------------------------------------------------------------------
# Fixtures on the database
# --------------------------------------------------------------------------

def _account(db, email):
    user = m.User(email=email, email_verified=True,
                  password_hash=auth_svc.hash_password("Scoring-1!"))
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name="P", description="d", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    lead = m.Lead(
        strategy_id=strategy.id, source="apollo", external_id=uuid.uuid4().hex,
        full_name="Sample Prospect", email=f"prospect@{email.split('@')[1]}",
        title="Owner", company="Sample Contracting", status=m.LeadStatus.VERIFIED,
        ai_booking_likelihood=71,
        ai_score_factors={"seniority": 1.0, "industry_match": 1.0, "verification": 1.0,
                          "company_signals": 0.5, "playbook": 0.5, "heuristic": 78},
        fpta_fit=80, fpta_problem=25, fpta_timing=30, fpta_access=45, fpta_overall=47,
        fpta_reasons_json={
            "fit": {"score": 80, "baseline": 80, "evidence": True,
                    "signals": ["Decision-maker title"]},
            "problem": {"score": 25, "baseline": 25, "evidence": False,
                        "signals": [fpta_scoring.NO_PROBLEM_EVIDENCE]},
            # An older row: no `evidence` key, so it is derived from the signals.
            "timing": {"score": 30, "baseline": 30,
                       "signals": [fpta_scoring.NO_TIMING_EVIDENCE]},
            "access": {"score": 45, "baseline": 45,
                       "signals": ["Verified email address"]},
        },
        enrichment_json={"website": {"status": "ok", "reason": "",
                                     "fetched_at": "2026-12-12T08:00:00+00:00"}},
    )
    db.add(lead)
    db.commit()
    return user, strategy, lead


@pytest.fixture()
def two(db_session):
    return _account(db_session, "owner@example.com"), _account(db_session, "other@example.com")


def _evidence(db, lead):
    le.record(db, lead, kind=le.WEBSITE_PROBLEM, source=le.SOURCE_WEBSITE,
              observed_at=NOW - timedelta(days=10), summary="No booking form", now=NOW)
    old = le.record(db, lead, kind=le.HIRING_SIGNAL, source=le.SOURCE_WEBSITE,
                    observed_at=NOW - timedelta(days=3), summary="Hiring a technician", now=NOW)
    le.mark_fixed(db, old, now=NOW)       # seen to be put right: no longer live


def test_a_full_lead_end_to_end(db_session, two):
    (user, _strategy, lead), _ = two
    _evidence(db_session, lead)
    result = sg.score_lead(db_session, lead.id, user, NOW)
    points = {r.rule_id: r.points for r in result.rules}
    # fit 80 x 0.30 + access 45 x 0.20 = 33 -> 25 x 33 / 100 = 8 (floor);
    # problem and timing sit on their floors and are not counted.
    assert points == {sg.RULE_EMAIL: 25, sg.RULE_TITLE: 15, sg.RULE_INDUSTRY: 15,
                      sg.RULE_FPTA: 8, sg.RULE_EVIDENCE: 10}
    assert result.total == 73
    assert result.max_total == 95
    assert result.passed is True
    assert result.lead_id == str(lead.id)
    # The fixed hiring signal is not live, so it is not in what the rule read.
    assert _rule(result, sg.RULE_EVIDENCE).inputs["newest"] == {
        le.WEBSITE_PROBLEM: (NOW - timedelta(days=10)).isoformat()}
    assert _rule(result, sg.RULE_FPTA).inputs["dimensions"]["timing"]["evidence"] is False
    assert _rule(result, sg.RULE_FPTA).inputs["dimensions"]["access"]["evidence"] is True


def test_the_breakdown_carries_no_address_name_or_summary(db_session, two):
    (user, _strategy, lead), _ = two
    _evidence(db_session, lead)
    text = json.dumps(sg.score_lead(db_session, lead.id, user, NOW).to_json())
    assert "example.com" not in text
    assert "Sample Prospect" not in text
    assert "No booking form" not in text


def test_the_stored_site_record_feeds_no_rule(db_session, two):
    """A standing decision, pinned by tests/test_lead_website.py
    (test_it_is_wired_into_no_prompt_and_no_score): the reader's stored record
    of a company's own site feeds NO score. The gate had a rule that read it;
    the rule was removed. Whatever that record says, the result is the same,
    and the module does not name the reader."""
    (user, _strategy, lead), _ = two
    with_record = sg.score_lead(db_session, lead.id, user, NOW).to_json()
    for record in (None, {"website": {"status": "error", "reason": "network"}}, {}):
        lead.enrichment_json = record
        db_session.commit()
        assert sg.score_lead(db_session, lead.id, user, NOW).to_json() == with_record
    source = inspect.getsource(sg)
    assert "lead_" + "website" not in source
    assert "enrichment_json" not in source


# --------------------------------------------------------------------------
# The contract a verifier audits
# --------------------------------------------------------------------------

def test_the_breakdown_is_recomputable_from_its_recorded_inputs(db_session, two):
    (user, _strategy, lead), _ = two
    _evidence(db_session, lead)
    payload = json.loads(json.dumps(sg.score_lead(db_session, lead.id, user, NOW).to_json()))
    assert sg.recompute(payload) == []
    # Rule by rule, from nothing but what the payload holds.
    by_id = {rule.rule_id: rule for rule in sg.RULES}
    for row in payload["rules"]:
        points, evidence, reason = by_id[row["rule_id"]].fn(row["inputs"])
        assert (points, evidence, reason) == (row["points"], row["evidence"], row["reason"])
        assert row["max_points"] == by_id[row["rule_id"]].max_points
    assert payload["total"] == sum(row["points"] for row in payload["rules"])
    assert payload["passed"] == (payload["total"] >= payload["threshold"])
    assert payload["as_of"] == STAMP


@pytest.mark.parametrize("tamper, needle", [
    (lambda p: p["rules"][0].__setitem__("points", 24), "points"),
    (lambda p: p["rules"][1].__setitem__("evidence", False), "evidence"),
    (lambda p: p["rules"][2].__setitem__("reason", "because"), "reason"),
    (lambda p: p["rules"][1]["inputs"].__setitem__("title", None), "points"),
    (lambda p: p.__setitem__("total", 99), "total"),
    (lambda p: p.__setitem__("passed", False), "passed"),
    (lambda p: p["rules"].pop(), "missing"),
    (lambda p: p["rules"][0].__setitem__("rule_id", "invented"), "unknown rule"),
    (lambda p: p["rules"][3].__setitem__("max_points", 99), "max_points"),
])
def test_recompute_names_a_breakdown_that_does_not_follow_from_its_inputs(
        db_session, two, tamper, needle):
    (user, _strategy, lead), _ = two
    payload = sg.score_lead(db_session, lead.id, user, NOW).to_json()
    tamper(payload)
    problems = sg.recompute(payload)
    assert problems
    assert any(needle in problem for problem in problems)


def test_the_same_inputs_give_the_same_result(db_session, two):
    (user, _strategy, lead), _ = two
    _evidence(db_session, lead)
    first = sg.score_lead(db_session, lead.id, user, NOW).to_json()
    second = sg.score_lead(db_session, lead.id, user, NOW).to_json()
    assert first == second


# --------------------------------------------------------------------------
# Tenancy, and no side effects
# --------------------------------------------------------------------------

def test_another_accounts_lead_answers_as_missing(db_session, two):
    (user, _strategy, lead), (other, _other_strategy, other_lead) = two
    _evidence(db_session, other_lead)
    assert sg.score_lead(db_session, lead.id, user, NOW) is not None
    # R-C4: the other account's lead, and an id that exists nowhere, answer alike.
    assert sg.score_lead(db_session, other_lead.id, user, NOW) is None
    assert sg.load_inputs(db_session, other_lead.id, user, NOW) is None
    assert sg.score_lead(db_session, uuid.uuid4(), user, NOW) is None
    assert sg.score_lead(db_session, other_lead.id, other, NOW).lead_id == str(other_lead.id)
    # The other account's live evidence does not leak into this account's score.
    mine = sg.score_lead(db_session, lead.id, user, NOW)
    assert _rule(mine, sg.RULE_EVIDENCE).inputs["live_count"] == 0


def _snapshot(db) -> dict:
    return {table.name: sorted(repr(tuple(row)) for row in db.execute(select(table)).all())
            for table in Base.metadata.sorted_tables}


def test_the_gate_writes_to_no_table_and_does_not_move_the_status(db_session, two):
    (user, _strategy, lead), (_other, _s, other_lead) = two
    _evidence(db_session, lead)
    lead.status = m.LeadStatus.FLAGGED       # a failing lead is still only scored
    lead.title = None
    db_session.commit()
    before = _snapshot(db_session)
    result = sg.score_lead(db_session, lead.id, user, NOW)
    sg.score_lead(db_session, other_lead.id, user, NOW)
    sg.evaluate(lead, le.live_for_lead(db_session, lead.id), NOW)
    assert result.passed is False
    assert not db_session.new and not db_session.dirty and not db_session.deleted
    db_session.commit()
    db_session.expire_all()
    assert _snapshot(db_session) == before
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED


def test_the_flag_is_off_and_read_defensively(db_session):
    """The flag is not registered in `system_settings.DEFAULTS` by this change
    (a shared file), so `get` raises KeyError for it; that reads as OFF."""
    assert sg.enabled(db_session) is False


# --------------------------------------------------------------------------
# What the module may reach
# --------------------------------------------------------------------------

FORBIDDEN_PREFIXES = ("app.workers", "app.integrations", "app.api", "app.mcp", "celery")
FORBIDDEN_NAMES = frozenset({
    "sequence_engine", "outreach_tasks", "lead_tasks", "email_sender", "smtp_channel",
    "recipient_guards", "send_review", "send_holds", "anthropic_client",
    "message_personalization", "custom_smtp_service", "safe_fetch",
})


def _imported(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return names


def test_the_module_imports_nothing_from_the_send_path_the_workers_or_the_model():
    tree = ast.parse(inspect.getsource(sg))
    imported = _imported(tree)
    assert imported, "the walk found no imports at all"
    for name in imported:
        assert not name.startswith(FORBIDDEN_PREFIXES), name
        assert not (set(name.split(".")) & FORBIDDEN_NAMES), name
    # Nor does it reach the model, or assign a status, through a module it holds.
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not (attributes & (FORBIDDEN_NAMES | {"score_leads", "score_lead", "commit",
                                                  "flush", "add", "delete"}))
    stores = [node for node in ast.walk(tree)
              if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)]
    assert stores == [], "the gate assigns to an attribute; it must only read"
