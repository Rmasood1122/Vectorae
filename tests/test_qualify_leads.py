"""Tests for qualify_leads_impl() — ICP heuristic gate.

The gate runs between enrich_leads and find_missing_emails. It drops leads
whose heuristic score is below settings.min_qualification_score. When the gate
is off (score == 0) every lead passes. By default (system setting
icp_qualify_all_sources=True) the gate applies to ALL source providers
including Apollo; when the setting is False only dataset batches are gated.
"""
import pytest

from app.config import settings
from app.db import models as m
from app.workers.lead_tasks import qualify_leads_impl


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _make_dataset_batch(db, strategy, *, source_provider="dataset", icp=None):
    batch = m.LeadBatch(
        strategy_id=strategy.id,
        requested_leads=10,
        stage=m.BatchStage.ENRICHING,
        source_provider=source_provider,
        icp_criteria_json=icp or {},
    )
    db.add(batch)
    db.flush()
    return batch


def _make_enriched_lead(db, batch, *, industry="hvac contractor", title="Owner",
                        status=m.LeadStatus.ENRICHED):
    lead = m.Lead(
        strategy_id=batch.strategy_id,
        batch_id=batch.id,
        source="dataset",
        full_name="Owner Name",
        title=title,
        company="Test Co",
        status=status,
        enrichment_json={
            "enrichment": {
                "organization": {"industry": industry}
            }
        },
    )
    db.add(lead)
    db.flush()
    return lead


# ---------------------------------------------------------------------------
# TestQualifyLeadsImpl
# ---------------------------------------------------------------------------


class TestQualifyLeadsImpl:
    def test_noop_when_gate_is_zero(self, db_session, verified_strategy, monkeypatch):
        """min_qualification_score=0 → every lead passes, no drops."""
        monkeypatch.setattr(settings, "min_qualification_score", 0)
        batch = _make_dataset_batch(db_session, verified_strategy)
        lead = _make_enriched_lead(db_session, batch)
        result = qualify_leads_impl(db_session, batch.id)
        db_session.refresh(lead)
        assert result["dropped"] == 0
        assert result["qualified"] == 1
        assert lead.status == m.LeadStatus.ENRICHED

    def test_apollo_batches_gated_by_default(self, db_session, verified_strategy, monkeypatch):
        """With icp_qualify_all_sources=True (default) Apollo batches ARE gated.

        A lead with no ICP match (zookeeper / no title) scores low and is
        dropped even though the source is Apollo.
        """
        monkeypatch.setattr(settings, "min_qualification_score", 50)
        batch = _make_dataset_batch(db_session, verified_strategy,
                                    source_provider="apollo",
                                    icp={"industries": ["hvac"], "keywords": []})
        lead = _make_enriched_lead(db_session, batch, industry="zookeeper", title="")
        result = qualify_leads_impl(db_session, batch.id)
        db_session.refresh(lead)
        assert lead.status == m.LeadStatus.DROPPED
        assert result["dropped"] == 1

    def test_apollo_batches_noop_when_qualify_all_off(self, db_session, verified_strategy, monkeypatch):
        """When icp_qualify_all_sources is False, Apollo batches are NOT gated."""
        from app.services import system_settings
        monkeypatch.setattr(settings, "min_qualification_score", 90)
        monkeypatch.setattr(system_settings, "get",
                            lambda db, key: False if key == "icp_qualify_all_sources" else system_settings._orig_get(db, key)
                            if hasattr(system_settings, "_orig_get") else False)
        batch = _make_dataset_batch(db_session, verified_strategy, source_provider="apollo")
        lead = _make_enriched_lead(db_session, batch)
        result = qualify_leads_impl(db_session, batch.id)
        db_session.refresh(lead)
        assert result["dropped"] == 0
        assert lead.status == m.LeadStatus.ENRICHED

    def test_noop_for_fakesource_batches_when_qualify_all_off(self, db_session, verified_strategy, monkeypatch):
        """When icp_qualify_all_sources is False any non-dataset source is skipped."""
        from app.services import system_settings
        monkeypatch.setattr(settings, "min_qualification_score", 90)
        monkeypatch.setattr(system_settings, "get",
                            lambda db, key: False if key == "icp_qualify_all_sources" else False)
        batch = _make_dataset_batch(db_session, verified_strategy, source_provider="fakesource")
        lead = _make_enriched_lead(db_session, batch)
        result = qualify_leads_impl(db_session, batch.id)
        db_session.refresh(lead)
        assert result["dropped"] == 0

    def test_drops_lead_below_threshold(self, db_session, verified_strategy, monkeypatch):
        """A lead with no ICP match scores low and is DROPPED.

        Pre-verification heuristic max for a perfect ICP match is ~65 (no email
        yet means verification factor = 0.0). Threshold 50 distinguishes
        ICP-matched leads (~65) from unmatched ones (~29).
        """
        monkeypatch.setattr(settings, "min_qualification_score", 50)
        # "zookeeper" does not match any typical ICP and title is blank → low score.
        batch = _make_dataset_batch(db_session, verified_strategy,
                                    icp={"industries": ["hvac"], "keywords": []})
        lead = _make_enriched_lead(db_session, batch, industry="zookeeper", title="")
        result = qualify_leads_impl(db_session, batch.id)
        db_session.refresh(lead)
        assert lead.status == m.LeadStatus.DROPPED
        assert lead.enrichment_json.get("dropped_reason") == "below_qualification_score"
        assert "qualification_score" in lead.enrichment_json
        assert result["dropped"] >= 1

    def test_passes_lead_above_threshold(self, db_session, verified_strategy, monkeypatch):
        """A lead that scores above the threshold is left ENRICHED."""
        monkeypatch.setattr(settings, "min_qualification_score", 1)
        batch = _make_dataset_batch(db_session, verified_strategy,
                                    icp={"industries": ["hvac"], "keywords": []})
        lead = _make_enriched_lead(db_session, batch, industry="hvac contractor", title="Owner")
        result = qualify_leads_impl(db_session, batch.id)
        db_session.refresh(lead)
        assert lead.status == m.LeadStatus.ENRICHED
        assert result["qualified"] >= 1
        assert result["dropped"] == 0

    def test_sets_qualifying_stage(self, db_session, verified_strategy, monkeypatch):
        """The batch stage advances to QUALIFYING after the function runs."""
        monkeypatch.setattr(settings, "min_qualification_score", 1)
        batch = _make_dataset_batch(db_session, verified_strategy)
        _make_enriched_lead(db_session, batch)
        qualify_leads_impl(db_session, batch.id)
        db_session.refresh(batch)
        assert batch.stage == m.BatchStage.QUALIFYING

    def test_already_dropped_leads_are_skipped(self, db_session, verified_strategy, monkeypatch):
        """DROPPED leads (e.g. suppressed at enrich time) are not re-processed."""
        monkeypatch.setattr(settings, "min_qualification_score", 1)
        batch = _make_dataset_batch(db_session, verified_strategy)
        dropped_lead = _make_enriched_lead(db_session, batch, status=m.LeadStatus.DROPPED)
        good_lead = _make_enriched_lead(db_session, batch, industry="hvac")
        result = qualify_leads_impl(db_session, batch.id)
        db_session.refresh(dropped_lead)
        # The already-dropped lead must not be touched by qualify.
        assert dropped_lead.status == m.LeadStatus.DROPPED
        assert dropped_lead.enrichment_json.get("dropped_reason") is None
        assert result["qualified"] == 1

    def test_mixed_batch_partial_drop(self, db_session, verified_strategy, monkeypatch):
        """Good lead passes, bad lead is dropped — both in same batch.

        Threshold 50: good lead (ICP hvac match, Owner title) scores ~65;
        bad lead (no ICP match, no title) scores ~29.
        """
        monkeypatch.setattr(settings, "min_qualification_score", 50)
        icp = {"industries": ["hvac"], "keywords": []}
        batch = _make_dataset_batch(db_session, verified_strategy, icp=icp)
        good = _make_enriched_lead(db_session, batch, industry="hvac contractor", title="Owner")
        bad = _make_enriched_lead(db_session, batch, industry="zookeeper", title="")
        result = qualify_leads_impl(db_session, batch.id)
        db_session.refresh(good)
        db_session.refresh(bad)
        assert good.status == m.LeadStatus.ENRICHED
        assert bad.status == m.LeadStatus.DROPPED
        assert result["qualified"] == 1
        assert result["dropped"] == 1

    def test_empty_batch_returns_zero_counts(self, db_session, verified_strategy, monkeypatch):
        """An empty batch (no ENRICHED leads) returns all-zero summary."""
        monkeypatch.setattr(settings, "min_qualification_score", 50)
        batch = _make_dataset_batch(db_session, verified_strategy)
        result = qualify_leads_impl(db_session, batch.id)
        assert result == {"qualified": 0, "dropped": 0, "skipped": 0}


# ---------------------------------------------------------------------------
# TestQualifyInChain — verify qualify_leads_impl integrates with the
# enrich → qualify → find pipeline without breaking existing behavior
# ---------------------------------------------------------------------------


class TestQualifyInChain:
    def test_qualify_stage_enum_in_batchstage(self):
        """BatchStage.QUALIFYING exists and sits between ENRICHING and FINDING_EMAILS."""
        stages = list(m.BatchStage)
        idx = {s: i for i, s in enumerate(stages)}
        assert m.BatchStage.QUALIFYING in stages
        assert idx[m.BatchStage.QUALIFYING] > idx[m.BatchStage.ENRICHING]
        assert idx[m.BatchStage.QUALIFYING] < idx[m.BatchStage.FINDING_EMAILS]

    def test_qualify_leads_impl_exported(self):
        """qualify_leads_impl is importable from lead_tasks."""
        from app.workers.lead_tasks import qualify_leads_impl  # noqa: F401
        assert callable(qualify_leads_impl)

    def test_qualify_leads_task_registered(self):
        """The Celery task 'leadpilot.leads.qualify' is registered."""
        from app.workers.lead_tasks import qualify_leads
        assert qualify_leads.name == "leadpilot.leads.qualify"

    def test_start_lead_chain_includes_qualify(self):
        """start_lead_chain() includes qualify_leads between enrich and find_emails."""
        import inspect
        from app.workers import lead_tasks
        src = inspect.getsource(lead_tasks.start_lead_chain)
        assert "qualify_leads" in src
        # Must appear after enrich_leads and before find_missing_emails.
        enrich_pos = src.index("enrich_leads")
        qualify_pos = src.index("qualify_leads")
        find_pos = src.index("find_missing_emails")
        assert enrich_pos < qualify_pos < find_pos, (
            "qualify_leads must be between enrich_leads and find_missing_emails in the chain"
        )
