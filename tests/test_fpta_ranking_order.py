"""F-P-T-A scoring must happen BEFORE the ranking it exists to drive.

`outreach_segment._rank` orders candidates by `lead.fpta_overall`, NULL last,
and `fpta_scoring.score_for_enrollment` is called from
`sequence_engine.enroll_leads` -- after the enrollment has been decided, as its
own docstring says. So on every sweep the ranker read `None` for every
candidate, every lead tied, and the order collapsed to arrival order; the score
then landed on the leads that had already been picked arbitrarily. The score
never influenced the selection it was built for (GAP-LV-02's neighbourhood,
and the same shape as GAP-UI-01: a working mechanism with no caller).

`score_for_ranking` closes that, and the properties that make it safe to run on
a whole candidate pool are:
  * NO model call -- the deterministic baseline only, so widening scoring from
    "the 50 we picked" to "every candidate" costs nothing and cannot be
    refused by a spend cap,
  * a score a person has already seen is never overwritten,
  * the model pass still happens at enrollment, upgrading a baseline-only
    score, so ranking cheaply does not mean scoring cheaply.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.db import models as m
from app.services import fpta_scoring, outreach_segment

NOW = datetime(2026, 9, 16, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def leads(db_session, verified_strategy):
    rows = []
    for n, (title, company) in enumerate((
            ("VP of Operations", "Alpha Mechanical"),
            ("Owner", "Beta Plumbing"),
            ("Apprentice", "Gamma Electric"),
    )):
        row = m.Lead(strategy_id=verified_strategy.id, source="dataset",
                     external_id=f"RANK{n}", full_name=f"Lead {n}", title=title,
                     company=company, email=f"lead{n}@example.com",
                     status=m.LeadStatus.VERIFIED)
        db_session.add(row)
        rows.append(row)
    db_session.commit()
    return rows


class TestScoringRunsBeforeRanking:
    def test_every_candidate_is_scored(self, db_session, verified_strategy, leads,
                                       monkeypatch):
        monkeypatch.setattr(fpta_scoring, "_model_pass",
                            lambda *a, **k: pytest.fail("ranking must not call the model"))
        assert all(lead.fpta_overall is None for lead in leads)
        scored = outreach_segment.score_for_ranking(db_session, leads)
        assert scored == 3
        for lead in leads:
            db_session.refresh(lead)
            assert lead.fpta_overall is not None
            assert lead.fpta_method == "heuristic"

    def test_the_ranking_then_follows_the_score(self, db_session, verified_strategy,
                                                leads, monkeypatch):
        monkeypatch.setattr(fpta_scoring, "_model_pass",
                            lambda *a, **k: pytest.fail("ranking must not call the model"))
        outreach_segment.score_for_ranking(db_session, leads)
        ordered = outreach_segment._rank(leads)
        scores = [lead.fpta_overall for lead in ordered]
        assert scores == sorted(scores, reverse=True), scores
        assert not any(lead.fpta_overall is None for lead in ordered)

    def test_a_score_a_person_has_seen_is_not_overwritten(self, db_session, leads,
                                                          monkeypatch):
        monkeypatch.setattr(fpta_scoring, "_model_pass", lambda *a, **k: {})
        leads[0].fpta_overall = 91
        leads[0].fpta_scored_at = NOW
        leads[0].fpta_method = "model"
        db_session.commit()
        outreach_segment.score_for_ranking(db_session, leads)
        db_session.refresh(leads[0])
        assert leads[0].fpta_overall == 91
        assert leads[0].fpta_method == "model"

    def test_it_never_raises(self, db_session, leads, monkeypatch):
        """Selection has to proceed even if scoring breaks."""
        monkeypatch.setattr(fpta_scoring, "score_leads",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        assert outreach_segment.score_for_ranking(db_session, leads) == 0


class TestTheModelPassStillHappens:
    def test_enrollment_upgrades_a_baseline_only_score(self, db_session, verified_strategy,
                                                       leads, monkeypatch):
        """Ranking cheaply must not mean the model never scores: a lead whose
        stored score is baseline-only is still refined once it is enrolled."""
        monkeypatch.setattr(fpta_scoring, "_model_pass",
                            lambda *a, **k: pytest.fail("not for the ranking pass"))
        outreach_segment.score_for_ranking(db_session, leads)
        for lead in leads:
            db_session.refresh(lead)
            assert lead.fpta_method == "heuristic"

        monkeypatch.setattr(fpta_scoring, "_model_pass", lambda batch, brief, icp: {
            str(lead.id): {"fit": {"score": 88, "reason": "model says so"}}
            for lead, _ in batch})
        upgraded = fpta_scoring.score_for_enrollment(
            db_session, [lead.id for lead in leads], now=NOW)
        assert upgraded == 3, "a baseline-only score must still get the model pass"
