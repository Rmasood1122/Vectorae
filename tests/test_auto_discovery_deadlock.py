"""`auto_discover_leads_impl`: which in-flight batch really blocks sourcing.

WHY THIS FILE EXISTS
    GAP-LV-12. The daily sourcing job skips a strategy when it finds a batch
    whose `stage != FINALIZED`. `BatchStage.FAILED` is terminal, so one dead
    batch makes the job skip that strategy on every run, for ever. Measured in
    production on 2026-11-18: `leadpilot.leads.auto_discover` returned
    `{'started': 0, 'skipped': 2}` while the account had sourced nothing since
    2026-11-11 and the owner was asking why no leads were arriving.

    No AUTOMATIC path resets a batch's stage. One user-triggered path does:
    `lead_batch_resume.resume_strategy` (POST
    /strategies/{id}/leads/verify/resume) rewrites a non-running batch to
    VERIFYING and clears its error -- but only for batches that still hold
    `email_found` leads, so a batch that failed during SOURCING, with no
    leads, is not recoverable that way.

WHY NOT autopilot._batch_done
    It was tempting to share Autopilot's predicate, and it is wrong here.
    `_batch_done` also retires a batch whose error is over two hours old,
    which answers "can Autopilot proceed with the leads it has?". This job
    asks "would another batch double-spend?". `batch.error` is set by any
    transient stage error and never cleared on a successful retry; only the
    verify stage refreshes `updated_at`; and `pipeline_task_timeout_seconds`
    is itself 7200 s. Sharing the predicate would let a recovered batch that
    is still mid-run read as finished, and we would pay twice for one ICP.
    So "in flight" here is simply "not in a terminal stage".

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

    def test_a_batch_stopped_by_the_spend_cap_does_not_block_tomorrow(
            self, db_session) -> None:
        """spend_guard.stop_batch writes FAILED. Before GAP-LV-12 that ended
        the strategy's sourcing for good; now it resumes when the cap does.

        The cost of this is one FAILED row per day while the cap holds, each
        batch stopping immediately with nothing spent. That is the intended
        trade: a monthly cap should pause sourcing, not end it.
        """
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FAILED,
               error="spend cap reached: monthly AI cap of $15.00 reached")

        assert lead_tasks.auto_discover_leads_impl(db_session)["started"] == 1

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

    @pytest.mark.parametrize("age_hours", [0.16, 3, 48], ids=["10min", "3h", "2days"])
    def test_an_errored_batch_that_is_not_terminal_blocks_at_any_age(
            self, db_session, age_hours) -> None:
        """The review Minor on #271, pinned.

        An earlier version shared `autopilot._batch_done`, which retires a
        batch whose error is over two hours old. `batch.error` is set by any
        transient stage error and is NOT cleared when the retry succeeds, and
        only the verify stage refreshes `updated_at` -- so a batch that
        errored once, recovered, and is still enriching reads as "finished"
        after two hours. Starting a second batch then pays the source and
        enrichment providers twice for one ICP. Age must not matter: only a
        terminal stage ends a batch for this job.
        """
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.ENRICHING, error="provider 500",
               updated=NOW - timedelta(hours=age_hours))

        with _frozen(NOW):
            result = lead_tasks.auto_discover_leads_impl(db_session)

        assert result == {"started": 0, "skipped": 1}, (
            "an errored-but-not-terminal batch may still be mid-run; "
            "double-sourcing spends twice on one ICP")

    def test_a_paused_campaign_is_never_sourced_for(self, db_session, no_chain) -> None:
        strategy = _strategy(db_session)
        strategy.campaign_state = "paused_manual"
        db_session.commit()

        assert lead_tasks.auto_discover_leads_impl(db_session) == {
            "started": 0, "skipped": 0}
        assert no_chain == []


class TestDeliberatelyNotAutopilotsPredicate:
    """#271 review: sharing `autopilot._batch_done` here would be a money bug.

    Kept as an executable record of WHY the two differ, so a later tidy-up
    that "removes the duplication" fails instead of re-introducing it.
    """

    def test_autopilot_retires_a_stale_errored_batch(self, db_session) -> None:
        strategy = _strategy(db_session)
        batch = _batch(db_session, strategy, m.BatchStage.ENRICHING,
                       error="provider 500", updated=NOW - timedelta(hours=3))
        assert autopilot._batch_done(batch, NOW) is True

    def test_the_daily_job_does_not(self, db_session) -> None:
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.ENRICHING, error="provider 500",
               updated=NOW - timedelta(hours=3))
        with _frozen(NOW):
            assert lead_tasks.auto_discover_leads_impl(db_session)["started"] == 0

    @pytest.mark.parametrize("stage", LIVE_STAGES, ids=[s.value for s in LIVE_STAGES])
    def test_they_agree_that_a_clean_live_batch_is_not_finished(
            self, db_session, stage) -> None:
        strategy = _strategy(db_session)
        batch = _batch(db_session, strategy, stage)
        assert autopilot._batch_done(batch, NOW) is False

    @pytest.mark.parametrize("stage", [m.BatchStage.FINALIZED, m.BatchStage.FAILED],
                             ids=["finalized", "failed"])
    def test_they_agree_on_both_terminal_stages(self, db_session, stage) -> None:
        strategy = _strategy(db_session)
        batch = _batch(db_session, strategy, stage)
        assert autopilot._batch_done(batch, NOW) is True


class _frozen:
    """A no-op clock pin.

    The daily job no longer reads a clock at all -- that is the point of the
    fix -- so these cases pass at any wall-clock time. Kept so the tests state
    the age they mean, and so re-introducing a time-dependent rule has an
    obvious place to hook.
    """

    def __init__(self, when: datetime) -> None:
        self.when = when

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None
