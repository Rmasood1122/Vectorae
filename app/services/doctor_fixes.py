"""Finding-scoped fixes for three of PR1's six pipeline-health findings
(PR2 of 4 -- docs/features/pipeline-health-checks.md; `smtp_pool_exhausted`
is PR2b, split out on R-C2 -- see the doc).

Dispatches POST /doctor/fix/{finding_code} to the EXISTING safe primitive
each finding's own docstring already names -- nothing here reimplements a
write: leads_recoverable/leads_stranded -> lead_recovery.recover;
batch_unverified_emails -> lead_batch_resume.resume_strategy; leads_unscored
-> fpta_scoring.rescore_strategy. `sequences_overlap` and
`send_approval_diverged` get NO fix here (product decision, no safe
primitive resolves either). `smtp_pool_exhausted` 404s as
`unknown_finding_code` until PR2b wires it.

EVERY PATH DEFAULTS TO dry_run=True; applying needs dry_run=False
explicit, mirroring lead_recovery.recover and the recover_leads/
rescore_leads MCP tools. Rate limiting and metering live HERE, not in the
router, so a later MCP tool (PR3) that calls `apply_fix` directly inherits
them (CONN-SERVICES, M-5).

TENANT ISOLATION (R-C4): `strategy_id`, when given, is ownership-checked
BEFORE the finding code is classified, so another tenant's strategy id
always 404s whether the code is fixable, report-only, or unknown.
"""

from __future__ import annotations

import uuid as uuid_module

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.metering import metered
from app.core.rate_limiting import enforce_rate_limit
from app.db.models import Lead, Strategy, User
from app.services import crm_service

#: The three finding codes a real fix exists for in this PR (all strategy
#: scoped). `smtp_pool_exhausted` is PR2b -- see the module docstring.
NEEDS_STRATEGY = frozenset({"leads_recoverable", "leads_stranded",
                           "batch_unverified_emails", "leads_unscored"})
FIXABLE = frozenset(NEEDS_STRATEGY)

#: The two PR1 findings a fix deliberately does not cover (product decision,
#: docs/features/pipeline-health-checks.md): no safe existing primitive
#: resolves either one.
REPORT_ONLY = frozenset({"sequences_overlap", "send_approval_diverged"})

#: Every finding code PR1's doctor_pipeline_health.account_findings can
#: produce -- used only to tell "a real finding with no fix" apart from
#: "not a Doctor finding code at all". `smtp_pool_exhausted` is listed here
#: (PR1 produces it) but not in FIXABLE until PR2b wires its fix.
ALL_FINDING_CODES = FIXABLE | REPORT_ONLY | frozenset({"smtp_pool_exhausted"})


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
    return {"finding_code": finding_code,  # leads_unscored -- the only FIXABLE code left
            **_fix_unscored(db, user, strategy, dry_run=dry_run, limit=limit)}
