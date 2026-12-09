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
from app.services import autopilot, business_dataset, sequence_engine
from app.services import standing_enrollment as standing
from app.workers import lead_tasks

NOW = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)

#: The lead-search criteria on record for a strategy built here. Every batch
#: `_batch` makes carries them unless a test says otherwise: since the B1 fix
#: (see TestTheDailyJobNeverSearchesUnfiltered) the daily job starts nothing
#: for a strategy with none, so a strategy needs some for the in-flight rule
#: below to be what decides the outcome.
ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"]}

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


def _batch(db, strategy, stage, *, error=None, updated=None, icp=ICP) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                        stage=stage, error=error, icp_criteria_json=icp)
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


class TestTheDailyJobNeverSearchesUnfiltered:
    """B1 (compliance). The daily job created its batch with NO criteria, and
    `source_leads_impl` then searched the provider with `{}`: fifty people
    with no title, industry or location filter. With a standing sequence
    (docs/features/standing-sequence.md) those people are enrolled and
    emailed when the batch finalizes. The job now uses the criteria and the
    source the Run Pipeline button uses, skips a strategy that has none, and
    `start_discovery_batch` refuses empty criteria for every caller."""

    def test_the_daily_batch_carries_the_criteria_on_record(
            self, db_session, no_chain) -> None:
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FINALIZED)

        assert lead_tasks.auto_discover_leads_impl(db_session)["started"] == 1

        fresh = db_session.query(m.LeadBatch).filter(
            m.LeadBatch.stage == m.BatchStage.SOURCING).one()
        assert fresh.icp_criteria_json == ICP, "an unfiltered provider search"
        # The source the button would choose for these criteria, not blindly
        # the configured provider.
        assert fresh.source_provider == business_dataset.choose_source(db_session, ICP)
        assert no_chain == [str(fresh.id)]

    @pytest.mark.parametrize("criteria, should_source", [
        ({"titles": ["Owner"]}, False),  # Apollo removed, titles alone invalid for dataset
        ({"company_size_ranges": ["11,50"]}, False),  # Apollo removed, size alone invalid
        ({"titles": ["Owner"], "industries": ["fire protection"]}, True),  # Valid dataset criteria
    ])
    def test_criteria_the_dataset_cannot_filter_on_go_to_the_provider(
            self, db_session, no_chain, criteria, should_source) -> None:
        """Apollo has been removed (open sources only). The system now requires
        industries, keywords, or locations for sourcing. Titles or company sizes
        alone are not supported."""
        dataset = m.BusinessDataset(name="Registry", source_url="https://example.com/x.json")
        db_session.add(dataset)
        db_session.commit()
        business_dataset.import_rows(db_session, dataset, iter([
            {"license_type": "Fire Protection", "license_number": "FP1",
             "business_name": "Example Fire Co", "business_phone_number": "(512) 555-0101",
             "business_address_city_state_zip": "AUSTIN TX 78701"},
            {"license_type": "Barber", "license_number": "B2",
             "business_name": "Example Cuts", "business_phone_number": "(512) 555-0102",
             "business_address_city_state_zip": "AUSTIN TX 78702"}]))
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FINALIZED, icp=criteria)

        result = lead_tasks.auto_discover_leads_impl(db_session)

        if should_source:
            # Valid criteria with dataset sourcing
            assert result["started"] == 1
            fresh = db_session.query(m.LeadBatch).filter(
                m.LeadBatch.stage == m.BatchStage.SOURCING).one()
            assert fresh.icp_criteria_json == criteria
            assert fresh.source_provider == "dataset"
        else:
            # Invalid criteria (titles or size only) - sourcing should be skipped
            assert result["started"] == 0
            assert result.get("no_icp") == 1  # Counted as having no valid criteria

    def test_criteria_behind_25_daily_batches_without_any_are_still_found(
            self, db_session, no_chain) -> None:
        """GAP-OUT-18. Every daily batch made before this fix has no criteria.
        Reading only the last 20 batches, the job would have counted this
        strategy as `no_icp` from the day of the deploy, for ever."""
        strategy = _strategy(db_session)
        with_criteria = _batch(db_session, strategy, m.BatchStage.FINALIZED)
        with_criteria.created_at = NOW - timedelta(days=40)
        for day in range(25):
            db_session.add(m.LeadBatch(
                strategy_id=strategy.id, requested_leads=50, stage=m.BatchStage.FINALIZED,
                created_at=NOW - timedelta(days=day)))      # criteria never set
        db_session.commit()

        result = lead_tasks.auto_discover_leads_impl(db_session)
        assert result["started"] == 1 and not result.get("no_icp"), result
        fresh = db_session.query(m.LeadBatch).filter(
            m.LeadBatch.stage == m.BatchStage.SOURCING).one()
        assert fresh.icp_criteria_json == ICP

    def test_autopilots_cached_criteria_win_as_they_do_for_the_button(
            self, db_session) -> None:
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FINALIZED)
        newer = {"titles": ["Facilities Manager"], "locations": ["Ohio"]}
        db_session.add(m.AutopilotLaunch(strategy_id=strategy.id, enabled=False,
                                         icp_json=newer))
        db_session.commit()

        lead_tasks.auto_discover_leads_impl(db_session)

        fresh = db_session.query(m.LeadBatch).filter(
            m.LeadBatch.stage == m.BatchStage.SOURCING).one()
        assert fresh.icp_criteria_json == newer

    @pytest.mark.parametrize("on_record", [None, {}, {"titles": [], "locations": []},
                                           {"unknown_key": "x"}],
                             ids=["none", "empty", "empty-lists", "no-search-key"])
    def test_a_strategy_without_criteria_is_skipped_and_counted(
            self, db_session, no_chain, caplog, on_record) -> None:
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FINALIZED, icp=on_record)

        with caplog.at_level("WARNING", logger=lead_tasks.logger.name):
            result = lead_tasks.auto_discover_leads_impl(db_session)

        assert result == {"started": 0, "skipped": 0, "no_icp": 1}
        assert no_chain == []
        assert db_session.query(m.LeadBatch).count() == 1, "no batch may be created"
        warned = [r.getMessage() for r in caplog.records if "no_icp" in r.getMessage()]
        assert len(warned) == 1 and str(strategy.id) in warned[0]
        assert "leadpilot.dev" not in warned[0], "ids only, never a person (R-S5)"

    def test_one_strategy_without_criteria_does_not_stop_the_others(
            self, db_session, no_chain) -> None:
        bare = _strategy(db_session)
        other = m.Strategy(product_id=bare.product_id, flow_type=m.FlowType.NO_CLIENTS,
                           campaign_state=sequence_engine.CAMPAIGN_ACTIVE)
        db_session.add(other)
        db_session.commit()
        _batch(db_session, other, m.BatchStage.FINALIZED)

        result = lead_tasks.auto_discover_leads_impl(db_session)

        assert result == {"started": 1, "skipped": 0, "no_icp": 1}
        assert db_session.query(m.LeadBatch).filter(
            m.LeadBatch.strategy_id == bare.id).count() == 0

    @pytest.mark.parametrize("criteria", [None, {}, {"titles": [], "keywords": []},
                                          {"unknown_key": "x"}],
                             ids=["none", "empty", "empty-lists", "no-search-key"])
    def test_start_discovery_batch_refuses_empty_criteria(
            self, db_session, no_chain, criteria) -> None:
        """No caller can start an unfiltered search by omission."""
        strategy = _strategy(db_session)

        with pytest.raises(lead_tasks.NoSearchCriteria):
            if criteria is None:
                lead_tasks.start_discovery_batch(db_session, strategy.id)
            else:
                lead_tasks.start_discovery_batch(db_session, strategy.id,
                                                 icp_criteria=criteria)

        assert db_session.query(m.LeadBatch).count() == 0
        assert no_chain == []


class TestABatchThatCouldNotBePublished:
    """M1. The batch row is committed before its chain is published. When the
    publish raised, the row stayed at SOURCING with no chain behind it and
    blocked the daily job and the Run Pipeline button for ever."""

    def test_it_is_marked_failed_and_the_failure_is_raised(
            self, db_session, monkeypatch) -> None:
        strategy = _strategy(db_session)

        def broker_down(batch_id):
            raise ConnectionError("broker down")

        monkeypatch.setattr(lead_tasks, "start_lead_chain", broker_down)

        with pytest.raises(lead_tasks.DiscoveryPublishFailed) as raised:
            lead_tasks.start_discovery_batch(db_session, strategy.id, icp_criteria=ICP)

        batch = db_session.query(m.LeadBatch).one()
        assert raised.value.batch_id == batch.id
        assert batch.stage is m.BatchStage.FAILED
        assert batch.error and "broker down" not in batch.error
        assert lead_tasks.batch_in_flight(db_session, strategy.id) is None

    def test_the_next_daily_run_starts_a_batch(self, db_session, monkeypatch) -> None:
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FINALIZED)
        published: list[str] = []

        def broker_down(batch_id):
            raise ConnectionError("broker down")

        monkeypatch.setattr(lead_tasks, "start_lead_chain", broker_down)
        with pytest.raises(lead_tasks.DiscoveryPublishFailed):
            lead_tasks.auto_discover_leads_impl(db_session)
        db_session.rollback()

        monkeypatch.setattr(lead_tasks, "start_lead_chain", published.append)
        assert lead_tasks.auto_discover_leads_impl(db_session)["started"] == 1
        assert len(published) == 1


class TestNoSecondBatchByARace:
    """M2(a). "Is one in flight?" and the insert were two statements with
    nothing between them: two callers could both read "none" and both pay."""

    def test_the_strategy_row_is_locked_before_the_in_flight_check(
            self, db_session, monkeypatch) -> None:
        strategy = _strategy(db_session)
        _batch(db_session, strategy, m.BatchStage.FINALIZED)
        order: list[tuple] = []
        real_check = lead_tasks.batch_in_flight
        real_lock = getattr(standing, "lock_strategy", lambda db, sid: None)

        def lock(db, strategy_id):
            order.append(("lock", strategy_id))
            return real_lock(db, strategy_id)

        def check(db, strategy_id):
            order.append(("in_flight", strategy_id))
            return real_check(db, strategy_id)

        monkeypatch.setattr(standing, "lock_strategy", lock, raising=False)
        monkeypatch.setattr(lead_tasks, "batch_in_flight", check)

        lead_tasks.auto_discover_leads_impl(db_session)

        assert order and order[0] == ("lock", strategy.id), order
        # ...and again immediately before the insert, in the same transaction.
        last_check = max(i for i, step in enumerate(order) if step[0] == "in_flight")
        assert order[last_check - 1] == ("lock", strategy.id), order

    def test_the_lock_is_a_row_lock_on_the_strategy(self, db_session) -> None:
        """SQLite ignores FOR UPDATE, so the statement itself is asserted."""
        from sqlalchemy.dialects import postgresql

        strategy = _strategy(db_session)
        sql = str(standing._lock_statement(strategy.id).compile(
            dialect=postgresql.dialect()))
        assert "FOR UPDATE" in sql and "strategies" in sql
        assert standing.lock_strategy is standing._lock_strategy

    def test_start_discovery_batch_refuses_a_second_batch_itself(
            self, db_session, no_chain) -> None:
        """A caller that asked, and then lost the race: the batch that won is
        named and nothing is created."""
        strategy = _strategy(db_session)
        running = _batch(db_session, strategy, m.BatchStage.ENRICHING)

        with pytest.raises(lead_tasks.DiscoveryInFlight) as raised:
            lead_tasks.start_discovery_batch(db_session, strategy.id, icp_criteria=ICP)

        assert raised.value.batch_id == running.id
        assert db_session.query(m.LeadBatch).count() == 1 and no_chain == []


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
