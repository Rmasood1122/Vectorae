"""A daily Run Pipeline at a local time the strategy's owner chooses.

WHAT THIS MODULE IS, AND WHAT IT IS NOT
It is a CLOCK. Every judgment about whether the pipeline should do anything --
whether to source, whether verified leads are already waiting uncontacted,
whether a batch is in flight, whether the plan has lead room, whether the
spend guard refuses -- already lives in `app/services/pipeline_run.py` (run),
which is what the "Run pipeline now" button calls. This module decides only
WHEN to call it, and never what it should then do. Reimplementing any of that
here would be a second opinion that drifts from the first.

So "intelligence" here means the run is `pipeline_run.run(...,
verified_leads_first=True)`: the same decision tree a person gets, with the
"verified leads first" rule on, so an unattended run never pays a provider
for new leads while leads it already has sit uncontacted.

WHY A STORED IANA ZONE, NOT A UTC HOUR
"9:00 AM EST" is not a fixed instant. America/New_York is UTC-5 in winter and
UTC-4 (EDT) in summer, so a beat entry pinned to 14:00 UTC fires at 9am for
half the year and 10am for the other half. The schedule therefore stores an
IANA zone NAME and resolves it on every tick. An abbreviation ("EST") is
refused for the same reason: it cannot express the summer half of the year.

WHY THE CLAIM IS A CONDITIONAL UPDATE
Beat runs in the API container (M-37), and Render's zero-downtime deploy runs
the old and new API containers side by side, so for the length of a deploy
TWO beats fire every entry. An hourly idempotent sweep survives that; a
once-a-day run that pays a lead provider does not. `claim` therefore writes
`auto_run_last_fired_on` with one UPDATE whose WHERE still names the OLD
value, and reports whether it changed a row. The loser of that race does
nothing at all. A session-level advisory lock would not work here: the span
it would have to cover contains `pipeline_run.run`, which commits part-way
through, and production's DATABASE_URL is Neon's pooled endpoint, so the lock
could be taken on one backend and released on another (M-99).

WHY THERE IS A CATCH-UP WINDOW
If the worker is down all morning, a run that was meant for 09:00 should not
go out at 23:00 -- the time was chosen because it is when the recipients are
at work. `CATCH_UP_WINDOW` bounds how late a missed run may still fire; past
it the day is skipped and the next day fires normally. Nothing is marked as
fired for a day that was skipped, so the skip stays visible rather than
looking like a successful run.

This module decides and claims. The task in
`app/workers/pipeline_schedule_tasks.py` is what actually calls the pipeline.
"""
from __future__ import annotations

import datetime as dt
import uuid
import zoneinfo

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import Strategy

logger = get_logger("services.pipeline_schedule")

#: How late a missed run may still fire. Past it the day is skipped.
#: Six hours: a 09:00 run may still go out by 15:00 local, which is inside
#: the recipient's working day; 23:00 is not.
CATCH_UP_WINDOW = dt.timedelta(hours=6)

#: The column is String(64); an IANA name is far shorter, and refusing a long
#: one here gives a clear error instead of a database truncation (M-100).
MAX_TIMEZONE_CHARS = 64

#: Reported by `run_due`, one per strategy it considered.
FIRED = "fired"
NOT_DUE = "not_due"
MISSED = "missed_window"
LOST_CLAIM = "lost_claim"
REFUSED = "refused"
BAD_TIMEZONE = "bad_timezone"


class InvalidSchedule(ValueError):
    """The requested schedule cannot be stored. Carries a sentence for the user."""


def validate_timezone(name: str) -> str:
    """The IANA zone name, or raise `InvalidSchedule`.

    An abbreviation such as "EST" or a bare offset such as "UTC-5" is refused
    on purpose, not as pedantry: neither can express a zone that observes
    daylight saving, which is the whole reason this is stored as a name.
    """
    if not isinstance(name, str) or not name.strip():
        raise InvalidSchedule("a time zone is required, for example America/New_York")
    name = name.strip()
    if len(name) > MAX_TIMEZONE_CHARS:
        raise InvalidSchedule(f"time zone name is longer than {MAX_TIMEZONE_CHARS} characters")
    # `zoneinfo.ZoneInfo("EST")` SUCCEEDS -- tzdata carries EST, MST, HST and
    # friends as legacy fixed-offset zones -- so loading the name is not on
    # its own a check that the zone observes daylight saving. Accepting "EST"
    # would store a zone permanently at UTC-5 and send an hour late every
    # summer, which is the exact failure this validation exists to prevent,
    # and it would look correct in every winter test. A real region name is
    # Area/Location, so the separator is what tells them apart; UTC is
    # allowed as the one meaningful name without one.
    if name != "UTC" and "/" not in name:
        raise InvalidSchedule(
            f"'{name}' is a fixed-offset abbreviation, not a region. Use a name "
            f"like America/New_York, which follows daylight saving; '{name}' "
            f"would stay on one offset all year."
        )
    try:
        zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidSchedule(
            f"'{name}' is not an IANA time zone name. Use a region name such as "
            f"America/New_York (an abbreviation like EST cannot express "
            f"daylight saving)."
        ) from exc
    return name


def set_schedule(db: Session, strategy: Strategy, *, local_time: dt.time,
                 timezone_name: str) -> Strategy:
    """Switch the daily run on, at `local_time` in `timezone_name`.

    Clears `auto_run_last_fired_on`, so a schedule moved EARLIER in the day
    can still fire today rather than being held by this morning's record.
    """
    if not isinstance(local_time, dt.time):
        raise InvalidSchedule("a time of day is required, for example 09:00")
    if local_time.tzinfo is not None:
        raise InvalidSchedule("give a local wall-clock time, without an offset")
    strategy.auto_run_timezone = validate_timezone(timezone_name)
    # Seconds are meaningless at an hourly tick and would only read as a
    # precision the schedule does not have.
    strategy.auto_run_local_time = local_time.replace(second=0, microsecond=0)
    strategy.auto_run_last_fired_on = None
    db.flush()
    return strategy


def clear_schedule(db: Session, strategy: Strategy) -> Strategy:
    """Switch the daily run off. All three columns return to NULL."""
    strategy.auto_run_local_time = None
    strategy.auto_run_timezone = None
    strategy.auto_run_last_fired_on = None
    db.flush()
    return strategy


def describe(strategy: Strategy) -> dict:
    """The schedule as the owner's screen and the connector report it."""
    on = strategy.auto_run_local_time is not None and strategy.auto_run_timezone is not None
    return {
        "enabled": on,
        "local_time": strategy.auto_run_local_time.strftime("%H:%M") if on else None,
        "timezone": strategy.auto_run_timezone if on else None,
        "last_fired_on": (strategy.auto_run_last_fired_on.isoformat()
                          if strategy.auto_run_last_fired_on else None),
        "catch_up_hours": int(CATCH_UP_WINDOW.total_seconds() // 3600),
    }


def local_now(timezone_name: str, now: dt.datetime | None = None) -> dt.datetime:
    """`now` (UTC-aware, or the real clock) seen in `timezone_name`."""
    moment = now if now is not None else dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(zoneinfo.ZoneInfo(timezone_name))


def due_state(local: dt.datetime, scheduled: dt.time,
              last_fired_on: dt.date | None) -> str:
    """FIRED, NOT_DUE or MISSED for one strategy at this local moment.

    FIRED here means "should fire" -- the caller still has to win `claim`.

    On the spring-forward day a local time inside the skipped hour never
    occurs; no special case is needed, because the comparison is against the
    first local moment that DOES occur after it, so the run simply fires then.
    On the fall-back day the local time occurs twice, and the date claim is
    what makes the second occurrence a no-op.
    """
    if last_fired_on is not None and last_fired_on >= local.date():
        return NOT_DUE
    target = dt.datetime.combine(local.date(), scheduled, tzinfo=local.tzinfo)
    if local < target:
        return NOT_DUE
    if local - target > CATCH_UP_WINDOW:
        return MISSED
    return FIRED


def scheduled_strategies(db: Session) -> list[Strategy]:
    """Every strategy with a schedule switched on.

    Deliberately not filtered by status or campaign state: `pipeline_run.
    refusal` owns that rule and reporting it per strategy is more useful than
    a strategy silently vanishing from the sweep.
    """
    return list(db.execute(
        select(Strategy)
        .where(Strategy.auto_run_local_time.is_not(None),
               Strategy.auto_run_timezone.is_not(None))
        .order_by(Strategy.created_at.asc())
    ).scalars().all())


def claim(db: Session, strategy_id: uuid.UUID, *, local_date: dt.date,
          previous: dt.date | None) -> bool:
    """Record today's run, and report whether THIS caller got to do it.

    One UPDATE whose WHERE still names `previous`. Two beats racing during a
    deploy (M-37) both reach here; exactly one changes a row, and the other
    gets False and does nothing. `rowcount` is read from the UPDATE itself
    rather than re-reading the row, because a re-read would be a second
    statement and the race would live in the gap between them.
    """
    where_previous = (Strategy.auto_run_last_fired_on.is_(None) if previous is None
                      else Strategy.auto_run_last_fired_on == previous)
    result = db.execute(
        update(Strategy)
        .where(Strategy.id == strategy_id, where_previous)
        .values(auto_run_last_fired_on=local_date)
    )
    won = bool(result.rowcount)
    db.commit()
    return won
