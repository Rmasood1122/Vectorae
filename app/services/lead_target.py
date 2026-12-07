"""A monthly lead target for one strategy, paced across the month.

WHAT THIS MODULE IS
The owner of a strategy may store a number: how many leads they want sourced
for it in a calendar month. The discovery job (`app/workers/lead_tasks.py`,
`_discover_for`) then asks this module how large its next batch should be.
This module only does arithmetic and reads counts. It starts no batch, calls
no provider and sends nothing; every refusal the job already had (a batch in
flight, no search criteria, a cleared batch, the strategy row lock, the
plan's lead room per lead, `spend_guard.batch_scope` per provider call) is
still made by the job and the chain, unchanged.

THE RULE (docs/features/monthly-lead-target.md has a worked example)
    daily quota = ceil((target - leads sourced earlier this month) / days left,
                       today included)
    next batch  = min(daily quota - leads sourced today,
                      target - leads sourced this month,
                      the per-run size,
                      the plan's lead room)
never below zero. The smallest ceiling wins. Nothing is caught up in one
burst: a month that starts late is spread over the days that remain.

OFF BY DEFAULT, TWICE
A strategy with no target (NULL, every existing strategy) is not paced. And
while the deployment setting `lead_target_enabled` is off, a stored target
paces nothing either: `paced_size` returns None and the job uses its fixed
size, exactly as before.

THE MONTH IS THE UTC CALENDAR MONTH, and "today" is the UTC day. There is no
trustworthy account time zone to use instead (GAP-OUT-12). For an owner west
of UTC the month therefore turns over in the afternoon or evening of the last
local day.

COUNTS ARE COUNTED FROM ROWS. "Sourced" is the number of `leads` rows created
for the strategy in the period, whatever their status now. A batch's own
summary is not trusted: a chain that dies part-way has still written the
leads it wrote (M-99).

`now` is always an argument, never read inside the arithmetic, so a test pins
it (M-69, M-102).
"""
from __future__ import annotations

import calendar
import datetime as dt
import math
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import Lead, LeadBatch, Strategy, User

logger = get_logger("services.lead_target")

#: Deployment switch. While off, targets may be stored but nothing paces.
FLAG = "lead_target_enabled"
#: Most leads one paced batch asks for (system setting; refused above
#: settings.leads_max_per_run by system_settings).
PER_RUN = "lead_target_max_leads_per_run"

#: The ceiling on a target for a plan whose own `max_leads_per_strategy` is
#: unlimited (-1: pro, enterprise, an operator-exempted account). Raising it
#: is a PRICING decision, not a tuning one: lead data is the largest cost line
#: of every tier and is not bounded per account per month (M-49,
#: GAP-PRICE-03), so a larger number here is a larger bill with no price
#: behind it.
ABSOLUTE_MAX = 100_000

#: Batches a strategy may start in one UTC day beyond the number its daily
#: quota needs. A source that returns nobody new leaves the quota unmet, and
#: without a bound the hourly top-up would pay for the same fruitless search
#: every hour. Two extra searches make up an ordinary shortfall (duplicates,
#: suppressed rows); after that the day is over.
EXTRA_BATCHES_PER_DAY = 2

#: The top-up runs once an hour, so a day cannot hold more batches than this
#: however large the quota. Used only to tell the owner a target is out of
#: reach; it bounds nothing by itself.
SWEEPS_PER_DAY = 24


class InvalidTarget(ValueError):
    """The requested target cannot be stored. Carries a fixed sentence."""


class TargetAbovePlan(InvalidTarget):
    """The target is above the most this account's plan allows one strategy.
    `limit` is that number. Refused, never clamped: a silently clamped target
    is how a customer comes to believe they bought more leads than they did."""

    def __init__(self, limit: int, message: str) -> None:
        self.limit = limit
        super().__init__(message)


def enabled(db: Session) -> bool:
    from app.services import system_settings  # noqa: PLC0415

    return bool(system_settings.get(db, FLAG))


def per_run(db: Session) -> int:
    """The per-run size in force: the setting, never above
    settings.leads_max_per_run. A stored row of the wrong type or above the
    ceiling is read by system_settings as the default (M-82)."""
    from app.services import system_settings  # noqa: PLC0415

    value = system_settings.get(db, PER_RUN)
    if isinstance(value, bool) or not isinstance(value, int):
        value = system_settings.DEFAULTS[PER_RUN][0]
    return max(0, min(value, int(settings.leads_max_per_run)))


def _owner(db: Session, strategy: Strategy) -> User | None:
    from app.services import notifications  # noqa: PLC0415

    owner_id = notifications.owner_of_strategy(db, strategy)
    return db.get(User, owner_id) if owner_id else None


def target_ceiling(owner: User) -> tuple[int, bool]:
    """(the highest target this owner may store, whether the plan set it).

    The plan's `max_leads_per_strategy`; ABSOLUTE_MAX when that is unlimited."""
    from app.core.plans import plan_limit_remaining  # noqa: PLC0415

    limit = plan_limit_remaining(owner, "max_leads_per_strategy", 0)
    if limit is None:
        return ABSOLUTE_MAX, False
    return int(limit), True


def set_target(db: Session, strategy: Strategy, target) -> Strategy:
    """Store `target` as the strategy's monthly lead target.

    A whole number from 1 to the owner's plan limit for one strategy. Anything
    else raises InvalidTarget; a number above the limit raises TargetAbovePlan
    naming the limit. Nothing is stored on a refusal."""
    if type(target) is not int or target < 1:
        raise InvalidTarget("The monthly lead target must be a whole number of at least 1.")
    owner = _owner(db, strategy)
    if owner is None:
        raise InvalidTarget("This strategy has no owner on record, so no target can be set.")
    ceiling, from_plan = target_ceiling(owner)
    if target > ceiling:
        if from_plan:
            from app.core.plans import get_plan  # noqa: PLC0415

            plan_name = getattr(owner.plan, "value", owner.plan) or "free"
            raise TargetAbovePlan(ceiling, (
                f"A monthly lead target cannot be above {ceiling:,}, the most leads one "
                f"strategy may hold on the {get_plan(plan_name)['display_name']} plan. "
                f"Nothing was stored."))
        raise TargetAbovePlan(ceiling, (
            f"A monthly lead target cannot be above {ceiling:,}, the most this deployment "
            f"allows for one strategy in a month. Nothing was stored."))
    strategy.monthly_lead_target = target
    db.flush()
    return strategy


def clear_target(db: Session, strategy: Strategy) -> Strategy:
    """Remove the target. The discovery job returns to its fixed size."""
    strategy.monthly_lead_target = None
    db.flush()
    return strategy


def _utc(now: dt.datetime) -> dt.datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=dt.timezone.utc)
    return now.astimezone(dt.timezone.utc)


def _leads_since(db: Session, strategy_id, since: dt.datetime) -> int:
    return int(db.execute(
        select(func.count(Lead.id)).where(Lead.strategy_id == strategy_id,
                                          Lead.created_at >= since)
    ).scalar_one() or 0)


def sourced_this_month(db: Session, strategy_id, now: dt.datetime) -> int:
    """Lead rows created for the strategy since the start of the UTC calendar
    month `now` falls in. Rows of every status count, dropped ones included:
    a dropped lead was still searched for and paid for."""
    now = _utc(now)
    return _leads_since(db, strategy_id,
                        now.replace(day=1, hour=0, minute=0, second=0, microsecond=0))


def sourced_today(db: Session, strategy_id, now: dt.datetime) -> int:
    """Lead rows created for the strategy since the start of the UTC day."""
    now = _utc(now)
    return _leads_since(db, strategy_id,
                        now.replace(hour=0, minute=0, second=0, microsecond=0))


def _batches_today(db: Session, strategy_id, now: dt.datetime) -> int:
    day_start = _utc(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(db.execute(
        select(func.count(LeadBatch.id)).where(LeadBatch.strategy_id == strategy_id,
                                               LeadBatch.created_at >= day_start)
    ).scalar_one() or 0)


def _at_spend_cap(db: Session, owner: User | None, now: dt.datetime) -> bool:
    """Has the owner's account reached its own monthly spend cap? A read
    only. The cap itself is enforced per provider call by
    spend_guard.batch_scope; this only stops a batch being created that the
    guard would stop at its first call."""
    from app.services import spend_guard  # noqa: PLC0415

    if owner is None or not spend_guard.enabled(db):
        return False
    cap = spend_guard.cap_micros(db, owner.id)
    if cap is None:
        return False
    return int(spend_guard.month_spend(db, owner.id, now)["total_micros"]) >= cap


@dataclass(frozen=True)
class Pacing:
    """Every number behind one answer, so `describe` and `next_batch_size`
    cannot disagree."""
    target: int
    month: str
    sourced_month: int
    sourced_today: int
    remaining: int
    days_left: int
    daily_quota: int
    per_run: int
    plan_room: int | None
    size: int
    reason: str | None


def _pace(db: Session, strategy: Strategy, now: dt.datetime) -> Pacing | None:
    """The pacing for a strategy at `now`, or None when it has no target."""
    from app.workers import lead_tasks  # noqa: PLC0415

    target = strategy.monthly_lead_target
    if target is None:
        return None
    now = _utc(now)
    month = sourced_this_month(db, strategy.id, now)
    today = sourced_today(db, strategy.id, now)
    remaining = max(target - month, 0)
    days_left = calendar.monthrange(now.year, now.month)[1] - now.day + 1
    # The quota is fixed at the start of the day: what was still owed then,
    # over the days then left. Leads that arrive today count against it and
    # do not shrink it, or each batch would lower the bar for the next.
    daily_quota = math.ceil(max(target - (month - today), 0) / days_left)
    run_size = per_run(db)
    room = lead_tasks.strategy_lead_room(db, strategy.id)

    size = min(max(daily_quota - today, 0), remaining, run_size)
    if room is not None:
        size = min(size, room)
    size = max(size, 0)

    reason = None
    batches_allowed = (math.ceil(daily_quota / run_size) + EXTRA_BATCHES_PER_DAY
                       if run_size else 0)
    if remaining == 0:
        pass                                        # met: nothing to explain
    elif _at_spend_cap(db, _owner(db, strategy), now):
        size = 0
        reason = ("The account has reached its monthly spend cap, so no leads are being "
                  "sourced. Raise the spend cap or wait for next month.")
    elif room is not None and room <= 0:
        reason = ("The plan's lead limit for one strategy is reached, so no more leads "
                  "can be sourced for it on this plan.")
    elif run_size == 0:
        reason = "The per-run size is set to 0 on this deployment, so nothing is sourced."
    elif room is not None and room < remaining:
        reason = (f"The plan allows only {room:,} more leads on this strategy, fewer than "
                  f"the {remaining:,} still needed, so this month's target cannot be met "
                  f"on this plan.")
    elif daily_quota > run_size * SWEEPS_PER_DAY:
        reason = (f"The target cannot be reached this month: it needs {daily_quota:,} leads "
                  f"a day and at most {run_size * SWEEPS_PER_DAY:,} can be sourced in a day "
                  f"({run_size} per search, one search an hour).")
    # The searches-per-day ceiling is its OWN check, not the last branch of the
    # chain above: a strategy that also has a short plan room, or a target out
    # of reach, would otherwise pay for the same fruitless search every hour.
    if size > 0 and _batches_today(db, strategy.id, now) >= batches_allowed:
        size = 0
        capped = (f"Today's {batches_allowed} lead searches have run and found fewer new "
                  f"leads than asked for. No more searches run today; the shortfall is "
                  f"spread over the days left.")
        reason = f"{reason} {capped}" if reason else capped
    return Pacing(target=target, month=now.strftime("%Y-%m"), sourced_month=month,
                  sourced_today=today, remaining=remaining, days_left=days_left,
                  daily_quota=daily_quota, per_run=run_size, plan_room=room,
                  size=size, reason=reason)


def next_batch_size(db: Session, strategy: Strategy, now: dt.datetime) -> int:
    """How many leads the next paced batch should ask for at `now`. 0 when the
    strategy has no target, and 0 when a ceiling leaves no room. Does not read
    the deployment switch: `paced_size` is what the job calls."""
    pacing = _pace(db, strategy, now)
    return pacing.size if pacing is not None else 0


def paced_size(db: Session, strategy: Strategy, now: dt.datetime) -> int | None:
    """What the discovery job asks. None = do not pace this strategy (no
    target, or the deployment switch is off): use the fixed size, as before.
    A number, 0 included, is the size to ask for; 0 means start nothing."""
    if strategy is None or strategy.monthly_lead_target is None or not enabled(db):
        return None
    pacing = _pace(db, strategy, now)
    if pacing.size == 0:
        logger.info("lead_target_nothing_to_source", strategy_id=str(strategy.id),
                    remaining=pacing.remaining, sourced_today=pacing.sourced_today,
                    daily_quota=pacing.daily_quota, plan_room=pacing.plan_room)
    return pacing.size


def describe(db: Session, strategy: Strategy, now: dt.datetime | None = None) -> dict:
    """The target and its pacing as the owner's screen reports them.

    `reason` is a plain sentence when pacing is not sourcing, or cannot reach
    the target; None otherwise. `next_batch_size` is 0 while the deployment
    switch is off, because nothing paces then."""
    now = _utc(now or dt.datetime.now(dt.timezone.utc))
    on = enabled(db)
    owner = _owner(db, strategy)
    ceiling = target_ceiling(owner)[0] if owner is not None else None
    pacing = _pace(db, strategy, now)
    if pacing is None:
        from app.workers import lead_tasks  # noqa: PLC0415

        return {"monthly_lead_target": None, "enabled": on, "month": now.strftime("%Y-%m"),
                "sourced_this_month": sourced_this_month(db, strategy.id, now),
                "sourced_today": sourced_today(db, strategy.id, now),
                "remaining": None, "days_left": None, "daily_quota": None,
                "per_run": per_run(db), "plan_limit": ceiling,
                "plan_room": lead_tasks.strategy_lead_room(db, strategy.id),
                "next_batch_size": 0, "reason": None}
    reason = pacing.reason
    if not on:
        reason = ("Monthly lead targets are switched off on this deployment. The target is "
                  "stored, and lead sourcing runs at its usual fixed size until an "
                  "administrator switches them on.")
    return {"monthly_lead_target": pacing.target, "enabled": on, "month": pacing.month,
            "sourced_this_month": pacing.sourced_month, "sourced_today": pacing.sourced_today,
            "remaining": pacing.remaining, "days_left": pacing.days_left,
            "daily_quota": pacing.daily_quota, "per_run": pacing.per_run,
            "plan_limit": ceiling, "plan_room": pacing.plan_room,
            "next_batch_size": pacing.size if on else 0, "reason": reason}
