"""Every F-P-T-A dimension records BOTH scores, not just the one it used.

Spec: docs/features/fpta-both-ways.md.

Before this, a dimension stored the value it used plus a `baseline`, and the
reason belonged to whichever path won: a model row overwrote the
heuristic's reason entirely, so once the model had spoken there was no way
to see what the deterministic evidence had said on its own. `fpta_method`
only said which path won across the whole lead.

Now each dimension carries `heuristic` and `model` side by side with `used`
naming the winner, so the model's adjustment can be compared against the
raw evidence for every lead -- which is what makes a model regression
visible at all.

Backwards compatible on purpose: `score`, `reason`, `signals`, `baseline`
and `evidence` keep their meanings, because the API schema, the MCP tool,
roleplay, meeting_prep and the frontend all read them.

Offline and deterministic (R-G6): SQLite, FakeClaude, fixed clock.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.db import models as m
from app.services import fpta_scoring

NOW = datetime(2026, 11, 21, tzinfo=timezone.utc)
ICP = {"industries": ["fire safety"], "titles": ["Owner"],
       "company_size_ranges": ["11-50"], "keywords": ["inspection"]}


@pytest.fixture()
def scored_strategy(db_session, verified_strategy):
    verified_strategy.pattern_inputs_json = {"icp": ICP}
    db_session.commit()
    return verified_strategy


def _lead(db_session, strategy, ext="B1", **kw):
    defaults = dict(
        strategy_id=strategy.id, source="apollo", external_id=ext,
        full_name="Sara Khan", title="Owner", company="Blaze Safety",
        email=f"{ext.lower()}@blaze.test", status=m.LeadStatus.EMAIL_FOUND,
        enrichment_json={"enrichment": {"organization": {
            "industry": "fire safety", "estimated_num_employees": 30}}},
    )
    defaults.update(kw)
    lead = m.Lead(**defaults)
    db_session.add(lead)
    db_session.commit()
    return lead


class TestWithoutTheModel:
    def test_the_heuristic_is_recorded_and_used(self, db_session, scored_strategy):
        lead = _lead(db_session, scored_strategy)

        fpta_scoring.score_leads(db_session, scored_strategy, [lead],
                                 now=NOW, use_model=False)

        db_session.refresh(lead)
        fit = lead.fpta_reasons_json["fit"]
        assert fit["used"] == "heuristic"
        assert fit["heuristic"]["score"] == fit["score"]
        assert fit["heuristic"]["reason"] == fit["reason"]

    def test_the_model_slot_is_explicitly_empty_not_missing(
            self, db_session, scored_strategy):
        """None says "the model did not answer". A missing key cannot be told
        apart from an older row written before this existed."""
        lead = _lead(db_session, scored_strategy)

        fpta_scoring.score_leads(db_session, scored_strategy, [lead],
                                 now=NOW, use_model=False)

        db_session.refresh(lead)
        for dimension in fpta_scoring.DIMENSIONS:
            entry = lead.fpta_reasons_json[dimension]
            assert "model" in entry
            assert entry["model"] is None


class TestWithTheModel:
    """FakeClaude answers; the sandbox-free path through _model_pass."""

    def _score_with_model(self, db_session, strategy, lead, monkeypatch, row):
        monkeypatch.setattr(fpta_scoring, "_model_pass",
                            lambda batch, brief, icp: {str(lead.id): row})
        fpta_scoring.score_leads(db_session, strategy, [lead], now=NOW, use_model=True)
        db_session.refresh(lead)
        return lead.fpta_reasons_json

    def test_both_scores_are_kept_and_used_names_the_model(
            self, db_session, scored_strategy, monkeypatch):
        lead = _lead(db_session, scored_strategy)
        baseline = fpta_scoring.baselines(lead, ICP, NOW)["fit"]["baseline"]

        reasons = self._score_with_model(
            db_session, scored_strategy, lead, monkeypatch,
            {"fit": {"score": baseline + 5, "reason": "model says stronger"}})

        fit = reasons["fit"]
        assert fit["used"] == "model"
        assert fit["model"]["score"] == baseline + 5
        assert fit["model"]["reason"] == "model says stronger"
        # the heuristic survives the model's opinion
        assert fit["heuristic"]["score"] == baseline
        assert "model says stronger" not in fit["heuristic"]["reason"]

    def test_the_used_score_is_the_one_in_score(
            self, db_session, scored_strategy, monkeypatch):
        lead = _lead(db_session, scored_strategy)
        baseline = fpta_scoring.baselines(lead, ICP, NOW)["fit"]["baseline"]

        reasons = self._score_with_model(
            db_session, scored_strategy, lead, monkeypatch,
            {"fit": {"score": baseline + 5, "reason": "stronger"}})

        assert reasons["fit"]["score"] == reasons["fit"]["model"]["score"]

    def test_a_dimension_the_model_skipped_falls_back_cleanly(
            self, db_session, scored_strategy, monkeypatch):
        """The model answered for fit only; the rest must still be complete."""
        lead = _lead(db_session, scored_strategy)

        reasons = self._score_with_model(
            db_session, scored_strategy, lead, monkeypatch,
            {"fit": {"score": 70, "reason": "only fit"}})

        assert reasons["fit"]["used"] == "model"
        for dimension in ("problem", "timing", "access"):
            assert reasons[dimension]["used"] == "heuristic"
            assert reasons[dimension]["model"] is None

    def test_the_model_cap_is_recorded_as_the_model_score(
            self, db_session, scored_strategy, monkeypatch):
        """MAX_ADJUSTMENT clamps the model. What is stored under `model` is
        the CLAMPED value actually used, so score == model.score always
        holds; the raw proposal is not re-invented here."""
        lead = _lead(db_session, scored_strategy)
        baseline = fpta_scoring.baselines(lead, ICP, NOW)["fit"]["baseline"]

        reasons = self._score_with_model(
            db_session, scored_strategy, lead, monkeypatch,
            {"fit": {"score": 100, "reason": "way up"}})

        assert reasons["fit"]["model"]["score"] == min(
            100, baseline + fpta_scoring.MAX_ADJUSTMENT)
        assert reasons["fit"]["score"] == reasons["fit"]["model"]["score"]


class TestBackwardsCompatibility:
    """The shape every existing reader depends on. app/api/schemas.py,
    app/mcp/tools/leads.py, app/services/roleplay.py,
    app/services/meeting_prep.py and frontend/src/lib/api/types.ts all read
    these keys."""

    def test_the_original_keys_all_survive(self, db_session, scored_strategy):
        lead = _lead(db_session, scored_strategy)

        fpta_scoring.score_leads(db_session, scored_strategy, [lead],
                                 now=NOW, use_model=False)

        db_session.refresh(lead)
        for dimension in fpta_scoring.DIMENSIONS:
            entry = lead.fpta_reasons_json[dimension]
            assert isinstance(entry["score"], int)
            assert isinstance(entry["reason"], str) and entry["reason"]
            assert isinstance(entry["signals"], list)
            assert isinstance(entry["baseline"], int)
            assert isinstance(entry["evidence"], bool)

    def test_fpta_method_still_summarises_the_lead(
            self, db_session, scored_strategy, monkeypatch):
        lead = _lead(db_session, scored_strategy)
        monkeypatch.setattr(fpta_scoring, "_model_pass",
                            lambda batch, brief, icp: {
                                str(lead.id): {"fit": {"score": 70, "reason": "x"}}})

        fpta_scoring.score_leads(db_session, scored_strategy, [lead],
                                 now=NOW, use_model=True)

        db_session.refresh(lead)
        assert lead.fpta_method == "mixed"   # fit model, the other three not
