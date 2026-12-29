"""Finding-scoped fixes for all four fixable pipeline-health findings (PR2
wired three; PR2b -- this change -- wires the fourth, `smtp_pool_exhausted`
-- docs/features/pipeline-health-checks.md).

Dispatches POST /doctor/fix/{finding_code} to the EXISTING safe primitive
each finding's own docstring already names -- nothing here reimplements a
write: leads_recoverable/leads_stranded -> lead_recovery.recover;
batch_unverified_emails -> lead_batch_resume.resume_strategy; leads_unscored
-> fpta_scoring.rescore_strategy; lead_search_stuck (the older Doctor's own
finding, app/services/doctor.py) -> lead_search_recovery.clear_stalled.
`sequences_overlap` and
`send_approval_diverged` get NO fix here (product decision, no safe
primitive resolves either).

`smtp_pool_exhausted` is a POINTER, not a mutation: `app/services
/mailbox_health.py`'s `resume()` only ever enumerates `GmailAccount`, so
there is no safe automatic repair to apply for a `CustomSmtpAccount` pool --
the fix reports which mailboxes are deactivated or active-but-capped and
the exact human route (`PATCH /smtp-accounts/{id}` with `{"is_active":
true}`) to reactivate one. It never writes, so `dry_run` makes no
difference to it (see `_fix_smtp_pool`'s own docstring) -- `applied` is
always `False` and the response carries a `note` saying so, which is how a
caller tells this apart from an apply-with-no-effect.

EVERY MUTATING PATH DEFAULTS TO dry_run=True; applying needs dry_run=False
explicit, mirroring lead_recovery.recover and the recover_leads/
rescore_leads MCP tools. Rate limiting and metering live HERE, not in the
router, so a later MCP tool (PR3) that calls `apply_fix` directly inherits
them (CONN-SERVICES, M-5).

TENANT ISOLATION (R-C4): `strategy_id`, when given, is ownership-checked
BEFORE the finding code is classified, so another tenant's strategy id
always 404s whether the code is fixable, report-only, or unknown.
`smtp_pool_exhausted` needs no `strategy_id` at all -- it is scoped to the
caller's own `user_id`, the same account-level scope PR1's
`_smtp_pool_findings` check uses.
"""

from __future__ import annotations

import uuid as uuid_module

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.metering import metered
from app.core.rate_limiting import enforce_rate_limit
from app.db.models import CustomSmtpAccount, Lead, Strategy, User
from app.services import crm_service

#: The finding codes a real fix exists for that need a strategy_id.
NEEDS_STRATEGY = frozenset({"leads_recoverable", "leads_stranded",
                           "batch_unverified_emails", "leads_unscored",
                           # app/services/doctor.py's own finding (not one of
                           # PR1's): docs/features/stuck-lead-search.md.
                           "lead_search_stuck"})

#: Fixable with no strategy_id -- an account-level pointer report, never a
#: mutation (see module docstring).
POINTER_ONLY = frozenset({"smtp_pool_exhausted"})

FIXABLE = NEEDS_STRATEGY | POINTER_ONLY

#: The two PR1 findings a fix deliberately does not cover (product decision,
#: docs/features/pipeline-health-checks.md): no safe existing primitive
#: resolves either one.
#: The other four are app/services/doctor_mail_health.py's: each needs something
#: only the owner can do or decide (docs/features/doctor-mail-health.md).
REPORT_ONLY = frozenset({"sequences_overlap", "send_approval_diverged", "queue_overdue",
                         "mailbox_unreadable", "bounce_rate_over_limit",
                         "sequence_named_test"})

#: Every finding code PR1's doctor_pipeline_health.account_findings can
#: produce -- used only to tell "a real finding with no fix" apart from
#: "not a Doctor finding code at all".
ALL_FINDING_CODES = FIXABLE | REPORT_ONLY


class NoFixForFinding(Exception):
    """A real PR1 finding code (REPORT_ONLY) with no fix action."""


class UnknownFindingCode(Exception):
    """Not one of PR1's eight finding codes at all."""


class StrategyRequired(ValueError):
    """This finding needs a strategy_id and none was given."""


def _owned_strategy(db: Session, strategy_id, user: User) -> Strategy:
    """The one ownership check every strategy-scoped fix goes through
    (R-C4) -- the same helper the MCP write tools use, so a strategy id from
    another tenant 404s here exactly as it would there."""
    return crm_service.owned_strategy(db, strategy_id, user)


# --------------------------------------------------------------------------
# 1. leads_recoverable / leads_stranded -> lead_recovery.recover
# --------------------------------------------------------------------------


def _fix_recoverable(db: Session, user: User, strategy: Strategy, *,
                     dry_run: bool, limit: int) -> dict:
    from app.services import lead_recovery  # noqa: PLC0415

    if dry_run:
        result = lead_recovery.recover(db, strategy, limit=limit, dry_run=True)
    else:
        # A dry run spends nothing, so only an apply is rate limited and
        # metered -- exactly POST /strategies/{id}/leads/recovery's own split.
        enforce_rate_limit(str(user.id), "lead_recovery", "RATE_LIMIT_AI_ACTION")
        with metered(db, user, "lead_recovery", refuse_after=False):
            result = lead_recovery.recover(db, strategy, limit=limit, dry_run=False)
    return {"applied": not dry_run, **result}


# --------------------------------------------------------------------------
# 2. batch_unverified_emails -> lead_batch_resume.resume_strategy
# --------------------------------------------------------------------------


def _fix_unverified_batch(db: Session, user: User, strategy: Strategy, *,
                          dry_run: bool) -> dict:
    from app.services import lead_batch_resume  # noqa: PLC0415

    if not dry_run:
        # Same limit as POST /strategies/{id}/leads/verify/resume; a dry run
        # makes no provider call, so it is neither rate limited nor metered
        # (the same split lead_recovery.recover's own dry run uses).
        enforce_rate_limit(str(user.id), "leads_source", "RATE_LIMIT_LEADS_SOURCE")
    result = lead_batch_resume.resume_strategy(db, strategy, dry_run=dry_run)
    return {"applied": not dry_run, **result}


# --------------------------------------------------------------------------
# 3. leads_unscored -> fpta_scoring.rescore_strategy
# --------------------------------------------------------------------------


def _would_score_count(db: Session, strategy: Strategy, limit: int) -> int:
    """The same eligibility fpta_scoring.rescore_strategy(only_unscored=True)
    would act on -- counted, never scored, so a dry run never calls the
    model. Mirrors doctor_pipeline_health._unscored_lead_findings' own
    filter (PR1); the canonical write path is still rescore_strategy alone
    (CONN-SERVICES) -- this only answers "how many", not "which"."""
    from app.services.fpta_scoring import SCORABLE  # noqa: PLC0415
    from app.services.local_business import CUSTOMER_SOURCE  # noqa: PLC0415

    where = [Lead.strategy_id == strategy.id, Lead.status.in_(SCORABLE),
             Lead.source != CUSTOMER_SOURCE, Lead.fpta_scored_at.is_(None)]
    ids = db.execute(select(Lead.id).where(*where).limit(limit)).scalars().all()
    return len(ids)


def _fix_unscored(db: Session, user: User, strategy: Strategy, *,
                  dry_run: bool, limit: int) -> dict:
    if dry_run:
        return {"applied": False, "dry_run": True,
                "would_score": _would_score_count(db, strategy, limit),
                "only_unscored": True}
    from app.services import fpta_scoring  # noqa: PLC0415

    # Same limit as POST /strategies/{id}/leads/fpta/rescore; rescore_strategy
    # itself opens the `metered("lead_scoring")` scope around the real model
    # calls, so metering wraps score_leads only -- never the dry-run count
    # above, which never imports fpta_scoring at all.
    enforce_rate_limit(str(user.id), "fpta_rescore", "RATE_LIMIT_AI_ACTION")
    result = fpta_scoring.rescore_strategy(db, strategy, user, only_unscored=True,
                                           limit=limit)
    return {"applied": True, "dry_run": False, "scored": result["scored"],
            "eligible": result["eligible"], "only_unscored": True}


# --------------------------------------------------------------------------
# 3b. lead_search_stuck -> lead_search_recovery.clear_stalled
# --------------------------------------------------------------------------


def _fix_stuck_search(db: Session, user: User, strategy: Strategy, *,
                      dry_run: bool) -> dict:
    """Clear the strategy's lead search that stopped and never finished
    (docs/features/stuck-lead-search.md). A preview reads only; an apply is
    rate limited under the route's own scope and writes the service's audit
    row. Nothing is spent either way, so nothing is metered. A search that
    moved inside the heartbeat window is never touched: the result then
    carries it under `skipped_running` and an empty `cleared`."""
    from app.services import lead_search_recovery  # noqa: PLC0415

    if not dry_run:
        enforce_rate_limit(str(user.id), lead_search_recovery.RATE_SCOPE,
                           lead_search_recovery.RATE_SETTING)
    result = lead_search_recovery.clear_stalled(db, strategy, dry_run=dry_run, actor=user)
    return {"applied": bool(not dry_run and result["cleared"]), **result}


# --------------------------------------------------------------------------
# 4. smtp_pool_exhausted -> pointer report only (PR2b; no safe automatic fix)
# --------------------------------------------------------------------------


def _mailbox_summary(account: CustomSmtpAccount) -> dict:
    return {"id": str(account.id), "email_address": account.email_address}


def _fix_smtp_pool(db: Session, user: User) -> dict:
    """Report which of the caller's own CustomSmtpAccount rows are
    deactivated or active-but-at-today's-warmup-cap, plus the exact route a
    human uses to reactivate one. NEVER a mutation: `mailbox_health.resume()`
    only ever enumerates `GmailAccount` (M-70/71/72), so there is no safe
    automatic repair to apply instead
    (docs/features/pipeline-health-checks.md). `dry_run` is accepted by the
    router but makes no difference here -- the caller tells this apart from
    an apply-with-no-effect by `applied` always being False plus `note`."""
    from app.services import custom_smtp_service  # noqa: PLC0415

    accounts = custom_smtp_service.list_accounts(db, user.id, include_inactive=True)
    deactivated = [_mailbox_summary(a) for a in accounts if not a.is_active]
    active_but_capped = []
    limits = custom_smtp_service.warmup_limits(db, accounts, sunday_rest=False)
    for account in accounts:
        if not account.is_active:
            continue
        sent = custom_smtp_service.sends_today(db, account.id)
        cap = limits[account.id]
        if sent >= cap:
            active_but_capped.append({**_mailbox_summary(account),
                                      "sends_today": sent, "daily_cap": cap})
    return {
        "applied": False,
        "note": "Report-only: no safe automatic fix exists for a custom SMTP "
               "pool (mailbox_health.resume() only ever enumerates Gmail "
               "accounts). dry_run has no effect -- reactivate a mailbox "
               "yourself with the route below.",
        "deactivated": deactivated,
        "active_but_capped": active_but_capped,
        "reactivate_route": "PATCH /smtp-accounts/{id}",
        "reactivate_body": {"is_active": True},
    }


# --------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------


def apply_fix(db: Session, user: User, finding_code: str, *,
             strategy_id: uuid_module.UUID | str | None = None,
             dry_run: bool = True, limit: int = 1000) -> dict:
    """Preview (dry_run=True, the default) or apply the fix for one of PR1's
    pipeline-health findings. Raises NoFixForFinding, UnknownFindingCode
    or StrategyRequired; the router maps each to its own HTTP response."""
    strategy: Strategy | None = None
    if strategy_id is not None:
        # Ownership is checked before anything about the finding code is
        # decided -- see the module docstring (tenant isolation).
        strategy = _owned_strategy(db, strategy_id, user)

    if finding_code in REPORT_ONLY:
        raise NoFixForFinding(finding_code)
    if finding_code not in FIXABLE:
        raise UnknownFindingCode(finding_code)
    if finding_code in NEEDS_STRATEGY and strategy is None:
        raise StrategyRequired(f"finding '{finding_code}' needs a strategy_id")

    if finding_code in ("leads_recoverable", "leads_stranded"):
        return {"finding_code": finding_code,
                **_fix_recoverable(db, user, strategy, dry_run=dry_run, limit=limit)}
    if finding_code == "batch_unverified_emails":
        return {"finding_code": finding_code,
                **_fix_unverified_batch(db, user, strategy, dry_run=dry_run)}
    if finding_code == "leads_unscored":
        return {"finding_code": finding_code,
                **_fix_unscored(db, user, strategy, dry_run=dry_run, limit=limit)}
    if finding_code == "lead_search_stuck":
        return {"finding_code": finding_code,
                **_fix_stuck_search(db, user, strategy, dry_run=dry_run)}
    return {"finding_code": finding_code,  # smtp_pool_exhausted -- the only POINTER_ONLY code
            **_fix_smtp_pool(db, user)}
