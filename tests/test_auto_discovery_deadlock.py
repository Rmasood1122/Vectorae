"""`auto_discover_leads_impl`: which in-flight batch really blocks sourcing.

WHY THIS FILE EXISTS
    GAP-LV-12. The daily sourcing job skips a strategy when it finds a batch
    whose `stage != FINALIZED`. `BatchStage.FAILED` is terminal, so one dead
    batch makes the job skip that strategy on every run, for ever, and no code
    path anywhere clears `LeadBatch.stage` or starts a replacement. Measured in
    production on 2026-11-18: `leadpilot.leads.auto_discover` returned
    `{'started': 0, 'skipped': 2}` while the account had sourced nothing since
    2026-11-11 and the owner was asking why no leads were arriving.

    Autopilot already had the right predicate -- `_batch_done`, now
    `batch_finished` -- which counts FINALIZED, FAILED, and "errored and not
    touched for two hours" as over. The two definitions of "a batch is still
    running" had drifted apart; this pins them together.

WHAT MUST NOT REGRESS
    A batch that is genuinely mid-run must still block. Sourcing twice at once
    double-spends on the same ICP and is what the skip exists to prevent, so
    every live stage is asserted individually rather than by one example.

Offline and deterministic (R-G6): SQLite session fixture, no network, and
`start_lead_chain` is stubbed so nothing is published to a broker.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import autopilot, sequence_engine
from app.workers import lead_tasks

NOW = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)

LIVE_STAGES = (m.BatchStage.SOURCING, m.BatchStage.ENRICHING,
               m.BatchStage.QUALIFYING, m.BatchStage.FINDING_EMAILS,
               m.BatchStage.VERIFYING)


@pytest.fixture(autouse=True)
def no_chain(monkeypatch) -> list[str]:
    """Record the chains the job would publish; publish none."""
    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
    return started


def _strategy(db) -> m.Strategy:
    user = m.User(email="owner@leadpilot.dev", email_verified=True)
    db.add(user)
    db.flush()
    product = m.Product(user=user, name="P", description="p",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS,
                          campaign_state=sequence_engine.CAMPAIGN_ACTIVE)
    db.add(strategy)
    db.commit()
    return strategy


def _batch(db, strategy, stage, *, error=None, updated=None) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                        stage=stage, error=error)
    db.add(batch)
    db.commit()
    if updated is not None:                      # onupdate would overwrite it
        db.query(m.LeadBatch).filter(m.LeadBatch.id == batch.id).update(
            {"updated_at": updated}, synchronize_session=False)
        db.commit()
        db.refresh(batch)
    return batch


class TestADeadBatchDoesNotBlockForever:
    def test_a_failed_batch_does_not_stop_the_next_run(self, db_session) -> None:
        """The GAP-LV-12 path, exactly as production hit it."""
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FAILED,
               error="autopilot: the lead search could not be started")

        result = lead_tasks.auto_discover_leads_impl(db_session)

        assert result == {"started": 1, "skipped": 0}, (
            "a FAILED batch is terminal; treating it as in-flight deadlocks "
            "every future run for this strategy (GAP-LV-12)")

    def test_a_finalized_batch_does_not_stop_the_next_run(self, db_session) -> None:
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FINALIZED)
        assert lead_tasks.auto_discover_leads_impl(db_session)["started"] == 1

    def test_a_batch_stuck_with_an_error_for_over_two_hours_does_not_block(
            self, db_session) -> None:
        """Same two-hour rule autopilot already applies (batch_finished)."""
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.ENRICHING, error="provider 500",
               updated=NOW - timedelta(hours=3))

        with _frozen(NOW):
            result = lead_tasks.auto_discover_leads_impl(db_session)

        assert result["started"] == 1

    def test_the_new_batch_asks_for_the_configured_size_and_is_published(
            self, db_session, no_chain) -> None:
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FAILED, error="dead")

        lead_tasks.auto_discover_leads_impl(db_session)

        fresh = db_session.query(m.LeadBatch).filter(
            m.LeadBatch.stage == m.BatchStage.SOURCING).one()
        assert fresh.requested_leads == lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN
        assert no_chain == [str(fresh.id)], "the chain must actually be started"


class TestALiveBatchStillBlocks:
    @pytest.mark.parametrize("stage", LIVE_STAGES, ids=[s.value for s in LIVE_STAGES])
    def test_every_running_stage_blocks_a_second_batch(self, db_session, stage,
                                                       no_chain) -> None:
        """Double-sourcing spends twice on one ICP: this is the rule that
        matters, so no stage is allowed through by accident."""
        strategy = _strategy(db_session)
        _batch(db_session, strategy, stage)

        result = lead_tasks.auto_discover_leads_impl(db_session)

        assert result == {"started": 0, "skipped": 1}, stage
        assert no_chain == []

    def test_a_recent_error_still_blocks(self, db_session) -> None:
        """Retries are not spent yet; only two hours of silence end it."""
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.ENRICHING, error="provider 500",
               updated=NOW - timedelta(minutes=10))

        with _frozen(NOW):
            result = lead_tasks.auto_discover_leads_impl(db_session)

        assert result == {"started": 0, "skipped": 1}

    def test_a_paused_campaign_is_never_sourced_for(self, db_session, no_chain) -> None:
        strategy = _strategy(db_session)
        strategy.campaign_state = "paused_manual"
        db_session.commit()

        assert lead_tasks.auto_discover_leads_impl(db_session) == {
            "started": 0, "skipped": 0}
        assert no_chain == []


class TestOneDefinitionOfFinished:
    """The drift that caused GAP-LV-12 was two predicates, not one bad one."""

    @pytest.mark.parametrize("stage", LIVE_STAGES, ids=[s.value for s in LIVE_STAGES])
    def test_autopilot_and_the_daily_job_agree_on_every_live_stage(
            self, db_session, stage) -> None:
        strategy = _strategy(db_session)
        batch = _batch(db_session, strategy, stage)
        assert autopilot.batch_finished(batch, NOW) is False

    @pytest.mark.parametrize("stage", [m.BatchStage.FINALIZED, m.BatchStage.FAILED],
                             ids=["finalized", "failed"])
    def test_autopilot_and_the_daily_job_agree_on_every_terminal_stage(
            self, db_session, stage) -> None:
        strategy = _strategy(db_session)
        batch = _batch(db_session, strategy, stage)
        assert autopilot.batch_finished(batch, NOW) is True


class _frozen:
    """Pin lead_tasks' clock without reaching for a date library."""

    def __init__(self, when: datetime) -> None:
        self.when = when
        self._real = None

    def __enter__(self):
        self._real = lead_tasks._auto_discovery_now
        lead_tasks._auto_discovery_now = lambda: self.when
        return self

    def __exit__(self, *exc) -> None:
        lead_tasks._auto_discovery_now = self._real
