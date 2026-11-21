"""A floor is not a measurement, and the score must admit which it is.

Spec: docs/features/fpta-evidence.md.

GAP-LV-02: F-P-T-A coverage on the one active strategy was 1 lead in 542,
and that lead scored 38/weak with problem 25 and timing 30 -- the
NO-EVIDENCE FLOORS, not findings. Problem and Timing are 0.50 of the
rubric's weight between them (WEIGHTS), so for a registry lead half the
score is a constant. Fit is barely better: with no title and no headcount
it is 0.40*0 + 0.40*industry + 0.20*0.5, so it cannot exceed 50 however
perfect the match. The ICP therefore cannot be FALSIFIED by the score -- a
wrong ICP and a right one produce the same number.

The numbers are not changed here. What an unscoreable lead *should* score
is a product decision (R-C1); what is fixed is that nothing recorded
whether a dimension rested on evidence or on a floor, so "38" read like a
weak-but-real assessment.

Offline and deterministic (R-G6): SQLite, no model, fixed clock.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest

from app.db import models as m
from app.services import fpta_scoring

NOW = datetime(2026, 11, 21, tzinfo=timezone.utc)
ICP = {"industries": ["fire safety"], "titles": ["Owner"],
       "company_size_ranges": ["11-50"], "keywords": ["inspection"]}
LOGGER = "app.services.fpta_scoring"


def _registry_lead(db_session, strategy, ext="E1", **kw):
    """A shared-dataset lead as the pipeline really builds one: a business
    name, an industry, a city -- no title, no headcount, no posts, no news."""
    defaults = dict(
        strategy_id=strategy.id, source="dataset", external_id=ext,
        full_name="Cool Air Services LLC", title=None,
        company="Cool Air Services LLC", email="info@coolair.test",
        status=m.LeadStatus.FLAGGED,
        enrichment_json={"enrichment": {"organization": {
            "industry": "fire safety", "city": "austin", "country": "US"}}},
    )
    defaults.update(kw)
    lead = m.Lead(**defaults)
    db_session.add(lead)
    db_session.commit()
    return lead


# --------------------------------------------------------------------------
# 1. Each dimension says whether it had anything to go on
# --------------------------------------------------------------------------


class TestHasEvidence:
    def test_a_registry_lead_has_no_problem_evidence(self, db_session, verified_strategy):
        lead = _registry_lead(db_session, verified_strategy)
        _score, signals = fpta_scoring.problem_signals(lead, ICP)

        assert fpta_scoring.has_evidence(fpta_scoring.PROBLEM, signals) is False

    def test_a_registry_lead_has_no_timing_evidence(self, db_session, verified_strategy):
        lead = _registry_lead(db_session, verified_strategy)
        _score, signals = fpta_scoring.timing_signals(lead, ICP, NOW)

        assert fpta_scoring.has_evidence(fpta_scoring.TIMING, signals) is False

    def test_a_real_quote_is_evidence(self, db_session, verified_strategy):
        lead = _registry_lead(db_session, verified_strategy, linkedin_posts_json=[
            {"text": "We are drowning in fire inspection paperwork."}])
        _score, signals = fpta_scoring.problem_signals(lead, ICP)

        assert fpta_scoring.has_evidence(fpta_scoring.PROBLEM, signals) is True

    def test_fit_with_an_industry_is_partial_evidence_not_none(
            self, db_session, verified_strategy):
        """An industry really was matched, so Fit is not evidence-free even
        though the title is missing."""
        lead = _registry_lead(db_session, verified_strategy)
        _score, signals = fpta_scoring.fit_signals(lead, ICP)

        assert "No title on file" in signals
        assert fpta_scoring.has_evidence(fpta_scoring.FIT, signals) is True

    def test_fit_with_nothing_at_all_says_so_plainly(
            self, db_session, verified_strategy):
        """No title, no industry, no headcount: the ICP cannot be applied to
        this lead in any way, and "No title on file" understated that."""
        lead = _registry_lead(db_session, verified_strategy, enrichment_json={})
        _score, signals = fpta_scoring.fit_signals(lead, ICP)

        assert fpta_scoring.NO_FIT_EVIDENCE in signals
        assert fpta_scoring.has_evidence(fpta_scoring.FIT, signals) is False

    def test_access_is_evidence_when_there_is_an_address(
            self, db_session, verified_strategy):
        """Access is the one dimension that is checked, not inferred."""
        lead = _registry_lead(db_session, verified_strategy)
        _score, signals = fpta_scoring.access_signals(lead)

        assert fpta_scoring.has_evidence(fpta_scoring.ACCESS, signals) is True

    def test_access_with_no_channel_at_all_is_not(self, db_session, verified_strategy):
        lead = _registry_lead(db_session, verified_strategy, email=None)
        _score, signals = fpta_scoring.access_signals(lead)

        assert fpta_scoring.has_evidence(fpta_scoring.ACCESS, signals) is False


# --------------------------------------------------------------------------
# 2. The numbers do NOT move
# --------------------------------------------------------------------------


class TestTheScoresAreUnchanged:
    """This change is additive. If it moved a score it would re-rank every
    lead in production, which is not what it is for."""

    def test_the_problem_floor_is_still_25(self, db_session, verified_strategy):
        lead = _registry_lead(db_session, verified_strategy)
        score, _ = fpta_scoring.problem_signals(lead, ICP)

        assert fpta_scoring._pct(score) == 25

    def test_the_timing_floor_is_still_30(self, db_session, verified_strategy):
        lead = _registry_lead(db_session, verified_strategy)
        score, _ = fpta_scoring.timing_signals(lead, ICP, NOW)

        assert fpta_scoring._pct(score) == 30

    def test_an_absent_title_scores_as_an_average_one(
            self, db_session, verified_strategy):
        """0.40*0.4 seniority + 0.40*1.0 industry + 0.20*0.5 size = 0.66.

        Not 0.50: `lead_scoring.seniority` returns **0.4 for an unknown
        title and 0.3 for a known junior one** -- its own comment says
        "slightly above a known junior one" -- so a lead with NO title
        outranks a lead known to be junior, and 0.40 of Fit is carried by a
        person who may not exist. Pinned here so that changing it is a
        deliberate product decision and not a surprise."""
        lead = _registry_lead(db_session, verified_strategy)
        score, _ = fpta_scoring.fit_signals(lead, ICP)

        assert fpta_scoring._pct(score) == 66

        from app.services import lead_scoring
        assert lead_scoring.seniority(None) > lead_scoring.seniority("Intern")


# --------------------------------------------------------------------------
# 3. It reaches the stored score, and the reason says which it is
# --------------------------------------------------------------------------


class TestTheStoredScore:
    def test_every_dimension_records_whether_it_had_evidence(
            self, db_session, verified_strategy):
        verified_strategy.pattern_inputs_json = ICP
        db_session.commit()
        lead = _registry_lead(db_session, verified_strategy)

        fpta_scoring.score_leads(db_session, verified_strategy, [lead],
                                 now=NOW, use_model=False)

        db_session.refresh(lead)
        reasons = lead.fpta_reasons_json
        assert reasons["problem"]["evidence"] is False
        assert reasons["timing"]["evidence"] is False
        assert reasons["access"]["evidence"] is True

    def test_the_reason_for_a_floor_says_it_is_a_floor(
            self, db_session, verified_strategy):
        """"Problem evidence: No visible problem signal." reads like a
        finding. It is a default."""
        entry = {"baseline": 25, "signals": [fpta_scoring.NO_PROBLEM_EVIDENCE]}

        reason = fpta_scoring.heuristic_reason(fpta_scoring.PROBLEM, entry)

        assert "no evidence" in reason.lower()

    def test_a_dimension_with_evidence_reads_as_before(self):
        entry = {"baseline": 70, "signals": ['Said: "drowning in paperwork"']}

        reason = fpta_scoring.heuristic_reason(fpta_scoring.PROBLEM, entry)

        assert "no evidence" not in reason.lower()
        assert "drowning in paperwork" in reason


# --------------------------------------------------------------------------
# 4. An unfalsifiable batch is reported, not silently scored
# --------------------------------------------------------------------------


class TestItIsReported:
    def test_a_batch_scored_entirely_on_floors_logs_a_warning(
            self, db_session, verified_strategy, caplog):
        """GAP-LV-02's actual failure: 541 of 542 leads carried no scoreable
        evidence and the only signal was a number that looked plausible."""
        verified_strategy.pattern_inputs_json = ICP
        db_session.commit()
        leads = [_registry_lead(db_session, verified_strategy, ext=f"W{i}",
                                email=f"info{i}@coolair.test", enrichment_json={})
                 for i in range(3)]

        with caplog.at_level(logging.INFO, logger=LOGGER):
            fpta_scoring.score_leads(db_session, verified_strategy, leads,
                                     now=NOW, use_model=False)

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings, "a batch with no scoreable evidence logged nothing"
        message = warnings[0].getMessage()
        assert "fit" in message and "problem" in message and "timing" in message

    def test_a_batch_with_real_evidence_does_not(
            self, db_session, verified_strategy, caplog):
        verified_strategy.pattern_inputs_json = ICP
        db_session.commit()
        lead = _registry_lead(
            db_session, verified_strategy, title="Owner",
            linkedin_posts_json=[{"text": "drowning in fire inspection paperwork",
                                  "posted_at": "2026-11-20T00:00:00+00:00"}],
            enrichment_json={"enrichment": {"organization": {
                "industry": "fire safety", "estimated_num_employees": 30}}})

        with caplog.at_level(logging.INFO, logger=LOGGER):
            fpta_scoring.score_leads(db_session, verified_strategy, [lead],
                                     now=NOW, use_model=False)

        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
