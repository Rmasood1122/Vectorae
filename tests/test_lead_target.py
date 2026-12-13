"""Monthly lead target: pacing the discovery job toward a number the owner set.

WHY THIS EXISTS (docs/features/monthly-lead-target.md)
    The daily job sources AUTO_DISCOVERY_LEADS_PER_RUN leads per active
    strategy and nothing more. An owner who wants a given number of leads in a
    month had no way to say so. A target is that number; the discovery job
    then spreads batches over the days left in the month.

WHAT IS AT RISK, and therefore what this file pins
  1. NOTHING CHANGES for a strategy with no target, or while the deployment
     switch is off: same batch size, same two-key job return.
  2. NO SILENT CLAMP. A target above the plan's own limit is refused with the
     limit named. Storing a clamped number is how a customer comes to believe
     they bought 90,000 leads.
  3. NEVER PAST A CEILING. The month's remainder, the day's quota, the
     per-run size and the plan's lead room each bound a batch; the smallest
     wins.
  4. NO SECOND SEARCH beside a running one, none without criteria, none for a
     paused campaign (the existing refusals, unchanged).
  5. TENANT ISOLATION (R-C4): another account's strategy answers 404.

Offline and deterministic (R-G6): SQLite session, no network, the chain is
stubbed so nothing is published, and every check passes a pinned `now`, with
every `created_at` it compares against written explicitly (M-69, M-102).
"""

from __future__ import annotations

import datetime as dt
import uuid

import pytest

from app.config import settings
from app.db import models as m
from app.services import lead_target, sequence_engine, system_settings
from app.workers import lead_tasks

UTC = dt.timezone.utc
#: Day 1 of a 30-day month.
DAY_1 = dt.datetime(2027, 4, 1, 12, 0, tzinfo=UTC)
LAST_DAY = dt.datetime(2027, 4, 30, 12, 0, tzinfo=UTC)
NEXT_MONTH = dt.datetime(2027, 5, 1, 0, 30, tzinfo=UTC)

ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"]}


@pytest.fixture(autouse=True)
def chains(monkeypatch) -> list[str]:
    """Record the chains the job would publish; publish none."""
    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
    return started

#: Scale's `max_leads_per_strategy` (app/core/plans.py; GAP-PRICE-07, founder's number).
SCALE_LIMIT = 1_000_000


def _owner(db, email: str, plan: m.PlanTier) -> m.User:
    user = m.User(email=email, email_verified=True, plan=plan)
    db.add(user)
    db.flush()
    return user


def _strategy(db, owner: m.User, *, state: str = sequence_engine.CAMPAIGN_ACTIVE,
              criteria: dict | None = ICP) -> m.Strategy:
    product = m.Product(user=owner, name="P", description="p", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS,
                          campaign_state=state)
    db.add(strategy)
    db.flush()
    if criteria is not None:
        # The criteria on record: an earlier, finished batch (pipeline_run.known_icp).
        db.add(m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                           stage=m.BatchStage.FINALIZED, icp_criteria_json=criteria,
                           created_at=dt.datetime(2027, 1, 5, tzinfo=UTC)))
    db.commit()
    return strategy


@pytest.fixture()
def scale_owner(db_session) -> m.User:
    return _owner(db_session, "owner@leadpilot.dev", m.PlanTier.SCALE)


@pytest.fixture()
def strategy(db_session, scale_owner) -> m.Strategy:
    return _strategy(db_session, scale_owner)


def _leads(db, strategy, count: int, when: dt.datetime, *, tag: str = "a") -> None:
    """`count` synthetic leads created at `when` (written, never defaulted: M-69)."""
    for i in range(count):
        db.add(m.Lead(strategy_id=strategy.id, source="fakesource",
                      external_id=f"{tag}-{when:%m%d%H}-{i}", created_at=when))
    db.commit()


def _switch_on(db, **more) -> None:
    system_settings.set(db, lead_target.FLAG, True)
    for key, value in more.items():
        system_settings.set(db, key, value)


def _finish_batches(db, strategy, when: dt.datetime, produced: int, tag: str) -> None:
    """What the chain would have done: finalize the running batch and leave
    `produced` leads behind it."""
    for batch in db.query(m.LeadBatch).filter(
            m.LeadBatch.strategy_id == strategy.id,
            m.LeadBatch.stage == m.BatchStage.SOURCING):
        batch.stage = m.BatchStage.FINALIZED
    db.commit()
    _leads(db, strategy, produced, when, tag=tag)


def _new_batches(db, strategy) -> list[m.LeadBatch]:
    return list(db.query(m.LeadBatch).filter(
        m.LeadBatch.strategy_id == strategy.id,
        m.LeadBatch.stage == m.BatchStage.SOURCING))


class TestOffByDefault:
    def test_the_switch_and_the_per_run_size_default(self):
        assert system_settings.DEFAULTS[lead_target.FLAG][0] is False
        assert system_settings.DEFAULTS[lead_target.PER_RUN][0] == 50

    def test_an_existing_strategy_has_no_target(self, db_session, strategy):
        assert strategy.monthly_lead_target is None
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 0
        assert lead_target.paced_size(db_session, strategy, DAY_1) is None

    def test_the_constant_for_untargeted_strategies_did_not_move(self):
        assert lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN == 500


class TestNothingChangesWithoutATarget:
    """Case 1 and case 2: the regression pin."""

    def test_no_target_same_size_and_same_two_key_return(self, db_session, strategy):
        _switch_on(db_session)                       # even with the switch on
        result = lead_tasks.auto_discover_leads_impl(db_session, now=DAY_1)
        assert result == {"started": 1, "skipped": 0}
        (batch,) = _new_batches(db_session, strategy)
        assert batch.requested_leads == lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN

    def test_flag_off_with_a_target_stored_is_as_before(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _leads(db_session, strategy, 3000, DAY_1)    # met; pacing would start nothing
        result = lead_tasks.auto_discover_leads_impl(db_session, now=DAY_1)
        assert result == {"started": 1, "skipped": 0}
        (batch,) = _new_batches(db_session, strategy)
        assert batch.requested_leads == lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN

    def test_flag_off_the_top_up_does_nothing_at_all(self, db_session, strategy, chains):
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        assert lead_tasks.lead_target_top_up_impl(db_session, now=DAY_1) == {"enabled": False}
        assert chains == [] and _new_batches(db_session, strategy) == []

    def test_start_discovery_batch_default_size_is_the_constant(self, db_session, strategy):
        batch = lead_tasks.start_discovery_batch(db_session, strategy.id, icp_criteria=ICP)
        assert batch.requested_leads == lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN

    @pytest.mark.parametrize("bad", [0, -5])
    def test_start_discovery_batch_refuses_a_size_below_one(self, db_session, strategy, bad):
        with pytest.raises(ValueError):
            lead_tasks.start_discovery_batch(db_session, strategy.id, icp_criteria=ICP,
                                             requested_leads=bad)
        assert _new_batches(db_session, strategy) == []


class TestPacing:
    def test_3000_on_day_1_of_a_30_day_month(self, db_session, strategy, chains):
        """Case 3. Daily quota 100; 50 (the per-run size), 50, then nothing."""
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _switch_on(db_session)
        assert lead_target.describe(db_session, strategy, DAY_1)["daily_quota"] == 100

        first = lead_tasks.lead_target_top_up_impl(db_session, now=DAY_1)
        assert first == {"started": 1, "skipped": 0}
        (batch,) = _new_batches(db_session, strategy)
        assert batch.requested_leads == 50
        _finish_batches(db_session, strategy, DAY_1, 50, "one")

        second = lead_tasks.lead_target_top_up_impl(
            db_session, now=DAY_1 + dt.timedelta(hours=1))
        assert second == {"started": 1, "skipped": 0}
        (batch,) = _new_batches(db_session, strategy)
        assert batch.requested_leads == 50
        _finish_batches(db_session, strategy, DAY_1 + dt.timedelta(hours=1), 50, "two")

        third = lead_tasks.lead_target_top_up_impl(
            db_session, now=DAY_1 + dt.timedelta(hours=2))
        assert third == {"started": 0, "skipped": 0, "target_met": 1}
        assert _new_batches(db_session, strategy) == []
        assert len(chains) == 2

    def test_a_short_batch_is_topped_up_by_the_shortfall_only(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _switch_on(db_session)
        _leads(db_session, strategy, 80, DAY_1)       # 100 a day, 80 arrived
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 20

    def test_the_next_day_gets_a_fresh_quota(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _leads(db_session, strategy, 100, DAY_1)
        day_2 = DAY_1 + dt.timedelta(days=1)
        # 2,900 left over 29 days.
        assert lead_target.describe(db_session, strategy, day_2)["daily_quota"] == 100
        assert lead_target.next_batch_size(db_session, strategy, day_2) == 50

    def test_last_day_never_exceeds_what_is_left(self, db_session, strategy):
        """Case 4."""
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _leads(db_session, strategy, 2970, LAST_DAY - dt.timedelta(days=3))
        assert lead_target.next_batch_size(db_session, strategy, LAST_DAY) == 30
        _leads(db_session, strategy, 30, LAST_DAY, tag="b")
        assert lead_target.next_batch_size(db_session, strategy, LAST_DAY) == 0

    def test_target_met_starts_nothing(self, db_session, strategy, chains):
        """Case 5."""
        lead_target.set_target(db_session, strategy, 100)
        db_session.commit()
        _switch_on(db_session)
        _leads(db_session, strategy, 100, DAY_1 - dt.timedelta(hours=11))
        result = lead_tasks.lead_target_top_up_impl(db_session, now=DAY_1)
        assert result == {"started": 0, "skipped": 0, "target_met": 1}
        assert chains == []

    def test_the_daily_job_paces_a_targeted_strategy_too(self, db_session, strategy, chains):
        # One rule for both jobs: the 03:15 job must not add its own 50 on top
        # of a target that is already met.
        lead_target.set_target(db_session, strategy, 100)
        db_session.commit()
        _switch_on(db_session)
        _leads(db_session, strategy, 100, DAY_1 - dt.timedelta(hours=11))
        result = lead_tasks.auto_discover_leads_impl(db_session, now=DAY_1)
        assert result == {"started": 0, "skipped": 0, "target_met": 1}
        assert chains == []

    def test_month_rollover_resets_the_count(self, db_session, strategy):
        """Case 11. The month is the UTC calendar month."""
        lead_target.set_target(db_session, strategy, 3100)
        db_session.commit()
        _leads(db_session, strategy, 3000, LAST_DAY)
        assert lead_target.sourced_this_month(db_session, strategy.id, LAST_DAY) == 3000
        assert lead_target.sourced_this_month(db_session, strategy.id, NEXT_MONTH) == 0
        # May has 31 days: 3,100 over 31 is 100 a day.
        assert lead_target.next_batch_size(db_session, strategy, NEXT_MONTH) == 50

    def test_a_lead_at_the_first_instant_of_the_month_counts(self, db_session, strategy):
        start = dt.datetime(2027, 4, 1, 0, 0, tzinfo=UTC)
        _leads(db_session, strategy, 1, start)
        _leads(db_session, strategy, 1, start - dt.timedelta(seconds=1), tag="b")
        assert lead_target.sourced_this_month(db_session, strategy.id, DAY_1) == 1

    def test_a_naive_now_is_read_as_utc(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        assert (lead_target.next_batch_size(db_session, strategy, DAY_1.replace(tzinfo=None))
                == lead_target.next_batch_size(db_session, strategy, DAY_1))

    def test_fruitless_searches_are_bounded_per_day(self, db_session, strategy):
        """A source that returns nobody new must not be searched every hour:
        the day's batches stop at the number the quota needs plus EXTRA_BATCHES_PER_DAY."""
        lead_target.set_target(db_session, strategy, 3000)      # 100 a day = 2 batches
        db_session.commit()
        _switch_on(db_session)
        allowed = 2 + lead_target.EXTRA_BATCHES_PER_DAY
        for i in range(allowed):
            db_session.add(m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                                       stage=m.BatchStage.FINALIZED, icp_criteria_json=ICP,
                                       created_at=DAY_1 - dt.timedelta(hours=i + 1)))
            if i == allowed - 2:
                db_session.commit()
                assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 50
        db_session.commit()
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 0
        assert "searches" in lead_target.describe(db_session, strategy, DAY_1)["reason"]


class TestCeilings:
    def test_plan_room_smaller_than_the_paced_size_wins(self, db_session):
        """Case 7. Free allows 100 leads per strategy; 80 are there."""
        owner = _owner(db_session, "free@leadpilot.dev", m.PlanTier.FREE)
        strategy = _strategy(db_session, owner)
        lead_target.set_target(db_session, strategy, 100)
        db_session.commit()
        _switch_on(db_session)
        _leads(db_session, strategy, 80, dt.datetime(2027, 3, 10, tzinfo=UTC))
        # The month's pacing alone would ask for 4 on the first of 30 days...
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 4
        # ...and on the last day for all 100, where the 20 of plan room wins.
        assert lead_target.next_batch_size(db_session, strategy, LAST_DAY) == 20
        described = lead_target.describe(db_session, strategy, LAST_DAY)
        assert described["plan_room"] == 20
        assert "plan" in described["reason"]

    def test_a_full_plan_starts_nothing_and_says_why(self, db_session):
        owner = _owner(db_session, "free@leadpilot.dev", m.PlanTier.FREE)
        strategy = _strategy(db_session, owner)
        lead_target.set_target(db_session, strategy, 100)
        db_session.commit()
        _switch_on(db_session)
        _leads(db_session, strategy, 100, dt.datetime(2027, 3, 10, tzinfo=UTC))
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 0
        assert "plan" in lead_target.describe(db_session, strategy, DAY_1)["reason"]

    def test_the_per_run_setting_bounds_a_batch(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 9000)       # 300 a day
        db_session.commit()
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 50
        system_settings.set(db_session, lead_target.PER_RUN, 120)
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 120

    def test_per_run_above_leads_max_per_run_is_refused(self, db_session):
        """Case 13."""
        assert settings.leads_max_per_run == 200
        with pytest.raises(system_settings.SettingTypeError):
            system_settings.set(db_session, lead_target.PER_RUN, 201)
        assert system_settings.get(db_session, lead_target.PER_RUN) == 50
        assert system_settings.set(db_session, lead_target.PER_RUN, 200) == 200

    def test_a_hand_written_per_run_row_above_the_ceiling_reads_as_the_default(
            self, db_session, strategy):
        # A row written past set() must not widen a batch (M-82).
        db_session.add(m.SystemSetting(key=lead_target.PER_RUN, value_json={"v": 100000}))
        db_session.commit()
        lead_target.set_target(db_session, strategy, 9000)
        db_session.commit()
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 50

    def test_per_run_zero_starts_nothing(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        system_settings.set(db_session, lead_target.PER_RUN, 0)
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 0

    def test_at_the_spend_cap_nothing_is_sourced_and_describe_says_so(
            self, db_session, strategy, scale_owner, monkeypatch):
        from app.services import spend_guard

        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _switch_on(db_session)
        monkeypatch.setattr(spend_guard, "enabled", lambda db: True)
        monkeypatch.setattr(spend_guard, "cap_micros", lambda db, user_id: 5_000_000)
        monkeypatch.setattr(spend_guard, "month_spend",
                            lambda db, user_id, now=None: {"total_micros": 5_000_000})
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 0
        assert "spend cap" in lead_target.describe(db_session, strategy, DAY_1)["reason"]

    def test_under_the_spend_cap_pacing_is_unchanged(
            self, db_session, strategy, monkeypatch):
        from app.services import spend_guard

        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        monkeypatch.setattr(spend_guard, "enabled", lambda db: True)
        monkeypatch.setattr(spend_guard, "cap_micros", lambda db, user_id: 5_000_000)
        monkeypatch.setattr(spend_guard, "month_spend",
                            lambda db, user_id, now=None: {"total_micros": 4_999_999})
        assert lead_target.next_batch_size(db_session, strategy, DAY_1) == 50


class TestSettingATarget:
    def test_a_target_above_scales_limit_is_refused_and_nothing_is_stored(
            self, db_session, strategy):
        """Case 6. Requirement changed 2026-12-13 (GAP-PRICE-07, founder
        decision): Scale allows 1,000,000 leads per strategy, was 10,000 --
        so 90,000 is now ACCEPTED and the refusal is pinned one above the
        new limit."""
        with pytest.raises(lead_target.TargetAbovePlan) as refused:
            lead_target.set_target(db_session, strategy, SCALE_LIMIT + 1)
        assert refused.value.limit == SCALE_LIMIT
        assert "1,000,000" in str(refused.value)
        assert strategy.monthly_lead_target is None

    def test_90000_on_scale_is_accepted(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 90_000)
        assert strategy.monthly_lead_target == 90_000

    def test_the_plan_limit_itself_is_accepted(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, SCALE_LIMIT)
        assert strategy.monthly_lead_target == SCALE_LIMIT

    def test_an_unlimited_plan_stops_at_the_absolute_maximum(self, db_session):
        owner = _owner(db_session, "ent@leadpilot.dev", m.PlanTier.ENTERPRISE)
        strategy = _strategy(db_session, owner)
        assert lead_target.ABSOLUTE_MAX == 100_000
        with pytest.raises(lead_target.TargetAbovePlan):
            lead_target.set_target(db_session, strategy, lead_target.ABSOLUTE_MAX + 1)
        lead_target.set_target(db_session, strategy, lead_target.ABSOLUTE_MAX)
        assert strategy.monthly_lead_target == lead_target.ABSOLUTE_MAX

    @pytest.mark.parametrize("bad", [0, -1, True, 2.5, "100", None])
    def test_anything_but_a_whole_number_from_1_is_refused(self, db_session, strategy, bad):
        with pytest.raises(lead_target.InvalidTarget):
            lead_target.set_target(db_session, strategy, bad)
        assert strategy.monthly_lead_target is None

    def test_clear_returns_the_column_to_null(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 500)
        db_session.commit()
        lead_target.clear_target(db_session, strategy)
        db_session.commit()
        assert strategy.monthly_lead_target is None

    def test_describe_reports_every_number(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _switch_on(db_session)
        _leads(db_session, strategy, 30, DAY_1)
        described = lead_target.describe(db_session, strategy, DAY_1)
        assert described == {
            "monthly_lead_target": 3000, "enabled": True, "month": "2027-04",
            "sourced_this_month": 30, "sourced_today": 30, "remaining": 2970,
            "days_left": 30, "daily_quota": 100, "per_run": 50, "plan_limit": SCALE_LIMIT,
            "plan_room": SCALE_LIMIT - 30, "next_batch_size": 50, "reason": None,
        }

    def test_describe_says_when_the_switch_is_off(self, db_session, strategy):
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        described = lead_target.describe(db_session, strategy, DAY_1)
        assert described["enabled"] is False
        assert "switched off" in described["reason"]

    def test_describe_says_when_the_month_cannot_reach_the_target(self, db_session, strategy):
        # 9,000 with one day left: the per-run size and the day's searches
        # cannot deliver it, and the owner is told rather than left to wait.
        lead_target.set_target(db_session, strategy, 9000)
        db_session.commit()
        _switch_on(db_session)
        described = lead_target.describe(db_session, strategy, LAST_DAY)
        assert described["next_batch_size"] == 50
        assert "cannot be reached" in described["reason"]


class TestExistingRefusalsStillHold:
    def test_a_batch_in_flight_starts_nothing(self, db_session, strategy, chains):
        """Case 8."""
        lead_target.set_target(db_session, strategy, 3000)
        db_session.add(m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                                   stage=m.BatchStage.ENRICHING, icp_criteria_json=ICP))
        db_session.commit()
        _switch_on(db_session)
        result = lead_tasks.lead_target_top_up_impl(db_session, now=DAY_1)
        assert result == {"started": 0, "skipped": 1}
        assert chains == []

    def test_start_discovery_batch_still_raises_in_flight(self, db_session, strategy):
        db_session.add(m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                                   stage=m.BatchStage.VERIFYING, icp_criteria_json=ICP))
        db_session.commit()
        with pytest.raises(lead_tasks.DiscoveryInFlight):
            lead_tasks.start_discovery_batch(db_session, strategy.id, icp_criteria=ICP,
                                             requested_leads=20)

    def test_no_criteria_is_no_icp_and_nothing_starts(self, db_session, scale_owner, chains):
        """Case 9."""
        strategy = _strategy(db_session, scale_owner, criteria=None)
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _switch_on(db_session)
        result = lead_tasks.lead_target_top_up_impl(db_session, now=DAY_1)
        assert result == {"started": 0, "skipped": 0, "no_icp": 1}
        assert chains == []

    def test_a_paused_campaign_is_not_swept(self, db_session, scale_owner, chains):
        """Case 10."""
        strategy = _strategy(db_session, scale_owner, state="paused_manual")
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _switch_on(db_session)
        result = lead_tasks.lead_target_top_up_impl(db_session, now=DAY_1)
        assert result == {"started": 0, "skipped": 0}
        assert chains == []

    def test_the_top_up_leaves_untargeted_strategies_to_the_daily_job(
            self, db_session, scale_owner, strategy, chains):
        other = _strategy(db_session, scale_owner)       # active, criteria, no target
        lead_target.set_target(db_session, strategy, 3000)
        db_session.commit()
        _switch_on(db_session)
        result = lead_tasks.lead_target_top_up_impl(db_session, now=DAY_1)
        assert result == {"started": 1, "skipped": 0}
        assert _new_batches(db_session, other) == []

    def test_a_failed_publish_is_counted_and_the_sweep_goes_on(
            self, db_session, scale_owner, strategy, monkeypatch):
        second = _strategy(db_session, scale_owner)
        for s in (strategy, second):
            lead_target.set_target(db_session, s, 3000)
        db_session.commit()
        _switch_on(db_session)

        def _broker_down(batch_id):
            raise RuntimeError("broker unreachable")

        monkeypatch.setattr(lead_tasks, "start_lead_chain", _broker_down)
        result = lead_tasks.lead_target_top_up_impl(db_session, now=DAY_1)
        assert result == {"started": 0, "skipped": 0, "publish_failed": 2}


class TestTheBeatEntry:
    def test_hourly_on_the_pipeline_queue(self):
        from app.workers.celery_app import celery_app

        entry = celery_app.conf.beat_schedule["lead-target-top-up"]
        assert entry["task"] == "leadpilot.leads.lead_target_top_up"
        assert entry["task"] in celery_app.tasks
        route = celery_app.amqp.router.route({}, entry["task"])
        assert route["queue"].name == "pipeline"


class TestRoutes:
    @pytest.fixture()
    def mine(self, db_session, test_user) -> m.Strategy:
        test_user.plan = m.PlanTier.SCALE
        return _strategy(db_session, test_user)

    @pytest.fixture()
    def theirs(self, db_session) -> m.Strategy:
        other = _owner(db_session, "someone-else@leadpilot.dev", m.PlanTier.SCALE)
        strategy = _strategy(db_session, other)
        lead_target.set_target(db_session, strategy, 700)
        db_session.commit()
        return strategy

    @staticmethod
    def _url(strategy) -> str:
        return f"/strategies/{strategy.id}/lead-target"

    def test_get_with_no_target(self, client, mine):
        got = client.get(self._url(mine))
        assert got.status_code == 200, got.text
        body = got.json()
        assert body["strategy_id"] == str(mine.id)
        assert body["monthly_lead_target"] is None
        assert body["next_batch_size"] == 0

    def test_put_stores_it_and_get_reads_it_back(self, client, mine, db_session):
        put = client.put(self._url(mine), json={"monthly_lead_target": 3000})
        assert put.status_code == 200, put.text
        assert put.json()["monthly_lead_target"] == 3000
        db_session.refresh(mine)
        assert mine.monthly_lead_target == 3000          # persisted, not echoed (M-74)
        got = client.get(self._url(mine))
        assert got.status_code == 200
        assert got.json()["monthly_lead_target"] == 3000
        assert got.json()["plan_limit"] == SCALE_LIMIT

    def test_delete_clears_it_and_is_idempotent(self, client, mine, db_session):
        client.put(self._url(mine), json={"monthly_lead_target": 3000})
        first = client.delete(self._url(mine))
        second = client.delete(self._url(mine))
        assert first.status_code == 200 and second.status_code == 200
        assert second.json()["monthly_lead_target"] is None
        db_session.refresh(mine)
        assert mine.monthly_lead_target is None
        assert client.get(self._url(mine)).json()["monthly_lead_target"] is None

    def test_above_the_plan_is_422_lead_target_above_plan_and_nothing_is_stored(
            self, client, mine, db_session):
        # Requirement changed 2026-12-13 (GAP-PRICE-07): Scale's limit is
        # 1,000,000, so the refused value is one above it, not 90,000.
        r = client.put(self._url(mine), json={"monthly_lead_target": SCALE_LIMIT + 1})
        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "lead_target_above_plan"
        assert "1,000,000" in detail["message"]
        db_session.refresh(mine)
        assert mine.monthly_lead_target is None

    @pytest.mark.parametrize("bad", [0, -3])
    def test_a_number_below_one_is_422_lead_target_invalid(self, client, mine, bad):
        r = client.put(self._url(mine), json={"monthly_lead_target": bad})
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "lead_target_invalid"

    def test_another_accounts_strategy_is_404_on_all_three(self, client, theirs, db_session):
        """Case 12 (R-C4): a real strategy that belongs to someone else."""
        assert client.get(self._url(theirs)).status_code == 404
        assert client.put(self._url(theirs),
                          json={"monthly_lead_target": 5}).status_code == 404
        assert client.delete(self._url(theirs)).status_code == 404
        db_session.refresh(theirs)
        assert theirs.monthly_lead_target == 700, "another account's target was changed"

    def test_a_missing_strategy_is_the_same_404(self, client):
        assert client.get(f"/strategies/{uuid.uuid4()}/lead-target").status_code == 404

    def test_the_writes_are_rate_limited_inside_the_handler(self, client, mine, monkeypatch):
        from app.api import strategies as api

        seen: list[tuple] = []
        monkeypatch.setattr(api, "enforce_rate_limit",
                            lambda identity, scope, setting, *a, **k: seen.append(
                                (identity, scope, setting)))
        client.put(self._url(mine), json={"monthly_lead_target": 10})
        client.delete(self._url(mine))
        client.get(self._url(mine))
        assert [scope for _, scope, _ in seen] == ["lead_target_write", "lead_target_write"]
