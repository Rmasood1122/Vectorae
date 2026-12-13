"""The clock behind the daily auto Run Pipeline.

`scheduled_pipeline_sweep` runs on the hourly beat burst, finds every strategy
whose own local time has come round, claims the day, and calls the SAME
service the "Run pipeline now" button calls
(`app/services/pipeline_run.py` run). See docs/features/auto-run-schedule.md.

Nothing here decides what the pipeline should do. Every such judgment -- the
verified-leads-first rule, a batch already in flight, plan lead room, the
spend guard, no ICP on record -- belongs to `pipeline_run.run` and is reported
by it. This task's whole job is WHEN.
"""

from __future__ import annotations

from app.core.logging import get_logger
from app.workers.celery_app import celery_app

logger = get_logger("workers.pipeline_schedule_tasks")

#: One strategy's failure must not cost the others their run, so each is
#: caught and counted. The sweep itself is never retried: a retry would redo
#: the whole sweep, and a strategy that already claimed its day would then be
#: skipped anyway -- the next hourly burst is the real retry.
@celery_app.task(
    name="leadpilot.pipeline.scheduled_run",
    bind=True,
    max_retries=0,
)
def scheduled_pipeline_sweep(self) -> dict:
    """Hourly: run the pipeline for every strategy whose local time has come.

    Returns a count per outcome, which is what the worker log is read for
    when someone asks why a morning run did or did not happen.
    """
    from app.db.base import SessionLocal  # noqa: PLC0415
    from app.services import pipeline_schedule  # noqa: PLC0415

    with SessionLocal() as db:
        result = pipeline_schedule_run_due(db, pipeline_schedule)
    logger.info("scheduled_pipeline_sweep_complete", **{
        k: v for k, v in result.items() if isinstance(v, int)
    })
    return result


def pipeline_schedule_run_due(db, pipeline_schedule, now=None) -> dict:
    """Consider every scheduled strategy once.

    `now` is THE instant the whole sweep is judged at and is handed on to
    `pipeline_run.run`, so one tick cannot straddle two local dates. It is an
    argument rather than a read of the clock inside the loop so tests pin it
    outright instead of monkeypatching `datetime` (M-69)."""
    import datetime as dt  # noqa: PLC0415

    from app.db.models import User  # noqa: PLC0415
    from app.services import notifications, pipeline_run  # noqa: PLC0415

    now = now or dt.datetime.now(dt.timezone.utc)
    counts = {pipeline_schedule.FIRED: 0, pipeline_schedule.NOT_DUE: 0,
              pipeline_schedule.MISSED: 0, pipeline_schedule.LOST_CLAIM: 0,
              pipeline_schedule.REFUSED: 0, pipeline_schedule.BAD_TIMEZONE: 0,
              "errors": 0}

    for strategy in pipeline_schedule.scheduled_strategies(db):
        strategy_id = strategy.id
        try:
            local = pipeline_schedule.local_now(strategy.auto_run_timezone, now)
        except Exception:  # noqa: BLE001
            # A zone that validated when it was stored but is unknown to this
            # container's tzdata. Counted and skipped, never guessed at: a
            # wrong zone sends at the wrong hour, which is worse than not
            # sending.
            counts[pipeline_schedule.BAD_TIMEZONE] += 1
            logger.error("scheduled_pipeline_bad_timezone", strategy_id=str(strategy_id),
                         timezone=strategy.auto_run_timezone)
            continue

        state = pipeline_schedule.due_state(
            local, strategy.auto_run_local_time, strategy.auto_run_last_fired_on)
        if state != pipeline_schedule.FIRED:
            counts[state] += 1
            if state == pipeline_schedule.MISSED:
                logger.warning("scheduled_pipeline_missed_window",
                               strategy_id=str(strategy_id),
                               local_date=local.date().isoformat())
            continue

        # The refusal is read BEFORE the claim, so a paused campaign does not
        # burn the day's claim and is simply reported every hour until it is
        # resumed or the window closes.
        refused = pipeline_run.refusal(strategy, "the daily run")
        if refused:
            counts[pipeline_schedule.REFUSED] += 1
            logger.info("scheduled_pipeline_refused", strategy_id=str(strategy_id),
                        reason=refused)
            continue

        previous = strategy.auto_run_last_fired_on
        if not pipeline_schedule.claim(db, strategy_id, local_date=local.date(),
                                       previous=previous):
            # Another beat got there first (M-37's deploy overlap).
            counts[pipeline_schedule.LOST_CLAIM] += 1
            continue

        # `Strategy` carries no user_id -- the owner is reached through its
        # product. `owner_of_strategy` is the one audited lookup for this
        # (CLAUDE.md names it as where two cross-tenant bugs came from), so it
        # is used rather than a second join written here.
        owner_id = notifications.owner_of_strategy(db, strategy)
        owner = db.get(User, owner_id) if owner_id else None
        if owner is None:
            counts["errors"] += 1
            logger.error("scheduled_pipeline_no_owner", strategy_id=str(strategy_id))
            continue

        try:
            # verified_leads_first=True is the point of an UNATTENDED run: it
            # must never pay a provider for new leads while leads it already
            # has sit uncontacted. A person pressing the button can see the
            # banner and decide; nobody is watching this one.
            # "schedule" names this run on its record (Run Pipeline v2); it is
            # read only when a record is written.
            with pipeline_run.triggered_by("schedule"):
                pipeline_run.run(db, strategy, owner, now=now, verified_leads_first=True)
            counts[pipeline_schedule.FIRED] += 1
            logger.info("scheduled_pipeline_ran", strategy_id=str(strategy_id),
                        local_date=local.date().isoformat())
        except Exception as exc:  # noqa: BLE001
            # The day stays claimed on purpose. Re-running a pipeline that
            # failed part-way is how a provider gets paid twice for one day.
            counts["errors"] += 1
            logger.error("scheduled_pipeline_error", strategy_id=str(strategy_id),
                         error=str(exc), error_type=type(exc).__name__)

    return counts
