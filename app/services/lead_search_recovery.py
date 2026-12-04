"""Clear a lead search that stopped and never finished.

Spec: docs/features/stuck-lead-search.md.

WHY. A lead batch whose chain died without reaching a terminal stage -- a
worker killed mid-task (M-38), a publish that was lost -- stays at SOURCING,
ENRICHING, QUALIFYING, FINDING_EMAILS or VERIFYING for ever. The daily job and
the Run Pipeline button both ask `lead_tasks.batch_in_flight`, which counts
every batch that is not FINALIZED or FAILED, so that one row stopped the
strategy's lead sourcing for good (M-46). Run Pipeline reported it and told
the owner to "ask your administrator"; nothing in the product could clear it.
The two recoveries that exist act on LEADS (lead_batch_resume on
`email_found`, lead_recovery on `enriched` and dropped ones): a batch that
died holding neither had no way out at all.

WHAT `clear_stalled` DOES. For ONE strategy it finds the batches that are
  * in flight by the daily job's rule (a non-terminal stage), AND
  * stalled by the test Run Pipeline already reports
    (`pipeline_run.stalled_since`: no change for longer than the recovery
    services' heartbeat window) -- reused, not a fourth "is it running?" rule,
and marks each FAILED with a fixed sentence naming who cleared it and when.
FAILED is terminal, so `batch_in_flight` stops counting it and the next click
or daily run can start a new search.

WHAT IT NEVER DOES.
  * It never touches a batch that moved inside the window. That batch may be
    running, and failing it would let a second PAID search start beside it
    (M-46). Such a batch is reported under `skipped_running`.
  * It deletes no lead and changes no lead's status. What the dead batch
    holds is counted and reported with the existing action that can use it.
  * It starts nothing: no chain, no provider call, no model call. Clearing
    costs nothing; the search that the next click then starts does.

SAFETY. Applying takes the strategy row lock the sourcing path takes
(standing_enrollment.lock_strategy) BEFORE it reads the batches, so a clear
cannot interleave with a batch start. The write itself is conditional
(`... WHERE stage is still non-terminal AND updated_at is still older than
the cutoff`), so a chain that reported progress between the read and the
write is left alone, and a second clear finds nothing to do.

A LATE STAGE TASK DOES NOTHING. A stage task still waiting in the queue for a
cleared batch -- a worker that was down longer than the window -- used to run
when the worker returned and bring the batch back to life beside the new
search. `lead_tasks._stage_may_run` now refuses a batch for which
`was_cleared` is true before any provider is called. A deliberate revival
(lead_batch_resume, lead_recovery) rewrites the stage and clears the error
first, so it still runs.

KNOWN LIMIT (also in the spec). A stage that has STARTED writes a heartbeat;
a stage WAITING IN THE QUEUE writes nothing, and nothing here can see the
queue. So with the worker down or backlogged for longer than the window, a
live search reads as stalled, and clearing it ends that search: its leads
stay, the new search pays for sourcing again. Not safe to use while the
worker is down. The preview says so (`caution`) whenever the batch last
moved more recently than the broker would still redeliver its task
(`queue_window`); it is why nothing here clears on a timer.

DRY RUN (the default). Returns exactly the report applying returns -- the
same keys and values but `dry_run` -- and writes nothing.

TENANCY (R-C4). The caller passes a strategy it has ALREADY ownership-checked
(the route with `_owned_strategy`, the Doctor's fix with
`crm_service.owned_strategy`). Every read and write is scoped by
`strategy.id`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import BatchStage, Lead, LeadBatch, LeadStatus, Strategy, User

logger = get_logger(__name__)

#: The `security_audit_events.action` of an applied clear.
AUDIT_ACTION = "lead_search.stalled_cleared"

#: How `LeadBatch.error` begins on a batch a person cleared. The Doctor reads
#: it so that a clear is not then reported back as a failed search.
CLEARED_PREFIX = "stalled lead search cleared"

# ---- the rate limit of the route and of the Doctor's fix --------------------
RATE_SCOPE = "lead_search_clear"
RATE_SETTING = "RATE_LIMIT_AI_ACTION"
#: Previews have a bucket of their own, and a generous one: a preview writes
#: nothing and starts nothing, and it must never use up the slots of the
#: apply it exists to inform.
PREVIEW_RATE_SCOPE = "lead_search_clear_preview"
PREVIEW_RATE_SETTING = "RATE_LIMIT_CRM_WRITE"


def rate_bucket(dry_run: bool) -> tuple[str, str]:
    """(scope, setting name) of the rate limit for a preview or an apply."""
    if dry_run:
        return PREVIEW_RATE_SCOPE, PREVIEW_RATE_SETTING
    return RATE_SCOPE, RATE_SETTING

# ---- next-step vocabulary: stable strings, callers match on them -----------
STEP_LEAD_RECOVERY = "lead_recovery"
STEP_RESUME_VERIFICATION = "resume_verification"
STEP_NONE = "none"

NOTHING_STUCK = "No lead search of this strategy is stuck."
SEARCH_AGAIN = ("Once it is cleared, run the pipeline again to start a new lead search, or "
                "wait for the daily search. Clearing starts nothing and spends nothing; the "
                "new search is paid for like any other.")


def _now() -> datetime:
    """The service's clock (tests pin this)."""
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _stamp(value: datetime) -> str:
    return f"{value:%Y-%m-%d %H:%M} UTC"


def queue_window() -> timedelta:
    """How long a stage task can still be sitting in the queue, as far as
    anything here can know: the broker's redelivery (visibility) timeout that
    app/workers/celery_app.py configures. Not a probe of the queue -- there
    is none -- only the bound on what an unseen queue could still hold."""
    return timedelta(seconds=settings.pipeline_task_timeout_seconds + 600)


def _span(delta: timedelta) -> str:
    minutes = max(int(delta.total_seconds() // 60), 1)
    if minutes < 120:
        return f"{minutes} minute" + ("" if minutes == 1 else "s")
    return f"{minutes // 60} hours"


def queue_caution(last_moved: datetime, now: datetime) -> str | None:
    """The sentence a preview carries for a stalled batch that moved recently
    enough for its next step to be merely waiting in the queue; None for one
    silent longer than `queue_window()`."""
    silent = now - last_moved
    if silent >= queue_window():
        return None
    return (f"This search last moved {_span(silent)} ago. If the background worker is "
            "stopped or behind, its next step may only be waiting its turn, and that "
            "cannot be seen from here. Clearing ends this search for good (a step that "
            "arrives later does nothing) and the new search pays for finding leads again. "
            f"If the worker may be down, wait until the search has been silent for "
            f"{_span(queue_window())} before clearing it.")


def _plural(count: int, noun: str = "lead") -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def _terminal_stages() -> list[BatchStage]:
    """The daily job's own terminal stages (lead_tasks.batch_in_flight)."""
    from app.workers import lead_tasks  # noqa: PLC0415

    return [getattr(BatchStage, name) for name in lead_tasks._TERMINAL_STAGES]


def _in_flight_batches(db: Session, strategy_id) -> list[LeadBatch]:
    """Every batch of the strategy `lead_tasks.batch_in_flight` would count,
    oldest first. That function answers with one id; a clear needs them all."""
    return list(db.execute(
        select(LeadBatch)
        .where(LeadBatch.strategy_id == strategy_id,
               LeadBatch.stage.not_in(_terminal_stages()))
        .order_by(LeadBatch.created_at, LeadBatch.id)
    ).scalars().all())


def _next_steps(by_status: dict[str, int], stranded: int) -> list[dict]:
    """What can be done with the leads a cleared batch holds. Each entry is a
    count read from the rows, with the existing action that acts on exactly
    those rows -- or `none`, said out loud, where no action exists."""
    steps: list[dict] = []
    if stranded:
        steps.append({
            "action": STEP_LEAD_RECOVERY, "leads": stranded,
            "message": (f"{_plural(stranded)} had no email found yet. Lead recovery "
                        "(the Doctor's stranded-leads fix, or the recover_leads tool) runs "
                        "the email search for them again; that costs provider calls.")})
    waiting = by_status.get(LeadStatus.EMAIL_FOUND.value, 0)
    if waiting:
        steps.append({
            "action": STEP_RESUME_VERIFICATION, "leads": waiting,
            "message": (f"{_plural(waiting)} had an email found but not verified. Resume "
                        "verification on the strategy's Stuck leads card checks them; that "
                        "costs one verifier credit per lead.")})
    # Leads the batch had only begun: `sourced` (not enriched), or `enriched`
    # with an email already on the row. Neither recovery reads them.
    unreachable = (by_status.get(LeadStatus.SOURCED.value, 0)
                   + by_status.get(LeadStatus.ENRICHED.value, 0) - stranded)
    if unreachable > 0:
        steps.append({
            "action": STEP_NONE, "leads": unreachable,
            "message": (f"{_plural(unreachable)} had only been found, not processed. "
                        "Nothing re-runs them: they stay in the strategy as they are, and "
                        "a new search does not add them twice.")})
    return steps


def _describe(db: Session, strategy: Strategy, batch: LeadBatch,
              last_moved: datetime, now: datetime) -> dict:
    """One stalled batch, as the report carries it. Reads only."""
    rows = db.execute(
        select(Lead.status, func.count(Lead.id))
        .where(Lead.batch_id == batch.id, Lead.strategy_id == strategy.id)
        .group_by(Lead.status)
    ).all()
    by_status = {status.value: int(count) for status, count in rows}
    # lead_recovery's own definition of a stranded lead: ENRICHED, no email.
    stranded = int(db.execute(
        select(func.count(Lead.id))
        .where(Lead.batch_id == batch.id, Lead.strategy_id == strategy.id,
               Lead.status == LeadStatus.ENRICHED, Lead.email.is_(None))
    ).scalar_one() or 0)
    total = sum(by_status.values())
    started = _aware(batch.created_at)
    stage = batch.stage.value
    holds = (f"It holds {_plural(total)}; none is deleted and none changes."
             if total else "It holds no leads.")
    return {
        "batch_id": str(batch.id),
        "stage": stage,
        "started_at": started.isoformat() if started else None,
        "last_moved_at": last_moved.isoformat(),
        "leads_total": total,
        "leads_by_status": by_status,
        "next_steps": _next_steps(by_status, stranded),
        "caution": queue_caution(last_moved, now),
        "summary": (f"The lead search that started on "
                    f"{_stamp(started or last_moved)} stopped at the "
                    f"{stage.replace('_', ' ')} stage and has not moved since "
                    f"{_stamp(last_moved)}. {holds}"),
    }


def _running(batch: LeadBatch) -> dict:
    moved = _aware(batch.updated_at or batch.created_at)
    return {"batch_id": str(batch.id), "stage": batch.stage.value,
            "last_moved_at": moved.isoformat() if moved else None}


def cleared_error(actor: User | None, now: datetime, stage: str,
                  last_moved: datetime) -> str:
    """The fixed sentence stored on a cleared batch: who, when, and what state
    it was in. Ids and times only -- no name, no address."""
    who = f"user {actor.id}" if actor is not None else "the system"
    return (f"{CLEARED_PREFIX} by {who} at {_stamp(now)}: it was at the "
            f"{stage.replace('_', ' ')} stage and had not moved since {_stamp(last_moved)}. "
            "No lead was deleted or changed.")


def was_cleared(batch: LeadBatch) -> bool:
    """Is this batch FAILED because a person cleared it (not because it broke)?"""
    return (batch.stage is BatchStage.FAILED
            and (batch.error or "").startswith(CLEARED_PREFIX))


def _message(cleared: list[dict], skipped: list[dict], window_minutes: int) -> str:
    """One paragraph that is true before the clear and after it, so the dry
    run and the applied report carry the same words."""
    still = ""
    if skipped:
        still = (f" {_plural(len(skipped), 'lead search')} of this strategy made progress "
                 f"in the last {window_minutes} minutes, so it may be still running and is "
                 "left alone. No new search starts until it finishes; if it stops making "
                 "progress it can be cleared too.")
    if cleared:
        return (f"{_plural(len(cleared), 'lead search')} of this strategy stopped and "
                "never finished. Clearing marks it as failed so that a new search can "
                "start; no lead is deleted and no lead changes." + still
                + ("" if skipped else " " + SEARCH_AGAIN))
    if skipped:
        return NOTHING_STUCK + still
    return NOTHING_STUCK


def clear_stalled(db: Session, strategy: Strategy, *, now: datetime | None = None,
                  dry_run: bool = True, actor: User | None = None,
                  request: Request | None = None) -> dict:
    """Mark this strategy's stalled in-flight lead batches FAILED. Commits,
    unless `dry_run=True` (the default), which writes nothing and returns the
    same report.

    `actor` is who asked (stored by id in the batch's error and the audit
    row); `request`, when given, supplies the audit row's address and agent.

    Returns {"strategy_id", "dry_run", "cleared": [one dict per batch: see
    `_describe`], "skipped_running": [batches that moved inside the window],
    "leads_deleted": 0, "leads_changed": 0, "can_search_again": bool,
    "message": str}. `cleared` lists the batches that WERE cleared, or under a
    dry run the ones that WOULD be -- as lead_recovery's `recovered` does.
    `can_search_again` is whether `batch_in_flight` then has nothing left to
    count. Nothing is raised for "nothing to clear": the route decides what
    that is worth (a 409 on an apply, an answer on a preview)."""
    from app.services import pipeline_run, security_audit, standing_enrollment  # noqa: PLC0415

    now = _aware(now) if now is not None else _now()
    if not dry_run:
        # The sourcing path's lock, before the read: a batch start for this
        # strategy waits until the clear has committed, and the reverse.
        standing_enrollment.lock_strategy(db, strategy.id)
    window = pipeline_run.stalled_after()
    cutoff = now - window
    cleared: list[dict] = []
    skipped: list[dict] = []
    for batch in _in_flight_batches(db, strategy.id):
        last_moved = pipeline_run.stalled_since(batch.updated_at, batch.created_at, now)
        if last_moved is None:
            skipped.append(_running(batch))
            continue
        entry = _describe(db, strategy, batch, last_moved, now)
        if not dry_run:
            # Conditional on the row STILL being what was read: non-terminal
            # and not moved since the cutoff. A chain that came back to life
            # in between, or another clear, makes this match no row.
            done = db.execute(
                update(LeadBatch)
                .where(LeadBatch.id == batch.id, LeadBatch.strategy_id == strategy.id,
                       LeadBatch.stage.not_in(_terminal_stages()),
                       LeadBatch.updated_at < cutoff)
                .values(stage=BatchStage.FAILED,
                        error=cleared_error(actor, now, entry["stage"], last_moved))
                .execution_options(synchronize_session=False)
            ).rowcount
            if not done:
                db.refresh(batch)
                if batch.stage not in _terminal_stages():
                    skipped.append(_running(batch))
                continue
        cleared.append(entry)
    if not dry_run:
        if cleared:
            security_audit.record(
                db, action=AUDIT_ACTION, request=request,
                user_id=actor.id if actor is not None else None,
                owner_user_id=_owner_id(db, strategy, actor),
                target_type="strategy", target_id=strategy.id,
                details={"batches": len(cleared),
                         "batch_ids": [entry["batch_id"] for entry in cleared],
                         "stages": [entry["stage"] for entry in cleared]})
        db.commit()                     # the clear, its audit row, and the lock's release
        db.expire_all()                 # the UPDATE bypassed the session's loaded rows
    report = {
        "strategy_id": str(strategy.id),
        "dry_run": dry_run,
        "cleared": cleared,
        "skipped_running": skipped,
        "leads_deleted": 0,
        "leads_changed": 0,
        "can_search_again": not skipped,
        "message": _message(cleared, skipped, int(window.total_seconds() // 60)),
    }
    logger.info("lead_search_clear strategy=%s actor=%s dry_run=%s cleared=%d "
                "skipped_running=%d", strategy.id, getattr(actor, "id", None), dry_run,
                len(cleared), len(skipped))
    return report


def _owner_id(db: Session, strategy: Strategy, actor: User | None):
    """Whose data it is: the strategy's owner, which differs from the actor
    when a workspace member acts on the owner's records."""
    from app.services import notifications  # noqa: PLC0415

    return notifications.owner_of_strategy(db, strategy) or getattr(actor, "id", None)
