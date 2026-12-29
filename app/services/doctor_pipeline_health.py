"""Six READ-ONLY Doctor findings (PR1 of 4 -- docs/features/pipeline-health-checks.md).

Composes existing read-only services into new Doctor (app/services/doctor.py)
findings. No mutation, no MCP tool, no UI -- those are later PRs. Every check
is scoped through the SAME ownership the rest of Doctor uses: the
account-level checks take the caller's already-owner-filtered `strategies`
(doctor.owned_strategies) or the caller's own `user_id`; nothing here re-derives
ownership from scratch (R-C4).

WHAT EACH CHECK READS
  leads_recoverable / leads_stranded   app/services/lead_recovery.survey
  batch_unverified_emails              the same query shape
                                       app/services/lead_batch_resume.resume_strategy
                                       uses, without calling it (read-only)
  leads_unscored                      the same filter
                                       app/mcp/tools/campaigns.rescore_leads uses
  sequences_overlap                   a new read: more than one non-terminal
                                       sequence on a strategy enrolling the
                                       same lead(s) (GAP-LV-06)
  send_approval_diverged              composes
                                       app/services/send_approval_pre_auth.get_active
                                       and app/services/daily_send_approval
                                       .effective_decision (GAP-LV-09)
  smtp_pool_exhausted                 composes app/services/custom_smtp_service
                                       .list_accounts/.pick_account (M-70/71/72)

A failure in one check is logged and skipped; it never hides the others or
breaks the rest of the Doctor report (same posture as doctor._sending_findings).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    BatchStage,
    CustomSmtpAccount,
    Lead,
    LeadBatch,
    LeadStatus,
    Sequence,
    SequenceEnrollment,
    SequenceStatus,
)
from app.services.doctor import INFO, WARNING, finding, strategy_link

logger = logging.getLogger(__name__)

#: Same bound as doctor._sending_findings' MAX_CAMPAIGNS_DIAGNOSED: the most
#: recently active strategies (owned_strategies orders newest-first) are the
#: ones a person is waiting on; a per-strategy survey must stay bounded.
MAX_STRATEGIES_CHECKED = 25

#: A daily send approval still in force more than this far ahead of `now` is
#: "long-dated" -- a normal same-day decision's valid_until is hours away, not
#: days. Only a divergence this large is reported (GAP-LV-09).
DIVERGENCE_WINDOW = timedelta(days=2)

_RUNNING_BATCH_STAGES = (BatchStage.SOURCING, BatchStage.ENRICHING, BatchStage.QUALIFYING,
                         BatchStage.FINDING_EMAILS, BatchStage.VERIFYING)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _active_window() -> timedelta:
    """Same rule as lead_batch_resume / lead_recovery (M-46: do not add a
    fourth "is this batch still running" rule)."""
    from app.config import settings  # noqa: PLC0415

    return timedelta(seconds=2 * (settings.pipeline_step_timeout_seconds + 60))


def _is_batch_running(batch: LeadBatch, now: datetime) -> bool:
    heartbeat = _aware(batch.updated_at)
    return (batch.stage in _RUNNING_BATCH_STAGES and heartbeat is not None
            and now - heartbeat < _active_window())


# --------------------------------------------------------------------------
# 1. Recoverable / stranded leads (GAP-LV-01, GAP-LV-18)
# --------------------------------------------------------------------------


def _recovery_findings(session: Session, strategies, now: datetime) -> list[dict]:
    from app.services import lead_recovery  # noqa: PLC0415

    out: list[dict] = []
    for strategy, name in strategies[:MAX_STRATEGIES_CHECKED]:
        try:
            result = lead_recovery.survey(session, strategy, now=now)
        except Exception:  # noqa: BLE001 -- one bad strategy must not hide the rest
            logger.exception("doctor: lead recovery survey failed for strategy %s", strategy.id)
            session.rollback()
            continue
        recoverable = result["recoverable_total"]
        if recoverable:
            out.append(finding(
                "leads_recoverable", "leads", WARNING,
                f"“{name}” has {recoverable} dropped lead(s) that can be recovered.",
                None, strategy_link(strategy.id), strategy_id=strategy.id, count=recoverable,
                detail="Dropped by a provider or data failure, not by a person's decision."))
        stranded = result["stranded"]
        if stranded:
            out.append(finding(
                "leads_stranded", "leads", WARNING,
                f"“{name}” has {stranded} lead(s) stranded mid-chain with no email found.",
                None, strategy_link(strategy.id), strategy_id=strategy.id, count=stranded,
                detail="A chain died before finding or verifying their email; nothing "
                       "automatic re-runs it."))
    return out


# --------------------------------------------------------------------------
# 2. Batches stuck with unverified EMAIL_FOUND leads (GAP-LV-01's neighbour)
# --------------------------------------------------------------------------


def _unverified_batch_findings(session: Session, strategies, now: datetime) -> list[dict]:
    names = {s.id: n for s, n in strategies}
    if not names:
        return []
    rows = session.execute(
        select(Lead.batch_id, func.count(Lead.id))
        .where(Lead.strategy_id.in_(list(names)), Lead.batch_id.is_not(None),
               Lead.status == LeadStatus.EMAIL_FOUND)
        .group_by(Lead.batch_id)
    ).all()
    out: list[dict] = []
    for batch_id, waiting in rows:
        batch = session.get(LeadBatch, batch_id)
        if batch is None or batch.strategy_id not in names:
            continue
        if _is_batch_running(batch, now):
            continue
        name = names[batch.strategy_id]
        out.append(finding(
            "batch_unverified_emails", "leads", WARNING,
            f"“{name}” has {waiting} lead(s) with an email found but never verified.",
            None, strategy_link(batch.strategy_id), strategy_id=batch.strategy_id,
            count=int(waiting),
            detail="Verification stopped (spend cap, verifier outage or quota) and "
                   "nothing has resumed it since."))
    return out


# --------------------------------------------------------------------------
# 3. Leads with no FPTA score (GAP-UI-01's neighbour)
# --------------------------------------------------------------------------


def _unscored_lead_findings(session: Session, strategies, now: datetime) -> list[dict]:
    from app.services.fpta_scoring import SCORABLE  # noqa: PLC0415
    from app.services.local_business import CUSTOMER_SOURCE  # noqa: PLC0415

    names = {s.id: n for s, n in strategies}
    if not names:
        return []
    rows = session.execute(
        select(Lead.strategy_id, func.count(Lead.id))
        .where(Lead.strategy_id.in_(list(names)), Lead.status.in_(SCORABLE),
               Lead.source != CUSTOMER_SOURCE, Lead.fpta_scored_at.is_(None))
        .group_by(Lead.strategy_id)
    ).all()
    out: list[dict] = []
    for sid, count in rows:
        if not count:
            continue
        out.append(finding(
            "leads_unscored", "leads", INFO,
            f"“{names[sid]}” has {count} lead(s) with no F-P-T-A score yet.",
            None, strategy_link(sid), strategy_id=sid, count=int(count)))
    return out


# --------------------------------------------------------------------------
# 4. Overlapping sequences (GAP-LV-06)
# --------------------------------------------------------------------------


def _overlapping_sequence_findings(session: Session, strategies, now: datetime) -> list[dict]:
    names = {s.id: n for s, n in strategies}
    if not names:
        return []
    sequences = session.execute(
        select(Sequence).where(Sequence.strategy_id.in_(list(names)),
                               Sequence.status != SequenceStatus.COMPLETED)
    ).scalars().all()
    by_strategy: dict = {}
    for seq in sequences:
        by_strategy.setdefault(seq.strategy_id, []).append(seq)
    out: list[dict] = []
    for sid, seqs in by_strategy.items():
        if len(seqs) < 2:
            continue
        seq_ids = [s.id for s in seqs]
        rows = session.execute(
            select(SequenceEnrollment.lead_id,
                   func.count(func.distinct(SequenceEnrollment.sequence_id)))
            .where(SequenceEnrollment.sequence_id.in_(seq_ids))
            .group_by(SequenceEnrollment.lead_id)
        ).all()
        overlapping = sum(1 for _lead_id, c in rows if c > 1)
        if overlapping:
            out.append(finding(
                "sequences_overlap", "sending", WARNING,
                f"“{names[sid]}” has {len(seqs)} active sequences enrolling the same "
                "lead(s).",
                None, strategy_link(sid), strategy_id=sid, count=overlapping,
                detail=f"{overlapping} lead(s) are enrolled in more than one of this "
                       "strategy's non-completed sequences at once."))
    return out


# --------------------------------------------------------------------------
# 5. Daily send-approval state diverged from the standing pre-auth (GAP-LV-09)
# --------------------------------------------------------------------------


def _send_approval_divergence_findings(session: Session, user_id, now: datetime) -> list[dict]:
    from app.services import daily_send_approval as dsa  # noqa: PLC0415
    from app.services import send_approval_pre_auth as pre_auth  # noqa: PLC0415

    pre = pre_auth.get_active(session, user_id, now=now)
    decision = dsa.effective_decision(session, user_id, now)
    if (pre is None and decision is not None and decision.status == dsa.APPROVED
            and decision.valid_until is not None
            and _aware(decision.valid_until) - now > DIVERGENCE_WINDOW):
        return [finding(
            "send_approval_diverged", "sending", WARNING,
            "Automatic sending stays approved through "
            f"{decision.valid_until.date().isoformat()} with no active standing "
            "pre-authorization behind it.",
            None, None,
            detail="The pre-authorization that minted this daily approval has expired "
                   "or been cancelled, but the long-dated approval it created is still "
                   "in force.")]
    return []


# --------------------------------------------------------------------------
# 6. SMTP mailbox pool exhausted (M-70 / M-71 / M-72)
# --------------------------------------------------------------------------


def _smtp_pool_findings(session: Session, user_id, now: datetime) -> list[dict]:
    from app.services import custom_smtp_service  # noqa: PLC0415

    # A REMOVED mailbox (credentials erased, `removed_at` set) is not a
    # connected mailbox: it can never send again and its owner no longer sees
    # it. Counting it reported "no connected mailbox can send" to an account
    # that removed its only SMTP mailbox and sends from Gmail.
    all_accounts = session.execute(
        select(CustomSmtpAccount).where(CustomSmtpAccount.user_id == user_id,
                                        CustomSmtpAccount.removed_at.is_(None))
    ).scalars().all()
    if not all_accounts:
        return []   # never configured custom SMTP -- Gmail is the normal path
    active = [a for a in all_accounts if a.is_active]
    if custom_smtp_service.pick_account(
            session, user_id, now=now, sunday_rest=False) is not None:
        return []
    detail = (f"All {len(all_accounts)} connected mailbox(es) are deactivated or paused."
              if not active else
              f"{len(active)} of {len(all_accounts)} mailbox(es) are active, and every "
              "one is at its daily sending limit right now.")
    return [finding(
        "smtp_pool_exhausted", "sending", WARNING,
        "No connected mailbox can send right now.",
        None, "/settings?tab=integrations", detail=detail)]


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------


def account_findings(session: Session, user_id, strategies, now: datetime) -> list[dict]:
    """The six PR1 checks, aggregated for doctor.examine_account. READ-ONLY.

    `strategies` is the caller's already owner-filtered
    `doctor.owned_strategies(session, user_id)` result -- never re-queried
    here (R-C4). A failing check is logged and skipped so it never hides the
    others."""
    out: list[dict] = []
    for check in (_recovery_findings, _unverified_batch_findings,
                 _unscored_lead_findings, _overlapping_sequence_findings):
        try:
            out += check(session, strategies, now)
        except Exception:  # noqa: BLE001 -- one failing check must not hide the rest
            logger.exception("doctor: pipeline-health check %s failed", check.__name__)
            session.rollback()
    for check in (_send_approval_divergence_findings, _smtp_pool_findings):
        try:
            out += check(session, user_id, now)
        except Exception:  # noqa: BLE001
            logger.exception("doctor: pipeline-health check %s failed", check.__name__)
            session.rollback()
    return out
