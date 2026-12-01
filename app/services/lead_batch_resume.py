"""Re-run email verification for a strategy's unfinished lead batches.

A lead batch runs once: ... -> verify -> finalize (which scores). When the
verify stage was stopped -- the monthly spend cap, a verifier outage or quota,
the task time limit on a very large import -- nothing started it again, so the
batch's leads stayed EMAIL_FOUND: never VERIFIED, so never enrollable
(docs/features/lead-verify-resume.md).

`resume_strategy` finds the strategy's batches that still hold EMAIL_FOUND
leads, skips any that is visibly still running, and enqueues verify ->
finalize for the rest. Verification is per lead and committed per lead, so a
re-run only pays for leads that have no verdict yet. Every limit that applied
to the first run applies to the re-run (Spend Guard, the daily AI limit on
scoring): a cap that is still used up stops it again with the same message.

The caller passes a strategy it has ALREADY ownership-checked (R-C4).

DRY RUN (PR2 of 4, docs/features/pipeline-health-checks.md). `dry_run: bool
= True` (the default) mirrors `lead_recovery.recover`'s shape: it reports the
SAME dict -- which batches would be resumed, which are skipped as still
running, how many leads would be verified -- without moving a batch's stage,
without repointing its verifier and without starting a chain, so no
provider is ever called under a dry run. The default changed from "always
apply" to "always preview" in this PR, so every existing caller that must
keep resuming for real now passes `dry_run=False` explicitly: the REST route
(`POST /strategies/{id}/leads/verify/resume`) and the `resume_lead_verification`
MCP tool (`app/mcp/tools/lead_ops.py`).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import BatchStage, Lead, LeadBatch, LeadStatus, Strategy

#: A batch whose heartbeat (LeadBatch.updated_at) is this recent is treated as still running: two
#: verify runs over one batch would pay the verifier twice for the same leads.
#: Twice the task hard time limit, so a run that is merely slow is not doubled.
def _active_window() -> timedelta:
    return timedelta(seconds=2 * (settings.pipeline_step_timeout_seconds + 60))


_RUNNING_STAGES = (BatchStage.SOURCING, BatchStage.ENRICHING, BatchStage.QUALIFYING,
                   BatchStage.FINDING_EMAILS, BatchStage.VERIFYING)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def resume_strategy(db: Session, strategy: Strategy, *, dry_run: bool = True,
                    now: datetime | None = None, start_chain=None) -> dict:
    """Enqueue verify -> finalize for each resumable batch. Commits, unless
    `dry_run=True` (the default) -- see the module docstring.

    Returns {"resumed": [...], "skipped_running": [...], "leads_to_verify": n,
    "dry_run": bool}. Under a dry run, "resumed" lists the batches that WOULD
    be resumed -- exactly like `lead_recovery.recover`'s "recovered" count --
    and nothing is written: no batch stage change, no verifier repoint, no
    `start_chain` call, so no provider is paid for a preview.
    `start_chain` defaults to lead_tasks.start_resume_chain (verify, then a
    finalize that scores only unscored leads); tests pass a fake."""
    from app.workers import lead_tasks  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    start_chain = start_chain or lead_tasks.start_resume_chain
    rows = db.execute(
        select(Lead.batch_id, func.count(Lead.id))
        .where(Lead.strategy_id == strategy.id, Lead.batch_id.is_not(None),
               Lead.status == LeadStatus.EMAIL_FOUND)
        .group_by(Lead.batch_id)
    ).all()
    resumed: list[str] = []
    running: list[str] = []
    total = 0
    for batch_id, waiting in rows:
        batch = db.get(LeadBatch, batch_id)
        if batch is None or batch.strategy_id != strategy.id:
            continue
        heartbeat = _aware(batch.updated_at)
        if (batch.stage in _RUNNING_STAGES and heartbeat is not None
                and now - heartbeat < _active_window()):
            running.append(str(batch.id))
            continue
        if not dry_run:
            batch.stage = BatchStage.VERIFYING
            batch.error = None
            # Resume under the CURRENTLY configured verifier, not the one the
            # batch was created with. `_get_verifier` reads
            # `batch.verifier_provider or settings...`, so a batch created
            # while Hunter was configured stays pinned to Hunter for ever --
            # and when Hunter's quota ran out (HTTP 429 on every call,
            # breaker open) that pin made the batch permanently unverifiable,
            # with no way to move it short of writing to the database. A
            # resume is an operator saying "run this now", so it runs under
            # today's configuration.
            batch.verifier_provider = settings.email_verifier_provider
        resumed.append(str(batch.id))
        total += int(waiting)
    if not dry_run:
        db.commit()
        for batch_id in resumed:
            start_chain(batch_id)
    return {"resumed": resumed, "skipped_running": running, "leads_to_verify": total,
            "dry_run": dry_run}
