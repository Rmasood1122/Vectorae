"""Find three times the lead target: the arithmetic for one run.

WHAT THIS MODULE IS
`strategies.monthly_lead_target` is how many leads the owner wants for a
strategy in a month. The owner also wants sourcing to over-reach it, so that
what survives the later stages still meets the target. This module turns the
target into a monthly SOURCING goal (target x 3) and into `this_run`: how many
leads one run may ask for now. It only reads and does arithmetic. It starts no
batch, calls no provider, calls no model and writes nothing.

IT IS OFF. `ENABLED` is False and the setting `lead_target_multiplier_enabled`
defaults to False; while both are, `this_run` is 0 with reason FLAG_OFF and a
caller keeps the number it uses today. The spec
(docs/features/run-pipeline-v2-lead-target.md, "Wiring") names the two callers
and what stands in the way of 270,000 a month.

IT SITS BESIDE `app/services/lead_target.py`, NOT IN IT. That module already
paces the discovery job toward the target itself (1x) and is live code with
its own tests; this one is the 3x layer and shares its rules on purpose: the
UTC calendar month, counts taken from `leads` rows of every status, and a
daily share fixed at the start of the day.

THE RULE
    monthly goal = target x 3 for the free dataset source, target x 1 for
                   any other source
    daily share  = ceil((goal - leads sourced before today) / days left,
                        today included)
    this_run     = min(goal - sourced this month,
                       daily share - sourced today,
                       PER_RUN_CEILING,
                       the plan's lead room,
                       what the dataset holds for the criteria, when known)
never below zero. The smallest wins and is NAMED in `limited_by`; a ceiling
that makes the month's goal unreachable is named in `shortfalls`. Nothing is
clamped in silence (M-73).

THE MONTH IS THE UTC CALENDAR MONTH and "today" is the UTC day: there is no
trustworthy account time zone (GAP-OUT-12). `now` is always an argument.

SURPLUS LEADS. Sourcing three times the target means up to two thirds of the
rows will not be needed. This module neither keeps them for a later month nor
removes them: it has no opinion and no code about retention. See the spec.
"""
from __future__ import annotations

import calendar
import datetime as dt
import math
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.plans import plan_limit_remaining
from app.db.models import Lead, LeadStatus, Product, Strategy, User
from app.services import business_dataset

#: The owner: "then Vectorae Start Finding Leads it find 3x leads of leads
#: target" -- "3x OF TARGETED leads for example user ask for 90,000 leads per
#: month so Vectorae find 270,000". Three times the number SOURCED, not
#: delivered (docs/program/run-pipeline-v2/OWNER-ANSWERS.md, answer 1).
SOURCING_MULTIPLIER = 3

#: The operator's switch, registered in `system_settings.DEFAULTS` with a
#: default of False by the wiring change (tests/test_run_pipeline_v2_flags.py
#: pins that default). Read by `enabled(db)`, defensively (M-82).
FLAG = "lead_target_multiplier_enabled"

#: Off. The code-side switch, kept beside the setting: the literal True here
#: turns the layer on for every caller, with or without a session (tests use
#: it). Read by `enabled()`, which accepts the literal True and nothing else.
ENABLED = False

#: Most leads one run asks for. Equal to lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN,
#: the batch size the 512 MiB worker is known to carry (GAP-LV-07); a test
#: holds the two together. NOT a limit on what a plan sells: at RUNS_PER_DAY
#: it carries three times the largest target any plan may store, in the
#: shortest month (tests/test_lead_target_multiplier.py, TestCeilingsVersusPlans).
PER_RUN_CEILING = 500

#: Runs a day used ONLY to say whether a goal is still reachable this month.
#: The hourly top-up (`lead-target-top-up` in app/workers/celery_app.py) is the
#: most often anything starts a batch. It is an upper bound that assumes every
#: batch finishes inside its hour; it bounds no run.
RUNS_PER_DAY = 24

#: Sources whose leads cost nothing per row. The multiplier is for these only.
FREE_SOURCES = frozenset({business_dataset.SOURCE})

# Why `this_run` is 0.
NO_TARGET = "no_target"                  # no monthly target stored; there is no default
NOT_OWNER = "not_owner"                  # the strategy is not this account's (R-C4)
FLAG_OFF = "flag_off"                    # neither ENABLED nor the setting is True
GOAL_MET = "goal_met"                    # the month's sourcing goal is reached
PLAN_ROOM_FULL = "plan_lead_room_full"   # the plan allows this strategy no more leads
DATASET_EMPTY = "dataset_has_no_match"   # the dataset holds nothing for the criteria
DAILY_SHARE_MET = "daily_share_met"      # today's share of the goal is sourced

# Which ceiling set `this_run` (`limited_by`), smallest wins, ties in this order.
BY_GOAL = "monthly_goal"
BY_DAILY_SHARE = "daily_share"
BY_PER_RUN = "per_run_ceiling"
BY_PLAN_ROOM = "plan_lead_room"
BY_DATASET = "dataset_supply"

# Why the month's goal cannot be reached (`shortfalls`). Information, not a refusal.
SHORT_PLAN_ROOM = "plan_lead_room_below_goal"
SHORT_DATASET = "dataset_supply_below_goal"
SHORT_THROUGHPUT = "runs_left_below_goal"

#: Why a source was not multiplied.
PAID_SOURCE_NOT_MULTIPLIED = "paid_source_not_multiplied"


def enabled(db: Session | None = None) -> bool:
    """True when the module constant is the literal True, or -- given a
    session -- when the stored setting is the bool True. An unregistered key,
    an unreadable table and a junk value of either all answer False."""
    if ENABLED is True:
        return True
    if db is None:
        return False
    from app.services import system_settings  # noqa: PLC0415

    try:
        return system_settings.get(db, FLAG) is True
    except Exception:  # noqa: BLE001 -- a switch that cannot be read is off
        return False


@dataclass(frozen=True)
class SourceAllowance:
    source: str | None
    leads: int
    multiplier: int
    reason: str | None


def _multiplier(source) -> int:
    return SOURCING_MULTIPLIER if source in FREE_SOURCES else 1


def allowance_for_source(leads: int, source: str | None) -> SourceAllowance:
    """How many leads `source` may be asked for when the un-multiplied number
    is `leads`. Pure.

    The free dataset source (`business_dataset.SOURCE`) gets three times.
    Every other value -- a paid provider, an unknown name, nothing -- gets
    `leads` back unchanged with PAID_SOURCE_NOT_MULTIPLIED: only a source
    known to be free earns the multiplier, so a new provider is never
    tripled by omission."""
    leads = max(int(leads), 0)
    multiplier = _multiplier(source)
    return SourceAllowance(source=source, leads=leads * multiplier, multiplier=multiplier,
                           reason=None if multiplier > 1 else PAID_SOURCE_NOT_MULTIPLIED)


def _target(strategy) -> int | None:
    target = getattr(strategy, "monthly_lead_target", None)
    return target if type(target) is int and target >= 1 else None


def monthly_sourcing_goal(strategy, source: str | None = business_dataset.SOURCE) -> int | None:
    """Leads to source for the strategy in a month: its target x 3 (x 1 for a
    source that is not free). None when no target is stored. There is NO
    default target: a strategy nobody set a number on has no goal, and a
    stored value that is not a whole number of at least 1 is read as none."""
    target = _target(strategy)
    return None if target is None else allowance_for_source(target, source).leads


@dataclass(frozen=True)
class RunPlan:
    """Every number behind one answer."""
    enabled: bool
    source: str | None
    multiplier: int
    source_reason: str | None
    target: int | None
    monthly_goal: int | None
    month: str
    sourced_this_month: int
    sourced_today: int
    remaining: int | None
    days_left: int
    daily_share: int | None
    plan_room: int | None            # None = the plan sets no limit
    dataset_matches: int | None      # None = not known (no criteria, or a paid source)
    capacity_left: int               # days_left x RUNS_PER_DAY x PER_RUN_CEILING
    this_run: int
    limited_by: str | None
    reason: str | None               # set exactly when this_run is 0
    shortfalls: tuple[str, ...]


def _utc(now: dt.datetime) -> dt.datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=dt.timezone.utc)
    return now.astimezone(dt.timezone.utc)


def _owned(strategy_id: uuid.UUID, owner_user_id: uuid.UUID):
    """A count of `leads` rows for one strategy of one owner (R-C4)."""
    return (select(func.count(Lead.id))
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Lead.strategy_id == strategy_id, Product.user_id == owner_user_id))


def _count(db: Session, query) -> int:
    return int(db.execute(query).scalar_one() or 0)


def plan_for_run(db: Session, strategy: Strategy, *, now: dt.datetime,
                 owner_user_id: uuid.UUID, source: str | None = business_dataset.SOURCE,
                 criteria: dict | None = None) -> RunPlan:
    """What one run for `strategy` should ask `source` for at `now`.

    Reads only. `owner_user_id` is the account asking: a strategy whose
    product is not that account's answers NOT_OWNER and counts nothing.
    `criteria` are the run's search criteria (pipeline_run.known_icp); when
    they can filter the dataset, the number of matching records bounds the
    run. That number is every match, including records the strategy already
    has, so it is an upper bound on what is left, not the amount left."""
    now = _utc(now)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    days_in_month = calendar.monthrange(now.year, now.month)[1]
    month_end = month_start + dt.timedelta(days=days_in_month)
    days_left = days_in_month - now.day + 1
    allowance = allowance_for_source(0, source)
    on = enabled(db)

    def answer(**fields) -> RunPlan:
        base = dict(enabled=on, source=source, multiplier=allowance.multiplier,
                    source_reason=allowance.reason, target=None, monthly_goal=None,
                    month=now.strftime("%Y-%m"), sourced_this_month=0, sourced_today=0,
                    remaining=None, days_left=days_left, daily_share=None, plan_room=None,
                    dataset_matches=None,
                    capacity_left=days_left * RUNS_PER_DAY * PER_RUN_CEILING,
                    this_run=0, limited_by=None, reason=None, shortfalls=())
        base.update(fields)
        return RunPlan(**base)

    owner = db.get(User, owner_user_id) if owner_user_id is not None else None
    owns = owner is not None and db.execute(
        select(Strategy.id).join(Product, Product.id == Strategy.product_id)
        .where(Strategy.id == strategy.id, Product.user_id == owner_user_id)
    ).first() is not None
    if not owns:
        return answer(reason=NOT_OWNER)

    counted = _owned(strategy.id, owner_user_id)
    month = _count(db, counted.where(Lead.created_at >= month_start,
                                     Lead.created_at < month_end))
    today = _count(db, counted.where(Lead.created_at >= day_start,
                                     Lead.created_at < day_start + dt.timedelta(days=1)))
    # The chain's own rule (lead_tasks.strategy_lead_count): every lead of the
    # strategy that is not DROPPED counts against the plan, whenever sourced.
    held = _count(db, counted.where(Lead.status != LeadStatus.DROPPED))
    room = plan_limit_remaining(owner, "max_leads_per_strategy", held)

    target = _target(strategy)
    if target is None:
        return answer(sourced_this_month=month, sourced_today=today, plan_room=room,
                      reason=NO_TARGET)
    goal = target * allowance.multiplier
    remaining = max(goal - month, 0)
    # Fixed at the start of the day, as lead_target does: leads that arrive
    # today count against the share and do not shrink it.
    daily_share = math.ceil(max(goal - (month - today), 0) / days_left)

    matches = None
    if source in FREE_SOURCES and business_dataset.can_filter(criteria):
        matches = business_dataset.count(db, criteria)

    ceilings = [(BY_GOAL, remaining), (BY_DAILY_SHARE, max(daily_share - today, 0)),
                (BY_PER_RUN, PER_RUN_CEILING)]
    if room is not None:
        ceilings.append((BY_PLAN_ROOM, room))
    if matches is not None:
        ceilings.append((BY_DATASET, matches))
    limited_by, this_run = min(ceilings, key=lambda pair: pair[1])
    this_run = max(int(this_run), 0)

    capacity = days_left * RUNS_PER_DAY * PER_RUN_CEILING
    shortfalls = tuple(name for name, short in (
        (SHORT_PLAN_ROOM, room is not None and room < remaining),
        (SHORT_DATASET, matches is not None and matches < remaining),
        (SHORT_THROUGHPUT, capacity < remaining),
    ) if short)

    reason = None
    if not on:
        this_run, reason = 0, FLAG_OFF
    elif remaining == 0:
        reason = GOAL_MET
    elif room is not None and room <= 0:
        reason = PLAN_ROOM_FULL
    elif matches is not None and matches <= 0:
        reason = DATASET_EMPTY
    elif this_run == 0:
        reason = DAILY_SHARE_MET
    return answer(target=target, monthly_goal=goal, sourced_this_month=month,
                  sourced_today=today, remaining=remaining, daily_share=daily_share,
                  plan_room=room, dataset_matches=matches, capacity_left=capacity,
                  this_run=this_run, limited_by=None if reason == FLAG_OFF else limited_by,
                  reason=reason, shortfalls=shortfalls)
