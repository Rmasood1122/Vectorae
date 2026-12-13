"""Celery tasks.

`run_pipeline` is idempotent and resumable by design: it asks the engine
for the next missing step every iteration, so re-enqueueing it after a
crash continues exactly where the last committed step left off (the DB's
unique constraint forbids duplicates regardless). When all steps exist it
assembles the documents and hands off to `run_verification`.
"""

import logging
import uuid as _uuid

from app.config import settings
from app.db.base import SessionLocal
from app.db.models import Strategy, StrategyStatus
from app.services.anthropic_client import is_permanent_error
from app.services.usage_meter import BudgetExceededError
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _pk(strategy_id):
    """Coerce the task's string argument to the UUID the column expects.

    Tasks are enqueued as `run_pipeline.delay(str(strategy.id))` — a string —
    while Strategy.id is a SQLAlchemy `Uuid` column. PostgreSQL accepts the
    string form, so this mismatch was invisible in production and in the live
    stack; SQLite (which the root suite runs on) raises
    "'str' object has no attribute 'hex'" instead. The task bodies had no unit
    coverage at all — conftest stubs `run_pipeline.delay` — so nothing ever
    exercised the difference. Coercing here is a no-op on PostgreSQL and makes
    the tasks backend-agnostic.
    """
    if isinstance(strategy_id, _uuid.UUID):
        return strategy_id
    try:
        return _uuid.UUID(str(strategy_id))
    except (ValueError, AttributeError, TypeError):
        return strategy_id


def _fail_strategy(session, strategy_id, exc: BaseException, *, why: str) -> None:
    """Move a strategy to the terminal FAILED state, recording the reason.

    StrategyStatus.FAILED existed in the enum, in the API's StrategyOut schema
    and in the frontend (types.ts declares it, badge.tsx renders a red badge
    for it) -- but NOTHING in app/ ever assigned it. Only RESEARCHING,
    VERIFYING and NEEDS_HUMAN_REVIEW were ever written, so a pipeline that gave
    up permanently left its strategy sitting in `researching` forever, showing
    the user an in-progress spinner for work that had stopped. Verified live on
    2026-08-20: three strategies were stuck that way, one of them for days
    carrying a 401 from a key that had since been revoked.

    `error` is the existing column for this -- no new field. It is the same one
    the retry path already wrote to, and GET /strategies/{id} already returns
    it, so the reason reaches the UI the moment the status does.
    """
    session.rollback()          # the caller's transaction is already poisoned
    strategy = session.get(Strategy, _pk(strategy_id))
    if strategy is None:
        return
    strategy.status = StrategyStatus.FAILED
    strategy.error = f"{type(exc).__name__}: {exc}"
    session.commit()
    logger.error(
        "strategy %s -> FAILED (%s): %s: %s",
        strategy_id, why, type(exc).__name__, exc,
    )


def _stop_for_budget(session, strategy_id: str, exc: BudgetExceededError) -> str:
    """F-AI-01: a clean, resumable stop -- not a failure.

    Completed steps are already committed (the engine flushes spend and commits
    per step), so POST /strategies/{id}/resume with a larger budget continues.
    Returns normally on purpose: no retry, no task_failure alert.
    """
    session.rollback()
    strategy = session.get(Strategy, _pk(strategy_id))
    if strategy is not None:
        strategy.status = StrategyStatus.BUDGET_EXHAUSTED
        strategy.error = str(exc)
        session.commit()
    logger.warning("strategy %s -> BUDGET_EXHAUSTED: %s", strategy_id, exc)
    return f"stopped: budget exhausted ({exc})"


@celery_app.task(name="leadpilot.ping")
def ping() -> str:
    """Round-trip smoke test: verifies broker, worker and result backend."""
    return "pong"


@celery_app.task(name="leadpilot.run_pipeline", bind=True, max_retries=3,
                 soft_time_limit=settings.pipeline_task_timeout_seconds,
                 time_limit=settings.pipeline_task_timeout_seconds + 60)
def run_pipeline(self, strategy_id: str) -> str:
    from app.pipeline import engine  # local import keeps worker boot cheap

    session = SessionLocal()
    try:
        strategy = session.get(Strategy, _pk(strategy_id))
        if strategy is None:
            return f"strategy {strategy_id} not found"
        if strategy.status in (StrategyStatus.VERIFIED, StrategyStatus.NEEDS_HUMAN_REVIEW):
            return f"strategy {strategy_id} already finished ({strategy.status.value})"
        if strategy.status is StrategyStatus.VERIFYING:
            # Research is done and verification owns the documents now. A
            # redelivered pipeline task must not re-assemble them (that would
            # discard verification fixes) -- hand on to verification instead.
            run_verification.delay(strategy_id)
            return f"strategy {strategy_id} already researched; verification re-queued"

        strategy.status = StrategyStatus.RESEARCHING
        strategy.error = None
        session.commit()

        # Feature Group 1: live competitor / market signals, fetched ONCE
        # before Phase 1 (a resumed run reuses the stored snapshot so every
        # step of one strategy reasons from the same data). Never raises.
        from app.services import market_intel, usage_meter  # noqa: PLC0415

        # Feature Group 3: the pipeline is most of a campaign's model spend.
        with usage_meter.owner_scope(session, strategy, "pipeline"):
            market_intel.ensure_signals(session, strategy)

            executed = engine.run_all_steps(session, strategy)
            engine.assemble_documents(session, strategy)
        logger.info("strategy %s: pipeline complete (%s steps this run)", strategy_id, executed)

        # The ICP extraction and the send-time plan used to run HERE, before
        # `run_verification` was even enqueued, so the criteria deciding who
        # gets emailed were derived from research no fact-check had touched.
        # They now run in `run_verification`, after the loop and before
        # Autopilot is advanced (_bind_icp_and_send_time).

        strategy.status = StrategyStatus.VERIFYING
        session.commit()
        run_verification.delay(strategy_id)
        return f"pipeline complete ({executed} steps executed this run)"
    except BudgetExceededError as exc:
        return _stop_for_budget(session, strategy_id, exc)
    except Exception as exc:
        session.rollback()

        # Two ways to give up permanently, and both used to end in the same
        # silent limbo: status left at `researching` with nobody coming back.
        #
        #  1. The error can never succeed on retry (revoked key, exhausted
        #     credit balance, unknown model). Retrying it three times at 30s
        #     intervals just delays the inevitable by 90 seconds.
        #  2. Retries are exhausted. self.retry() would raise
        #     MaxRetriesExceededError, which nothing caught.
        permanent = is_permanent_error(exc)
        attempts_used = (self.request.retries or 0)
        exhausted = attempts_used >= (self.max_retries or 0)

        if permanent or exhausted:
            why = "non-retryable error" if permanent else                   f"retries exhausted after {attempts_used + 1} attempts"
            _fail_strategy(session, strategy_id, exc, why=why)
            # Re-raise rather than return: the task_failure signal in
            # app/workers/monitoring.py writes the task_errors row and alerts
            # admins, and it only fires on an actual failure. Raising plainly
            # (not self.retry) means Celery records FAILURE without another
            # attempt.
            raise

        strategy = session.get(Strategy, _pk(strategy_id))
        if strategy is not None:
            strategy.error = f"{type(exc).__name__}: {exc}"
            # Completed steps are already committed — a retry resumes.
            strategy.status = StrategyStatus.RESEARCHING
            session.commit()
        logger.exception("pipeline error on strategy %s — will retry/resume", strategy_id)
        raise self.retry(exc=exc, countdown=30)
    finally:
        session.close()


def _bind_icp_and_send_time(session, strategy: Strategy, strategy_id: str) -> None:
    """Derive the ICP, bind the playbook bucket and build the send-time plan.

    Runs AFTER the verification loop, not before it. It used to be the tail of
    `run_pipeline`, which enqueued `run_verification` only afterwards, so:

    * `extract_icp_criteria` read research the factual pass had not seen (and
      still reads the raw rows for anything unverified -- verification rewrites
      only `strategy.strategy_document`), and
    * a strategy that then FAILED verification had already paid for two model
      calls and had a pattern key bound from text about to be rejected.

    Moving it here fixes both: a strategy at NEEDS_HUMAN_REVIEW gets neither,
    which is right, because `ENROLLABLE_STATUSES` and lead sourcing both
    require VERIFIED, so nothing downstream can use what it would have bound.

    Best effort, as before: a failure here must never fail an otherwise-good
    verification. A refusal (the owner's daily AI limit) only defers the
    bucket binding to lead sourcing, which retries it.
    """
    try:
        from app.services import usage_meter  # noqa: PLC0415
        from app.services.icp_extraction import (  # noqa: PLC0415
            ensure_pattern_key,
            extract_icp_criteria,
        )

        with usage_meter.owner_scope(session, strategy, "icp"):
            ensure_pattern_key(session, strategy,
                               extract_icp_criteria(session, strategy))
    except Exception:
        logger.exception("strategy %s: pattern_key assignment failed", strategy_id)
        session.rollback()

    # Best time to send: per-channel windows in the prospect's local time,
    # from the ICP the step above just bound -- so it has to stay AFTER it.
    # Only when it will be used (send_time.plan_wanted); no model call
    # otherwise. Never raises (priors on any failure), never re-bought.
    try:
        from app.services import send_time  # noqa: PLC0415

        if send_time.plan_wanted(session, strategy):
            send_time.ensure_plan(session, strategy)
    except Exception:
        logger.exception("strategy %s: send-time plan failed", strategy_id)
        session.rollback()


@celery_app.task(name="leadpilot.run_verification", bind=True, max_retries=3,
                 soft_time_limit=settings.pipeline_task_timeout_seconds,
                 time_limit=settings.pipeline_task_timeout_seconds + 60)
def run_verification(self, strategy_id: str, max_attempts: int | None = None) -> str:
    from app.verification.loop import run_verification_loop

    session = SessionLocal()
    try:
        strategy = session.get(Strategy, _pk(strategy_id))
        if strategy is None:
            return f"strategy {strategy_id} not found"
        if getattr(strategy, "status", None) is StrategyStatus.VERIFIED:
            # A human signed this off (or it already passed). A stale redelivery
            # of an old task must not re-run the loop, spend money, and flip the
            # status back.
            return f"strategy {strategy_id} already verified; skipped"
        from app.services import usage_meter  # noqa: PLC0415

        with usage_meter.owner_scope(session, strategy, "verification"):
            final = run_verification_loop(session, strategy, max_attempts=max_attempts)
        # Autopilot launch: a strategy that opted in moves on now (verified:
        # find leads; needs review: wait and tell the owner). A no-op without
        # an enabled Autopilot row; never raises (the 15-minute sweep backs it).
        # Before Autopilot is advanced: `advance` sources leads, and sourcing
        # needs the ICP this binds.
        _bind_icp_and_send_time(session, strategy, strategy_id)

        from app.workers import autopilot_tasks  # noqa: PLC0415

        autopilot_tasks.enqueue_advance(session, _pk(strategy_id))
        return f"verification finished: {final.value}"
    except BudgetExceededError as exc:
        return _stop_for_budget(session, strategy_id, exc)
    except Exception as exc:
        session.rollback()

        # Same terminal-state fix as run_pipeline. A strategy that reaches
        # verification and then dies permanently used to sit at `verifying`
        # forever for exactly the same reason.
        permanent = is_permanent_error(exc)
        attempts_used = (self.request.retries or 0)
        exhausted = attempts_used >= (self.max_retries or 0)

        if permanent or exhausted:
            why = "non-retryable error" if permanent else                   f"retries exhausted after {attempts_used + 1} attempts"
            _fail_strategy(session, strategy_id, exc, why=why)
            raise

        logger.exception("verification error on strategy %s", strategy_id)
        raise self.retry(exc=exc, countdown=30)
    finally:
        session.close()


# --------------------------------------------------------------------------
# Resume interrupted runs after a deploy / worker restart
# --------------------------------------------------------------------------


def resume_interrupted_runs() -> dict[str, int]:
    """Re-enqueue every strategy a restart left mid-run.

    A deploy kills the worker mid-pipeline. With acks_late the broker only
    redelivers the task after visibility_timeout (pipeline timeout + 10 min,
    i.e. hours), so the run looked dead and was started over from step 1.
    The engine already resumes from the first missing step, so re-enqueueing
    is all that is needed: researching -> run_pipeline (continues at the next
    unsaved step), verifying -> run_verification. Duplicate deliveries are
    harmless: the UNIQUE (strategy_id, pipeline, step_no) row makes a step
    persist once, and finished strategies return early.
    """
    from sqlalchemy import select  # noqa: PLC0415

    counts = {"pipeline": 0, "verification": 0}
    session = SessionLocal()
    try:
        rows = session.execute(
            select(Strategy.id, Strategy.status).where(Strategy.status.in_(
                [StrategyStatus.RESEARCHING, StrategyStatus.VERIFYING]))
        ).all()
    finally:
        session.close()
    for sid, status in rows:
        if status is StrategyStatus.VERIFYING:
            run_verification.delay(str(sid))
            counts["verification"] += 1
        else:
            run_pipeline.delay(str(sid))
            counts["pipeline"] += 1
    if rows:
        logger.warning("resumed interrupted runs after worker boot: %s", counts)
    return counts


try:  # registered at import, i.e. in every worker process
    from celery.signals import worker_ready

    @worker_ready.connect
    def _resume_on_worker_ready(**_kwargs):
        if not settings.resume_interrupted_on_boot:
            return
        try:
            resume_interrupted_runs()
        except Exception:  # never block worker boot
            logger.exception("resume_interrupted_runs failed")
except ImportError:  # pragma: no cover
    pass
