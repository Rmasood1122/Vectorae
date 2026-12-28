"""Give a strategy's recoverable dropped leads another pass.

Spec: docs/features/lead-recovery.md.

WHY. A lead dropped at the email stage is terminal: nothing automatic ever
looks at it again. On the one live strategy that was 451 of 542 leads (83%),
and most of them were dropped for reasons a RE-RUN can genuinely change --
a domain-lookup provider that was failing, a geography rule that has since
been corrected, a name the parser mangled. Re-sourcing instead would pay a
provider again for leads already bought (GAP-LV-01).

WHAT IT DOES. Moves those leads back to ENRICHED, records where they came
from, and re-runs find_emails -> verify -> finalize for their batches. Every
limit that applied the first time applies again (Spend Guard, suppression,
Guardrails exclusions, the named-role gate): recovery re-opens the question,
it does not answer it.

STRANDED LEADS. A chain that dies can leave leads ENRICHED with no email and
nothing running (424 of them, GAP-LV-18). They are counted as `stranded` and
their batches re-run the same way. Spec: docs/features/stranded-lead-recovery.md.

WHAT IT NEVER DOES. A lead dropped because of a PERSON'S decision or an
operator's is left alone -- suppression, an exclusion list, a data-subject
objection, a duplicate. Those are not failures to retry.

ASKED AGAIN TOO SOON. A lead that was recovered, looked up again and answered
the same way is not offered again for RETRY_AFTER: the answer was clean, so a
third lookup is paid for and changes nothing. Naming its reason in `reasons`
retries it anyway (after changing provider, for instance).

Counted and picked in SQL, by column. Whole leads are 30 KB each, and this
runs in the web process (docs/features/dashboard-queue-truth.md section 5).

The caller passes a strategy it has ALREADY ownership-checked (R-C4).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import BatchStage, Lead, LeadBatch, LeadStatus, Strategy

logger = get_logger(__name__)

#: Drop reasons a re-run can change. Each is a FAILURE of ours or of a
#: provider, not a decision about the person.
RECOVERABLE: frozenset[str] = frozenset({
    "no_domain",            # no domain was found to search
    "domain_lookup_error",  # the provider failed (GAP-LV-01's real fault)
    "domain_rejected",      # a domain was found but did not match the name
    "geography_unknown",    # no geography on file -- the rule has since changed
    "geography_mismatch",   # refused on country; the ICP may have changed since
    "no_person_name",       # the name was absent or mangled (GAP-LV-03)
    "no_email_found",       # the finder searched and found nothing
    # The email provider refused the request for this one lead with a 4xx
    # (lead_tasks.FINDER_REJECTED) -- its data or ours, never the person's choice.
    "email_provider_rejected",
})

#: Never recovered, and the reason each one is final. Spelled out so that a
#: new drop reason has to be classified deliberately rather than inherited.
TERMINAL: dict[str, str] = {
    "suppressed": "the person is on the suppression list",
    "excluded": "the account's own exclusion list matched",
    "opted_out_at_data_provider": "the person objected at the provider (HTTP 451)",
    "duplicate_email": "another lead in this strategy already holds the address",
    "below_qualification_score": "the ICP score refused it; re-score instead",
    # Run Pipeline v2 (app/workers/lead_tasks.py GATE_DROP_REASON), written
    # only while `scoring_gate_enabled` is on. A decision, not a provider
    # failure: re-running the email chain would pay the verifier again and
    # undo the gate's answer without asking it. The status the lead held is
    # kept beside the reason (`scoring_gate_dropped_from`) for a re-gate.
    "failed_scoring_gate": "the scoring gate refused it; nothing re-gates a lead yet",
}

#: A GDPR-erased lead is a TOMBSTONE, not a drop with a reason: the erasure
#: REPLACES enrichment_json with {"gdpr_deleted": True}, so there is no
#: `dropped_reason` left to classify and it would read as "unknown". Keyed on
#: the flag itself so the protection does not depend on a reason string that
#: no longer exists. (An earlier version listed "gdpr_deleted" in TERMINAL,
#: which was never written anywhere and so protected nothing.)
ERASED_FLAG = "gdpr_deleted"

#: Where the previous drop reason is kept once a lead is recovered.
RECOVERED_FROM = "recovered_from"
RECOVERY_COUNT = "recovery_count"
RECOVERED_AT = "recovered_at"

#: How long a retried lead with the same clean answer is left alone.
RETRY_AFTER = timedelta(days=30)

#: The provider failed, so a retry has told us nothing yet. Every other
#: recoverable reason is an answer.
FAILED_NOT_ANSWERED = frozenset({"domain_lookup_error", "email_provider_rejected"})

_ERASED = "erased"
_RETRIED = "retried_recently"
_CHUNK = 100

_RUNNING_STAGES = (BatchStage.SOURCING, BatchStage.ENRICHING, BatchStage.QUALIFYING,
                   BatchStage.FINDING_EMAILS, BatchStage.VERIFYING)


def _active_window() -> timedelta:
    # Same rule as lead_batch_resume: twice the hard step limit, so a batch
    # that is merely slow is not re-run alongside itself.
    return timedelta(seconds=2 * (settings.pipeline_step_timeout_seconds + 60))


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _is_running(batch: LeadBatch, now: datetime) -> bool:
    """The ONE "is this batch still running" rule this module uses, shared by
    dropped and stranded leads (M-46: do not add another)."""
    heartbeat = _aware(batch.updated_at)
    return (batch.stage in _RUNNING_STAGES and heartbeat is not None
            and now - heartbeat < _active_window())


def _stranded(db: Session, strategy: Strategy, now: datetime) -> tuple[dict, list]:
    """ENRICHED leads with no email, counted per batch that is NOT running.

    Returns ({batch_id: count}, [running batch ids holding such leads]). The
    batch is the unit: find_emails re-runs every ENRICHED lead it holds. A
    lead with no batch has nothing to re-run and is not counted.
    """
    rows = db.execute(
        select(Lead.batch_id, func.count(Lead.id))
        .where(Lead.strategy_id == strategy.id, Lead.batch_id.is_not(None),
               Lead.status == LeadStatus.ENRICHED, Lead.email.is_(None))
        .group_by(Lead.batch_id)
    ).all()
    stranded: dict = {}
    running: list = []
    for batch_id, count in rows:
        batch = db.get(LeadBatch, batch_id)
        if batch is None or batch.strategy_id != strategy.id:
            continue
        if _is_running(batch, now):
            running.append(batch_id)
        else:
            stranded[batch_id] = int(count)
    return stranded, running


def classify(reason: str | None) -> str:
    """"recoverable" | "terminal" | "unknown" for one drop reason.

    An unrecognised reason is NOT recovered: a reason nobody has classified
    might be a person's decision, and guessing wrong mails someone who asked
    not to be mailed.
    """
    if reason in RECOVERABLE:
        return "recoverable"
    if reason in TERMINAL:
        return "terminal"
    return "unknown"


def _stored(key: str):
    return Lead.enrichment_json[key].as_string()


def _erased():
    return func.coalesce(Lead.enrichment_json[ERASED_FLAG].as_boolean(), False).is_(True)


def _retried_recently(now: datetime):
    """SQL: this lead was recovered in the last RETRY_AFTER, looked up again,
    and answered the same. Leads recovered before the time was stored count
    from their last change, which is the second answer being written."""
    since = now - RETRY_AFTER
    reason, at = _stored("dropped_reason"), _stored(RECOVERED_AT)
    return and_(reason == _stored(RECOVERED_FROM), reason.not_in(sorted(FAILED_NOT_ANSWERED)),
                # The stamp is always UTC and written one way, so it compares as text.
                or_(at >= _stamp(since), and_(at.is_(None), Lead.updated_at >= since)))


def _stamp(at: datetime) -> str:
    return _aware(at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def survey(db: Session, strategy: Strategy, *, now: datetime | None = None) -> dict:
    """What could be recovered, by reason. Reads only -- no writes, no spend.

    This is what makes the operation answerable before it is run: the 83%
    figure was only ever visible by querying production by hand.
    """
    now = now or datetime.now(timezone.utc)
    kind = case((_erased(), _ERASED), (_retried_recently(now), _RETRIED), else_="").label("kind")
    counts: dict[str, dict[str, int]] = {"recoverable": {}, "terminal": {}, "unknown": {}}
    total, by_kind = 0, {_ERASED: 0, _RETRIED: 0}
    for what, reason, count in db.execute(
            select(kind, _stored("dropped_reason").label("reason"), func.count(Lead.id))
            .where(Lead.strategy_id == strategy.id, Lead.status == LeadStatus.DROPPED)
            .group_by("kind", "reason")).all():
        total += count
        if what == _ERASED or (what == _RETRIED and classify(reason) == "recoverable"):
            by_kind[what] += count
        else:
            bucket = counts[classify(reason)]
            bucket[str(reason)] = bucket.get(str(reason), 0) + count
    return {
        "dropped_total": total,
        "recoverable_total": sum(counts["recoverable"].values()),
        # Looked up again within RETRY_AFTER with the same answer: not offered.
        "retried_recently": by_kind[_RETRIED],
        "erased": by_kind[_ERASED],
        "by_reason": counts,
        # Not dropped at all: `enriched`, no email, and no chain running.
        "stranded": sum(_stranded(db, strategy, now)[0].values()),
    }


def _return_to_enriched(db: Session, lead_ids: list, now: datetime) -> None:
    """Re-open these leads. Flushed and let go, a chunk at a time, inside the
    caller's one transaction."""
    for lead in db.execute(select(Lead).where(Lead.id.in_(lead_ids))).scalars():
        stored = dict(lead.enrichment_json or {})
        stored[RECOVERED_FROM] = stored.pop("dropped_reason", None)
        stored[RECOVERY_COUNT] = int(stored.get(RECOVERY_COUNT) or 0) + 1
        stored[RECOVERED_AT] = _stamp(now)
        # The domain verdict is re-decided by the next pass; leaving the
        # old one would make _no_domain_reason report a stale failure.
        stored.pop("domain_lookup", None)
        lead.enrichment_json = stored
        lead.status = LeadStatus.ENRICHED
    db.flush()


def recover(db: Session, strategy: Strategy, *, reasons: set[str] | None = None,
            limit: int = 1000, dry_run: bool = True, now: datetime | None = None,
            start_chain=None) -> dict:
    """Return recoverable dropped leads to ENRICHED and re-run their batches.

    `reasons` narrows to specific drop reasons (each must be in RECOVERABLE;
    an unknown one raises rather than silently recovering nothing). Named
    reasons also include leads retried in the last RETRY_AFTER, which are
    otherwise left alone and counted as `retried_recently`.
    `dry_run=True` (the default) reports what it would do and writes nothing.
    Commits once, then dispatches one chain per batch.

    Stranded leads (ENRICHED, no email, batch not running) ride along as
    `stranded`; `reasons` does not filter them. `limit` caps the dropped leads
    moved; a stranded-only batch is added while budget remains, re-run whole.
    """
    from app.workers import lead_tasks  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    start_chain = start_chain or lead_tasks.start_recovery_chain
    if reasons is not None:
        unknown = sorted(set(reasons) - RECOVERABLE)
        if unknown:
            raise ValueError(f"not recoverable drop reason(s): {', '.join(unknown)}")
    wanted = set(reasons) if reasons else set(RECOVERABLE)

    dropped = (Lead.strategy_id == strategy.id, Lead.status == LeadStatus.DROPPED,
               _stored("dropped_reason").in_(sorted(wanted)), _erased().is_(False))
    too_soon = 0
    if reasons is None:
        too_soon = int(db.execute(select(func.count(Lead.id)).where(
            *dropped, _retried_recently(now))).scalar_one())
        # NULL (a lead never recovered) is not "true", so it stays in.
        dropped += (func.coalesce(_retried_recently(now), False).is_(False),)
    candidates = db.execute(
        select(Lead.id, Lead.batch_id, _stored("dropped_reason").label("reason"))
        .where(*dropped).order_by(Lead.created_at, Lead.id).limit(limit)).all()

    # DECIDE THE BATCHES FIRST, THEN MOVE THE LEADS. The other order strands
    # them: a lead flipped DROPPED -> ENRICHED whose batch is then skipped as
    # still running is committed ENRICHED with no chain dispatched, and
    # survey()/recover() only look at DROPPED, so nothing can ever see it
    # again. A lead with no batch at all has the same problem -- there is
    # nothing to re-run for it.
    stranded_by_batch, stranded_running = _stranded(db, strategy, now)
    runnable: set = set()
    skipped_running: list[str] = [str(batch_id) for batch_id in stranded_running]
    for batch_id in {lead.batch_id for lead in candidates if lead.batch_id}:
        batch = db.get(LeadBatch, batch_id)
        if batch is None or batch.strategy_id != strategy.id:
            continue
        if _is_running(batch, now):
            if str(batch.id) not in skipped_running:
                skipped_running.append(str(batch.id))
            continue
        runnable.add(batch_id)

    picked = [lead for lead in candidates if lead.batch_id in runnable]
    held = [lead for lead in candidates if lead.batch_id not in runnable]
    # Stranded leads in a batch already being re-run go with it. A
    # stranded-only batch spends what is left of `limit`.
    budget = limit - len(picked)
    stranded = 0
    for batch_id, count in stranded_by_batch.items():
        if batch_id not in runnable:
            if budget <= 0:
                continue
            runnable.add(batch_id)
            budget -= count
        stranded += count
    by_reason: dict[str, int] = {}
    for lead in picked:
        by_reason[lead.reason] = by_reason.get(lead.reason, 0) + 1

    batches: list[str] = []
    if not dry_run:
        for start in range(0, len(picked), _CHUNK):
            _return_to_enriched(db, [lead.id for lead in picked[start:start + _CHUNK]], now)
        for batch_id in runnable:
            batch = db.get(LeadBatch, batch_id)
            batch.stage = BatchStage.QUALIFYING   # next step is find_emails
            batch.error = None
            # Heartbeat, written explicitly: a stranded lead does not change
            # status, so this alone stops a second call starting a second
            # chain (a batch already at QUALIFYING would not be UPDATEd).
            batch.updated_at = now
            batches.append(str(batch.id))
        db.commit()
        for batch_id in batches:
            start_chain(batch_id)

    result = {"strategy_id": str(strategy.id), "dry_run": dry_run,
              "recovered": len(picked), "by_reason": by_reason, "stranded": stranded,
              "batches": batches, "skipped_running": skipped_running,
              # Left DROPPED on purpose: their batch is still running, or
              # they have no batch to re-run. Reported so they are visible
              # rather than silently absent from `recovered`.
              "held": len(held), "retried_recently": too_soon}
    logger.info("lead_recovery strategy=%s dry_run=%s recovered=%d stranded=%d held=%d "
                "by_reason=%s batches=%d skipped_running=%d", strategy.id, dry_run,
                len(picked), stranded, len(held), by_reason, len(batches),
                len(skipped_running))
    return result
