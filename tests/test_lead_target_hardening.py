"""The "searches per day" ceiling holds whatever else is true of the strategy
(docs/features/monthly-lead-target.md, "Every ceiling"). Found by review: the
ceiling was the last `elif` of a chain, so a strategy whose plan room was
below the month's remainder paid for the same fruitless search every hour.

Offline, pinned clock, synthetic rows (R-G6, R-S5).
"""
from __future__ import annotations

import datetime as dt
import math

from app.db import models as m
from app.services import lead_target
from app.workers import lead_tasks
from tests.test_lead_target import (  # noqa: F401 -- fixtures
    DAY_1, UTC, _finish_batches, _leads, _new_batches, _owner, _strategy, _switch_on, chains,
    scale_owner, strategy,
)


def _fruitless_day(db, strategy, day) -> int:
    """24 hourly top-ups; every search finishes having found nobody new."""
    started = 0
    for hour in range(24):
        now = day.replace(hour=hour, minute=5)
        out = lead_tasks.lead_target_top_up_impl(db, now=now)
        for batch in _new_batches(db, strategy):
            batch.created_at = now
        db.commit()
        started += out.get("started", 0)
        _finish_batches(db, strategy, now, 0, tag=f"h{hour}")
    return started


def _allowed(target: int, per_run: int = 50) -> int:
    quota = math.ceil(target / 30)
    return math.ceil(quota / per_run) + lead_target.EXTRA_BATCHES_PER_DAY


def test_the_ceiling_holds_in_the_plain_case(db_session, strategy, chains):
    _switch_on(db_session)
    lead_target.set_target(db_session, strategy, 3000)
    db_session.commit()
    assert _fruitless_day(db_session, strategy, DAY_1) == _allowed(3000)


def test_the_ceiling_holds_when_plan_room_is_below_the_months_remainder(
        db_session, chains):
    # Requirement changed 2026-12-13 (GAP-PRICE-07, founder decision): Scale
    # allows 1,000,000 leads per strategy, so 9,000 old leads no longer leave
    # it short of room. The same case is built on Starter (limit 500): 300
    # leads from an earlier month leave room for 200, below a 500 target.
    owner = _owner(db_session, "starter-room@leadpilot.dev", m.PlanTier.STARTER)
    strategy = _strategy(db_session, owner)
    _switch_on(db_session)
    _leads(db_session, strategy, 300, dt.datetime(2027, 2, 10, tzinfo=UTC), tag="old")
    lead_target.set_target(db_session, strategy, 500)
    db_session.commit()
    assert _fruitless_day(db_session, strategy, DAY_1) == _allowed(500)
    pacing = lead_target._pace(db_session, strategy, DAY_1.replace(hour=23, minute=30))
    assert pacing.size == 0
    # both facts are said: the plan cannot hold the target, and today is done
    assert "plan allows only" in pacing.reason and "No more searches run today" in pacing.reason


def test_the_ceiling_holds_when_the_target_is_out_of_reach(db_session, strategy, chains):
    _switch_on(db_session, lead_target_max_leads_per_run=1)
    lead_target.set_target(db_session, strategy, 3000)
    db_session.commit()
    # 100 a day is wanted and one search an hour of one lead cannot reach it:
    # every hourly search is inside the ceiling (100 + 2), so all 24 run.
    assert _fruitless_day(db_session, strategy, DAY_1) == 24
    pacing = lead_target._pace(db_session, strategy, DAY_1.replace(hour=23, minute=30))
    assert "cannot be reached" in pacing.reason
