"""Find three times the lead target: the arithmetic, and nothing else.

WHY THIS EXISTS (docs/features/run-pipeline-v2-lead-target.md)
    The owner: "then Vectorae Start Finding Leads it find 3x leads of leads
    target", clarified as "3x OF TARGETED leads for example user ask for 90,000
    leads per month so Vectorae find 270,000". `app/services/lead_target_multiplier.py`
    turns `strategies.monthly_lead_target` into that goal and into the size one
    run may ask for. Nothing calls it yet.

WHAT IS AT RISK, and therefore what this file pins
  1. THE NUMBER. 90,000 -> 270,000, and no target -> no goal (never a default).
  2. MONEY. The multiplier is for the free dataset source only; a paid
     provider's number is never multiplied.
  3. TENANCY (R-C4). Leads are counted for one strategy AND one owner.
  4. NO SILENT CLAMP (M-73). Every ceiling that bounds a run is named in the
     answer, and the module's own per-run ceiling can carry three times the
     largest target any plan may store.
  5. NO WRITES. Every statement the module issues is a SELECT.

Offline and deterministic (R-G6): SQLite, no network, `now` pinned and every
`created_at` written explicitly (M-69).
"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import event

from app.core import plans
from app.db import models as m
from app.services import business_dataset, lead_target
from app.services import lead_target_multiplier as ltm
from app.workers import lead_tasks

UTC = dt.timezone.utc
#: Day 1 of a 30-day month, noon.
DAY_1 = dt.datetime(2027, 4, 1, 12, 0, tzinfo=UTC)
DAY_16 = dt.datetime(2027, 4, 16, 12, 0, tzinfo=UTC)
LAST_DAY = dt.datetime(2027, 4, 30, 12, 0, tzinfo=UTC)
MARCH_31_LATE = dt.datetime(2027, 3, 31, 23, 59, 59, tzinfo=UTC)
APRIL_1_FIRST = dt.datetime(2027, 4, 1, 0, 0, 0, tzinfo=UTC)
MAY_1_FIRST = dt.datetime(2027, 5, 1, 0, 0, 0, tzinfo=UTC)

ICP = {"industries": ["fire protection services"], "locations": ["Texas"]}


def _owner(db, email: str, plan: m.PlanTier = m.PlanTier.ENTERPRISE) -> m.User:
    user = m.User(email=email, email_verified=True, plan=plan)
    db.add(user)
    db.flush()
    return user


def _strategy(db, owner: m.User, target: int | None = None) -> m.Strategy:
    product = m.Product(user=owner, name="P", description="p", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS,
                          monthly_lead_target=target)
    db.add(strategy)
    db.commit()
    return strategy


def _leads(db, strategy, count: int, when: dt.datetime, *, tag: str = "a",
           status: m.LeadStatus | None = None) -> None:
    """`count` synthetic leads created at `when` (written, never defaulted: M-69)."""
    for i in range(count):
        extra = {"status": status} if status is not None else {}
        db.add(m.Lead(strategy_id=strategy.id, source=business_dataset.SOURCE,
                      external_id=f"{tag}-{i}", created_at=when, **extra))
    db.commit()


@pytest.fixture()
def on(monkeypatch) -> None:
    monkeypatch.setattr(ltm, "ENABLED", True)


@pytest.fixture()
def owner(db_session) -> m.User:
    return _owner(db_session, "owner@leadpilot.dev")


def _plan(db, strategy, owner, now=DAY_1, **kw) -> ltm.RunPlan:
    return ltm.plan_for_run(db, strategy, now=now, owner_user_id=owner.id, **kw)


class TestTheNumber:
    def test_the_multiplier_is_three(self):
        assert ltm.SOURCING_MULTIPLIER == 3

    def test_ninety_thousand_means_two_hundred_and_seventy_thousand(self, db_session, owner):
        strategy = _strategy(db_session, owner, 90_000)
        assert ltm.monthly_sourcing_goal(strategy) == 270_000

    def test_no_target_is_no_goal_never_a_default(self, db_session, owner):
        assert ltm.monthly_sourcing_goal(_strategy(db_session, owner, None)) is None

    @pytest.mark.parametrize("junk", [0, -5, True, "90000", 1.5])
    def test_a_junk_target_is_read_as_no_target(self, junk):
        class Row:
            monthly_lead_target = junk
        assert ltm.monthly_sourcing_goal(Row()) is None

    def test_no_target_asks_for_nothing_and_says_why(self, db_session, owner, on):
        plan = _plan(db_session, _strategy(db_session, owner, None), owner)
        assert (plan.this_run, plan.monthly_goal, plan.reason) == (0, None, ltm.NO_TARGET)


class TestOffByDefault:
    def test_the_flag_is_off(self):
        assert ltm.ENABLED is False
        assert ltm.enabled() is False

    @pytest.mark.parametrize("junk", [1, "true", None, [True]])
    def test_only_the_literal_true_switches_it_on(self, monkeypatch, junk):
        monkeypatch.setattr(ltm, "ENABLED", junk)
        assert ltm.enabled() is False

    def test_off_asks_for_nothing_but_still_shows_the_arithmetic(self, db_session, owner):
        plan = _plan(db_session, _strategy(db_session, owner, 90_000), owner)
        assert plan.enabled is False
        assert (plan.this_run, plan.reason) == (0, ltm.FLAG_OFF)
        assert plan.monthly_goal == 270_000


class TestPaidSourcesAreNotMultiplied:
    def test_the_dataset_is_the_only_free_source(self):
        assert ltm.FREE_SOURCES == frozenset({business_dataset.SOURCE})

    def test_the_dataset_gets_three_times(self):
        allowed = ltm.allowance_for_source(100, business_dataset.SOURCE)
        assert (allowed.leads, allowed.multiplier, allowed.reason) == (300, 3, None)

    @pytest.mark.parametrize("paid", ["apollo", "hunter", "Apollo", "", None, "something_new"])
    def test_anything_else_keeps_its_own_number(self, paid):
        allowed = ltm.allowance_for_source(100, paid)
        assert (allowed.leads, allowed.multiplier) == (100, 1)
        assert allowed.reason == ltm.PAID_SOURCE_NOT_MULTIPLIED

    def test_a_paid_source_plans_toward_the_target_itself(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 600)
        plan = _plan(db_session, strategy, owner, source="apollo")
        assert (plan.monthly_goal, plan.multiplier) == (600, 1)
        assert plan.source_reason == ltm.PAID_SOURCE_NOT_MULTIPLIED
        assert plan.this_run == 20                      # 600 over 30 days
        assert ltm.monthly_sourcing_goal(strategy, "apollo") == 600


class TestCounting:
    def test_already_sourced_is_per_strategy_and_per_owner(self, db_session, owner, on):
        mine = _strategy(db_session, owner, 1_000)
        sibling = _strategy(db_session, owner, 1_000)
        other_owner = _owner(db_session, "other@leadpilot.dev")
        theirs = _strategy(db_session, other_owner, 1_000)
        _leads(db_session, mine, 7, DAY_1, tag="m")
        _leads(db_session, sibling, 11, DAY_1, tag="s")
        _leads(db_session, theirs, 13, DAY_1, tag="t")
        assert _plan(db_session, mine, owner).sourced_this_month == 7
        assert _plan(db_session, theirs, other_owner).sourced_this_month == 13

    def test_another_accounts_strategy_is_refused_and_counts_nothing(self, db_session,
                                                                      owner, on):
        other_owner = _owner(db_session, "other@leadpilot.dev")
        theirs = _strategy(db_session, other_owner, 1_000)
        _leads(db_session, theirs, 13, DAY_1, tag="t")
        plan = _plan(db_session, theirs, owner)
        assert (plan.this_run, plan.reason) == (0, ltm.NOT_OWNER)
        assert plan.sourced_this_month == 0 and plan.monthly_goal is None

    def test_the_month_is_the_utc_calendar_month(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 1_000)
        _leads(db_session, strategy, 5, MARCH_31_LATE, tag="mar")
        _leads(db_session, strategy, 3, APRIL_1_FIRST, tag="apr")
        _leads(db_session, strategy, 2, MAY_1_FIRST, tag="may")
        plan = _plan(db_session, strategy, owner, now=LAST_DAY)
        assert (plan.month, plan.sourced_this_month, plan.days_left) == ("2027-04", 3, 1)
        assert plan.remaining == 3_000 - 3
        assert _plan(db_session, strategy, owner, now=MAY_1_FIRST).sourced_this_month == 2

    def test_a_naive_now_is_read_as_utc(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 1_000)
        _leads(db_session, strategy, 3, APRIL_1_FIRST)
        naive = DAY_1.replace(tzinfo=None)
        assert _plan(db_session, strategy, owner, now=naive) == _plan(db_session, strategy, owner)

    def test_a_dropped_lead_was_still_sourced(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 1_000)
        _leads(db_session, strategy, 4, DAY_1, status=m.LeadStatus.DROPPED)
        assert _plan(db_session, strategy, owner).sourced_this_month == 4


class TestThisRun:
    def test_ninety_thousand_on_day_one_is_bounded_by_the_per_run_ceiling(self, db_session,
                                                                          owner, on):
        plan = _plan(db_session, _strategy(db_session, owner, 90_000), owner)
        assert (plan.monthly_goal, plan.remaining, plan.days_left) == (270_000, 270_000, 30)
        assert plan.daily_share == 9_000
        assert (plan.this_run, plan.limited_by) == (ltm.PER_RUN_CEILING, ltm.BY_PER_RUN)
        assert plan.reason is None

    def test_a_small_goal_is_spread_over_the_days_left(self, db_session, owner, on):
        plan = _plan(db_session, _strategy(db_session, owner, 100), owner)   # goal 300
        assert (plan.daily_share, plan.this_run, plan.limited_by) == (10, 10, ltm.BY_DAILY_SHARE)

    def test_todays_leads_count_against_todays_share(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 100)
        _leads(db_session, strategy, 4, DAY_1)
        plan = _plan(db_session, strategy, owner)
        assert (plan.sourced_today, plan.daily_share, plan.this_run) == (4, 10, 6)

    def test_todays_share_met_asks_for_nothing(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 100)
        _leads(db_session, strategy, 10, DAY_1)
        plan = _plan(db_session, strategy, owner)
        assert (plan.this_run, plan.reason) == (0, ltm.DAILY_SHARE_MET)

    def test_the_goal_already_met_asks_for_nothing(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 2)          # goal 6
        _leads(db_session, strategy, 6, APRIL_1_FIRST)
        plan = _plan(db_session, strategy, owner, now=DAY_16)
        assert (plan.remaining, plan.this_run, plan.reason) == (0, 0, ltm.GOAL_MET)

    def test_more_than_the_goal_is_still_zero_never_negative(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 2)
        _leads(db_session, strategy, 9, APRIL_1_FIRST)
        plan = _plan(db_session, strategy, owner, now=DAY_16)
        assert (plan.remaining, plan.this_run) == (0, 0)

    def test_the_last_day_asks_for_what_is_left(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 100)
        _leads(db_session, strategy, 280, DAY_16)
        plan = _plan(db_session, strategy, owner, now=LAST_DAY)
        assert (plan.remaining, plan.this_run, plan.limited_by) == (20, 20, ltm.BY_GOAL)


class TestCeilingsVersusPlans:
    """M-73: a module constant must never silently clamp what a plan sells."""

    def test_the_per_run_ceiling_is_the_size_the_worker_is_known_to_carry(self):
        assert ltm.PER_RUN_CEILING == lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN

    def test_the_ceiling_carries_three_times_the_owners_target(self):
        """Requirement changed 2026-12-13 (owner decision, on master in
        `app/core/plans.py`): Growth sells a 100,000 target and Scale 10,000,000.
        This used to assert the worker could carry 3x the LARGEST storable
        target; it cannot (336,000 a month), and raising PER_RUN_CEILING is a
        worker-memory decision (M-38), not a test edit. What is pinned now: the
        owner's stated 90,000 target fits at 3x, and the true capacity is a
        number a reader can see."""
        shortest_month = 28
        capacity = ltm.PER_RUN_CEILING * ltm.RUNS_PER_DAY * shortest_month
        assert capacity == 336_000
        assert capacity >= ltm.SOURCING_MULTIPLIER * 90_000

    def test_a_plan_sells_more_than_the_worker_can_carry_and_it_is_said(
            self, db_session):
        """A Scale target above capacity / 3 is not refused and not hidden: the
        plan names the throughput shortfall."""
        limit = plans.get_plan(m.PlanTier.SCALE.value)["max_leads_per_strategy"]
        capacity = ltm.PER_RUN_CEILING * ltm.RUNS_PER_DAY * 31
        assert ltm.SOURCING_MULTIPLIER * limit > capacity
        user = _owner(db_session, "scale-cap@leadpilot.dev", m.PlanTier.SCALE)
        strategy = _strategy(db_session, user, limit)
        assert ltm.SHORT_THROUGHPUT in _plan(db_session, strategy, user).shortfalls

    @pytest.mark.parametrize("tier", [t for t in m.PlanTier
                                      if plans.get_plan(t.value)["max_leads_per_strategy"] != -1])
    def test_a_plans_own_lead_room_wins_and_is_named(self, db_session, on, tier):
        """The plan's `max_leads_per_strategy` is a total for the strategy, so
        three times a target at that limit cannot fit. Said, not hidden."""
        limit = plans.get_plan(tier.value)["max_leads_per_strategy"]
        user = _owner(db_session, f"{tier.value}@leadpilot.dev", tier)
        strategy = _strategy(db_session, user, limit)
        plan = _plan(db_session, strategy, user)
        assert plan.plan_room == limit
        assert plan.monthly_goal == 3 * limit
        assert ltm.SHORT_PLAN_ROOM in plan.shortfalls
        assert plan.this_run <= limit

    def test_a_full_strategy_asks_for_nothing(self, db_session, on):
        user = _owner(db_session, "free@leadpilot.dev", m.PlanTier.FREE)
        strategy = _strategy(db_session, user, 100)
        _leads(db_session, strategy, 100, MARCH_31_LATE)
        plan = _plan(db_session, strategy, user)
        assert (plan.plan_room, plan.this_run, plan.reason) == (0, 0, ltm.PLAN_ROOM_FULL)

    def test_the_room_is_the_chains_own_rule(self, db_session, on):
        """Dropped leads free room, exactly as lead_tasks.strategy_lead_room says."""
        user = _owner(db_session, "starter@leadpilot.dev", m.PlanTier.STARTER)
        strategy = _strategy(db_session, user, 100)
        _leads(db_session, strategy, 30, MARCH_31_LATE, tag="kept")
        _leads(db_session, strategy, 20, MARCH_31_LATE, tag="gone", status=m.LeadStatus.DROPPED)
        plan = _plan(db_session, strategy, user)
        assert plan.plan_room == lead_tasks.strategy_lead_room(db_session, strategy.id) == 470

    def test_an_unlimited_plan_has_no_room_ceiling(self, db_session, owner, on):
        plan = _plan(db_session, _strategy(db_session, owner, 90_000), owner)
        assert plan.plan_room is None and ltm.SHORT_PLAN_ROOM not in plan.shortfalls

    def test_a_month_too_short_for_the_goal_is_said(self, db_session, owner, on):
        strategy = _strategy(db_session, owner, 90_000)
        plan = _plan(db_session, strategy, owner, now=LAST_DAY)   # 270,000 in one day
        assert plan.capacity_left == ltm.PER_RUN_CEILING * ltm.RUNS_PER_DAY
        assert ltm.SHORT_THROUGHPUT in plan.shortfalls
        assert ltm.SHORT_THROUGHPUT not in _plan(db_session, strategy, owner).shortfalls


class TestDatasetSupply:
    def test_unknown_without_criteria(self, db_session, owner, on):
        plan = _plan(db_session, _strategy(db_session, owner, 100), owner)
        assert plan.dataset_matches is None

    def test_the_run_cannot_ask_for_more_than_the_dataset_holds(self, db_session, owner, on,
                                                                sourceable_dataset):
        plan = _plan(db_session, _strategy(db_session, owner, 100), owner, criteria=ICP)
        assert plan.dataset_matches == business_dataset.count(db_session, ICP) == 1
        assert (plan.this_run, plan.limited_by) == (1, ltm.BY_DATASET)
        assert ltm.SHORT_DATASET in plan.shortfalls

    def test_nothing_matching_asks_for_nothing(self, db_session, owner, on):
        plan = _plan(db_session, _strategy(db_session, owner, 100), owner, criteria=ICP)
        assert (plan.dataset_matches, plan.this_run, plan.reason) == (0, 0, ltm.DATASET_EMPTY)

    def test_criteria_that_cannot_filter_are_not_counted(self, db_session, owner, on,
                                                         sourceable_dataset):
        """`count` over unfilterable criteria is the whole table (GAP-OUT-17)."""
        plan = _plan(db_session, _strategy(db_session, owner, 100), owner,
                     criteria={"titles": ["Owner"]})
        assert plan.dataset_matches is None

    def test_a_paid_source_is_not_bounded_by_the_dataset(self, db_session, owner, on):
        plan = _plan(db_session, _strategy(db_session, owner, 600), owner,
                     source="apollo", criteria=ICP)
        assert plan.dataset_matches is None and plan.this_run == 20


class TestNoWrites:
    def test_every_statement_is_a_select_and_nothing_changes(self, db_session, owner, on,
                                                             sourceable_dataset):
        strategy = _strategy(db_session, owner, 90_000)
        _leads(db_session, strategy, 5, DAY_1)
        tables = [t for t in m.Base.metadata.sorted_tables]
        before = {t.name: db_session.execute(t.select()).all() for t in tables}
        statements: list[str] = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        engine = db_session.get_bind()
        event.listen(engine, "before_cursor_execute", record)
        try:
            for source in (business_dataset.SOURCE, "apollo"):
                _plan(db_session, strategy, owner, source=source, criteria=ICP)
            ltm.monthly_sourcing_goal(strategy)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert statements, "the plan read nothing at all"
        assert all(s.lstrip().upper().startswith("SELECT") for s in statements), statements
        assert not (db_session.new or db_session.dirty or db_session.deleted)
        assert before == {t.name: db_session.execute(t.select()).all() for t in tables}
