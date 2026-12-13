"""Run Pipeline v2: one module's REAL output fed into the next.

Each of these modules has a test file of its own, and each passed alone while
the chain was broken: `website_problems` recorded a re-sighting that
`pain_freshness` did not read, the scoring gate used a different window and a
different idea of "solved" from the freshness reader, and two job posts from
one board on one day collapsed into one evidence row. Nothing here builds an
evidence row by hand where a module exists to build it.

    website_problems.detect -> .reconcile -> lead_evidence rows
        -> pain_freshness.lead_verdict / scoring_gate.score_lead
        -> gate_verifier.review
    job_posts.evidence_fields -> lead_evidence.record
        -> pain_freshness / scoring_gate

Offline: SQLite, no network, no model (`use_model=False`). Every `now` and
every `observed_at` is handed in (M-69); `recorded_at`, the only timestamp a
module stamps for itself, is compared with nothing. Synthetic names and
reserved domains only (R-S5).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from app.db import models as m
from app.services import gate_verifier as gv
from app.services import job_posts as jp
from app.services import lead_evidence as le
from app.services import lead_source_catalog
from app.services import pain_freshness as pf
from app.services import scoring_gate as sg
from app.services import website_problems as wp

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)

#: A home page with a title, a description, a phone and a call to book, served
#: over plain http with no viewport: exactly two checks answer `found`.
PAGE = ("<html><head><title>Sample Contracting</title>"
        '<meta name="description" content="Heating and cooling, synthetic."></head>'
        "<body><p>" + "Synthetic filler sentence about heating and cooling work. " * 8
        + '</p><a href="tel:+15550100">Call us</a> to book now. '
        f"&copy; {NOW.year} Sample Contracting</body></html>")
FOUND_KINDS = {"no_https", "no_mobile_viewport"}


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


@pytest.fixture()
def world(db_session):
    user = m.User(email="owner@example.com", email_verified=True)
    db_session.add(user)
    db_session.flush()
    product = m.Product(user_id=user.id, name="P", description="d", type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(strategy)
    db_session.commit()
    return SimpleNamespace(db=db_session, user=user, strategy=strategy)


def _lead(world, **over):
    fields = dict(strategy_id=world.strategy.id, source="dataset",
                  external_id=uuid.uuid4().hex, full_name="Sample Prospect", title="Owner",
                  company="Sample Contracting",
                  email=f"prospect-{uuid.uuid4().hex[:8]}@example.com",
                  status=m.LeadStatus.VERIFIED)
    fields.update(over)
    lead = m.Lead(**fields)
    world.db.add(lead)
    world.db.commit()
    return lead


def _read_site(world, lead, at: datetime, html: str = PAGE) -> dict:
    """One reading of the lead's site: the real detector, the real reconciler."""
    findings = wp.detect(wp.page_from_html(html, final_url="http://sample.example/"), now=at)
    assert {f.kind for f in findings if f.outcome == wp.FOUND} == FOUND_KINDS
    return wp.reconcile(world.db, lead, findings, observed_at=at,
                        owner_user_id=world.user.id)


def _evidence_rule(result) -> sg.RuleResult:
    return next(r for r in result.rules if r.rule_id == sg.RULE_EVIDENCE)


def _rows(world, lead) -> list[m.LeadEvidence]:
    return list(world.db.execute(
        sa.select(m.LeadEvidence).where(m.LeadEvidence.lead_id == lead.id)
        .order_by(m.LeadEvidence.source)).scalars().all())


# --------------------------------------------------------------------------
# 1. A website problem seen again is a LIVE pain, not a stale one
# --------------------------------------------------------------------------

def test_a_problem_first_seen_100_days_ago_and_seen_again_today_moves_the_lead_forward(world):
    lead = _lead(world)
    first = _read_site(world, lead, _ago(100))
    assert first["new"] == 2

    # Control: with only the old reading on record the pain IS stale.
    before = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.user.id)
    assert (before.decision, before.reason) == (pf.HOLD_BACK, pf.REASON_ALL_STALE)

    again = _read_site(world, lead, NOW)            # the clock is 100 days on
    assert (again["new"], again["still_open"]) == (0, 2)

    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.user.id)
    assert (got.decision, got.reason) == (pf.ADVANCE, pf.REASON_FRESH)
    assert len(got.items) == 2
    for item in got.items:
        assert item.verdict == pf.FRESH_UNSOLVED
        assert item.aged_from == pf.AGED_FROM_LAST_SEEN       # says which date it used
        assert item.age_days == 0
        assert item.first_seen_at == _ago(100)                # first sighting kept
    # ... and the stored rows still carry the FIRST sighting as their date.
    assert {row.observed_at.replace(tzinfo=timezone.utc) for row in _rows(world, lead)} == {
        _ago(100)}


def test_the_reconciler_writes_the_key_the_freshness_reader_reads(world):
    lead = _lead(world)
    _read_site(world, lead, _ago(100))
    _read_site(world, lead, _ago(3))
    assert wp.LAST_SEEN_KEY == pf.LAST_SEEN_KEY == "last_seen_at"
    for row in _rows(world, lead):
        assert row.detail_json[pf.LAST_SEEN_KEY] == _ago(3).isoformat()


def test_a_problem_seen_fixed_on_the_second_reading_is_solved_for_both_readers(world):
    lead = _lead(world)
    _read_site(world, lead, _ago(100))
    fixed_page = PAGE.replace("<head>", '<head><meta name="viewport" content="width=device-width">')
    findings = wp.detect(wp.page_from_html(fixed_page, final_url="https://sample.example/"),
                         now=NOW)
    counts = wp.reconcile(world.db, lead, findings, observed_at=NOW,
                          owner_user_id=world.user.id)
    assert counts["fixed"] == 2
    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.user.id)
    assert (got.decision, got.reason) == (pf.HOLD_BACK, pf.REASON_ALL_SOLVED)
    rule = _evidence_rule(sg.score_lead(world.db, lead.id, world.user, NOW))
    assert (rule.points, rule.evidence) == (0, False)


# --------------------------------------------------------------------------
# 2. The gate and the freshness reader AGREE
# --------------------------------------------------------------------------

def _closed_post(days: float = 5) -> jp.JobPost:
    return jp.JobPost(title="Service Technician", posted_at=_ago(days),
                      date_basis=jp.BASIS_EMPLOYER, source="greenhouse", still_open=False,
                      url="https://boards.greenhouse.io/sampleexample/jobs/1")


def test_a_120_day_pain_and_a_closed_job_post_score_nothing_and_hold_the_lead_back(world):
    lead = _lead(world)
    le.record(world.db, lead, kind=le.PAIN, source=le.SOURCE_OPERATOR,
              observed_at=_ago(120), now=NOW)
    le.record(world.db, lead, now=NOW, **jp.evidence_fields(_closed_post()))

    verdict = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.user.id)
    assert (verdict.decision, verdict.reason) == (pf.HOLD_BACK, pf.REASON_ALL_STALE)
    assert verdict.counts[pf.STALE] == 1 and verdict.counts[pf.SOLVED] == 1

    rule = _evidence_rule(sg.score_lead(world.db, lead.id, world.user, NOW))
    assert rule.points == 0
    assert "stale" in rule.reason.lower()


def test_the_gate_and_the_reader_draw_the_fresh_line_on_the_same_day(world):
    """89 days: fresh for both. 90 days: fresh for neither. One rule, one window."""
    for days, fresh in ((89, True), (90, False), (120, False), (179, False)):
        lead = _lead(world)
        le.record(world.db, lead, kind=le.PAIN, source=le.SOURCE_OPERATOR,
                  observed_at=_ago(days), now=NOW)
        verdict = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.user.id)
        rule = _evidence_rule(sg.score_lead(world.db, lead.id, world.user, NOW))
        assert (verdict.decision == pf.ADVANCE) is fresh, days
        assert (rule.points > 0) is fresh, days


def test_the_gate_calls_the_freshness_rule_it_does_not_copy_it(world, monkeypatch):
    lead = _lead(world)
    le.record(world.db, lead, kind=le.PAIN, source=le.SOURCE_OPERATOR,
              observed_at=_ago(1), now=NOW)
    assert _evidence_rule(sg.score_lead(world.db, lead.id, world.user, NOW)).points == 10
    real = pf.classify

    def never_fresh(row, *, now, **kw):
        got = real(row, now=now, **kw)
        return pf.Classification(**{**got.__dict__, "verdict": pf.STALE})

    monkeypatch.setattr(pf, "classify", never_fresh)
    assert _evidence_rule(sg.score_lead(world.db, lead.id, world.user, NOW)).points == 0


def test_the_kinds_are_one_list_and_the_overlap_is_stated():
    """A problem for the gate is a pain for the reader. `hiring_signal` is the
    ONE kind that is both a pain (it can move a lead forward) and, for the
    gate's points, a timing signal -- and the gate says so by name."""
    assert set(sg.PROBLEM_KINDS) <= set(pf.PAIN_KINDS)
    assert sg.PAIN_AND_TIMING_KINDS == (le.HIRING_SIGNAL,)
    assert set(pf.PAIN_KINDS) == set(sg.PROBLEM_KINDS) | set(sg.PAIN_AND_TIMING_KINDS)
    assert set(sg.PAIN_AND_TIMING_KINDS) <= set(sg.TIMING_KINDS)
    assert sg.EVIDENCE_FRESH_DAYS == pf.FRESH_WINDOW_DAYS == 90


# --------------------------------------------------------------------------
# 3. Owner decisions, 2026-12-13
# --------------------------------------------------------------------------

def test_a_website_finding_counts_toward_the_score_through_its_evidence_row(world):
    """(a) Website findings DO count. They reach the gate as `lead_evidence`
    rows written by `website_problems.reconcile` -- never from the website
    reader's stored record, which this lead does not even have."""
    lead = _lead(world)
    assert "website" not in (lead.enrichment_json or {})
    bare = _evidence_rule(sg.score_lead(world.db, lead.id, world.user, NOW))
    assert (bare.points, bare.evidence) == (0, False)
    _read_site(world, lead, _ago(2))
    rule = _evidence_rule(sg.score_lead(world.db, lead.id, world.user, NOW))
    assert rule.points == sg.PROBLEM_FRESH_POINTS == 10
    assert list(rule.inputs["newest"]) == [le.WEBSITE_PROBLEM]


def test_a_lead_with_no_recorded_pain_moves_forward(world):
    """(b) The owner's decision: nothing on record is not a reason to stop."""
    got = pf.lead_verdict(world.db, _lead(world), now=NOW, owner_user_id=world.user.id)
    assert (got.decision, got.reason) == (pf.ADVANCE, pf.REASON_NO_EVIDENCE)


def test_the_asserted_owner_title_keeps_full_title_points(world):
    """(c) The owner's decision: an open-data lead's asserted title "Owner"
    scores as a real owner's. Pinned so a later change has to be a decision."""
    assert lead_source_catalog.ASSUMED_OWNER_TITLE == "Owner"
    lead = _lead(world, title=lead_source_catalog.ASSUMED_OWNER_TITLE)
    result = sg.score_lead(world.db, lead.id, world.user, NOW)
    title = next(r for r in result.rules if r.rule_id == sg.RULE_TITLE)
    assert (title.points, title.evidence) == (sg.MAX_TITLE, True)


# --------------------------------------------------------------------------
# 4. Job posts -> evidence rows -> both readers
# --------------------------------------------------------------------------

def _post(title: str, n: int, **over) -> jp.JobPost:
    fields = dict(title=title, posted_at=_ago(10), date_basis=jp.BASIS_EMPLOYER,
                  source="greenhouse", still_open=True,
                  url=f"https://boards.greenhouse.io/sampleexample/jobs/{n}")
    fields.update(over)
    return jp.JobPost(**fields)


def test_two_posts_from_one_board_on_one_day_are_two_rows(world):
    lead = _lead(world)
    posts = (_post("Service Technician", 1), _post("Dispatcher", 2))
    for post in posts:
        le.record(world.db, lead, now=NOW, **jp.evidence_fields(post))
    rows = _rows(world, lead)
    assert len(rows) == 2
    assert {row.summary for row in rows} == {"Service Technician", "Dispatcher"}
    assert {row.observed_at.replace(tzinfo=timezone.utc) for row in rows} == {_ago(10)}
    for row in rows:
        assert len(row.source) <= m.LeadEvidence.source.type.length
        assert jp.provider_of(row.source) == "greenhouse" == row.detail_json["provider"]
    # The same posting read again on a later run is still ONE row.
    le.record(world.db, lead, now=NOW, **jp.evidence_fields(posts[0]))
    assert len(_rows(world, lead)) == 2

    verdict = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.user.id)
    assert verdict.decision == pf.ADVANCE and verdict.counts[pf.FRESH_UNSOLVED] == 2
    rule = _evidence_rule(sg.score_lead(world.db, lead.id, world.user, NOW))
    assert rule.points == sg.TIMING_FRESH_POINTS


def test_one_open_and_one_closed_post_on_the_same_day_keep_their_own_answers(world):
    """Before the fix the second write REPLACED the first row's detail, so a
    closed post could erase an open one (or the reverse)."""
    lead = _lead(world)
    le.record(world.db, lead, now=NOW, **jp.evidence_fields(_post("Installer", 1)))
    le.record(world.db, lead, now=NOW,
              **jp.evidence_fields(_post("Estimator", 2, still_open=False)))
    verdict = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.user.id)
    assert verdict.counts[pf.FRESH_UNSOLVED] == 1 and verdict.counts[pf.SOLVED] == 1
    assert verdict.decision == pf.ADVANCE


# --------------------------------------------------------------------------
# 5. The gate's real breakdown passes the verifier's re-check
# --------------------------------------------------------------------------

def test_a_real_breakdown_is_consistent_for_the_verifier(world):
    lead = _lead(world)
    _read_site(world, lead, _ago(100))
    _read_site(world, lead, NOW)
    le.record(world.db, lead, now=NOW, **jp.evidence_fields(_post("Installer", 1)))
    le.record(world.db, lead, now=NOW, **jp.evidence_fields(_closed_post()))
    payload = sg.score_lead(world.db, lead.id, world.user, NOW).to_json()
    assert sg.recompute(payload) == []
    rule = next(r for r in payload["rules"] if r["rule_id"] == sg.RULE_EVIDENCE)
    assert rule["points"] == sg.PROBLEM_FRESH_POINTS + sg.TIMING_FRESH_POINTS == 15
    result = gv.review(payload, use_model=False)
    assert result.outcome == gv.OUTCOME_NOT_VERIFIED          # consistent; the gate stands
    assert result.gate_problems == ()
    assert result.final == payload

    # ... and a breakdown whose points do not follow from its inputs is caught.
    broken = sg.score_lead(world.db, lead.id, world.user, NOW).to_json()
    next(r for r in broken["rules"] if r["rule_id"] == sg.RULE_EVIDENCE)["points"] = 3
    assert gv.review(broken, use_model=False).outcome == gv.OUTCOME_GATE_WRONG
