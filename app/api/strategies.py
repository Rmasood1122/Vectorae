"""Strategies — creation (enqueues the pipeline), status/progress, and
password-confirmed deletion."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StrictInt
from typing import Literal
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.metering import refuse_if_daily_limit_reached
from app.core.logging import get_logger
from app.core.plans import PlanLimitExceeded, check_plan_limit, plan_limit_response
from app.core.rate_limiting import AUTH_WINDOW_SECONDS, enforce_rate_limit
from app.api.schemas import (
    StrategyCreate,
    StrategyOut,
    StrategyResumeIn,
    StrategyPassOverrideIn,
    StrategyReverifyIn,
    StrategyStatusOut,
)
from app.db.base import get_db
from datetime import datetime, timezone

from app.config import settings
from app.db.models import (
    EnrollmentStatus, FlowType, GmailAccount, Lead, LeadStatus, Message, MessageStatus,
    Outcome, OutcomeEvent, Product, Sequence as SequenceModel,
    SequenceEnrollment, Strategy, StrategyStatus, User,
)
from app.api import spend_guard as spend_guard_api
from app.pipeline import budget_plan
from app.services import auth as auth_svc
from app.services import icp_criteria, lead_target, pipeline_run, pipeline_schedule, standing_enrollment
from app.services import security_audit, strategy_read, strategy_write, usage_meter, verification_override
from app.services import sequence_engine as engine
from app.workers import tasks as worker_tasks
from app.workers import outreach_tasks

logger = get_logger("api.strategies")

router = APIRouter(tags=["strategies"])

# The exact detail a wrong confirmation password carries. The frontend matches
# on it (a contract, like EMAIL_NOT_VERIFIED). 403, never 401: a 401 would send
# the client into refresh-then-retry and, failing that, sign the user out for
# mistyping a password.
INVALID_PASSWORD = "INVALID_PASSWORD"


class StrategyDeleteIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


MIN_BUDGET_USD = 0.50


def _budget_micros(usd: float) -> int:
    """Validate a requested budget against the server's bounds; return micros."""
    ceiling = settings.pipeline_max_usd_ceiling
    if usd < MIN_BUDGET_USD or usd > ceiling:
        raise HTTPException(
            status_code=422,
            detail=f"max_budget_usd must be between ${MIN_BUDGET_USD:.2f} and "
                   f"${ceiling:.2f} (server ceiling)",
        )
    return int(round(usd * 1_000_000))


def _planned_steps(strategy: Strategy) -> int:
    return strategy_read.planned_steps(strategy)


def _strategy_out(db: Session, strategy: Strategy) -> StrategyOut:
    out = StrategyOut.model_validate(strategy)
    out.steps_per_phase = strategy.steps_per_phase
    out.planned_steps = _planned_steps(strategy)
    out.budget_usd = (strategy.budget_micros / 1_000_000
                      if strategy.budget_micros is not None else None)
    out.spent_usd = usage_meter.spent_micros(db, strategy.id) / 1_000_000
    product = db.get(Product, strategy.product_id)
    out.business_type = product.business_type if product is not None else None
    out.service_area = strategy.service_area_json
    out.local_offer = strategy.local_offer
    return out


def _owned_strategy(db: Session, strategy_id: uuid.UUID, current_user: User) -> Strategy:
    """Fetch a strategy and verify it belongs to current_user, else 404.

    Mirrors leads.py::_owned_strategy. 404 rather than 403 in both branches so
    a strategy id belonging to another account cannot be confirmed to exist.
    """
    strategy = db.get(Strategy, strategy_id)
    if strategy is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    product = db.get(Product, strategy.product_id)
    if product is None or product.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="strategy not found")
    return strategy


def _campaign_is_sending(db: Session, strategy: Strategy) -> bool:
    """The campaign is active and someone is still enrolled in one of its
    sequences (active, or paused for an out-of-office and due to resume).

    Product defect #19: the delete guard used to key on StrategyStatus
    .EXECUTING, which nothing assigns (a strategy stays `verified` while its
    outreach runs), so a sending strategy could be deleted."""
    if strategy.campaign_state != "active":
        return False
    return db.execute(
        select(SequenceEnrollment.id)
        .join(SequenceModel, SequenceModel.id == SequenceEnrollment.sequence_id)
        .where(SequenceModel.strategy_id == strategy.id,
               SequenceEnrollment.status.in_((EnrollmentStatus.ACTIVE,
                                              EnrollmentStatus.PAUSED)))
        .limit(1)
    ).first() is not None


def _refuse_if_daily_ai_limit_reached(db: Session, user: User) -> None:
    """P0-5: don't enqueue a pipeline the account cannot pay for today.

    The worker enforces the cap before every model call anyway
    (usage_meter.check_budget); this answers early with a clear 429 instead of
    queueing a run that would stop at its first call. Uses the caller's own
    account id only.
    """
    refuse_if_daily_limit_reached(db, user.id)


# Rate limited: the most expensive operation in the system (a 72/144-step
# pipeline plus 10 verification passes, ~150 Claude calls). See
# app/core/config.py::RATE_LIMIT_STRATEGIES for why the limit is 2/hour.
@router.post("/products/{product_id}/strategies", response_model=StrategyOut,
             status_code=202)
def create_strategy(
    product_id: uuid.UUID,
    body: StrategyCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StrategyOut:
    """Create a strategy and enqueue its research pipeline.

    flow_type is inferred from whether the product has past clients when
    not given explicitly. Explicit with_clients on a product without past
    clients is rejected — Flow 1 is anchored on real patterns."""
    # Rate limit AFTER validation, not as a route dependency: a route-level
    # dependency runs before FastAPI validates `body`, so a malformed payload
    # burned a slot without creating anything. See
    # app/core/rate_limiting.py::enforce_rate_limit.
    enforce_rate_limit(str(current_user.id), "strategies", "RATE_LIMIT_STRATEGIES")
    # Every check and the enqueue: strategy_write.create, shared with the
    # connector (app/mcp/tools/campaigns.py).
    strategy = strategy_write.create(
        db, current_user, product_id, flow_type=body.flow_type,
        max_budget_usd=body.max_budget_usd, service_area=body.service_area,
        local_offer=body.local_offer, autopilot=body.autopilot, request=request,
        icp_criteria_json=body.icp)
    return _strategy_out(db, strategy)


def local_context_or_422(db: Session, product: Product, service_area,
                         local_offer: str | None) -> tuple[dict | None, str | None]:
    """Local business mode: validate a strategy's service area and offer.

    422 when either is given but the flag is off or the product has no
    business type. The ServiceArea model has already validated the area's
    shape (country, city/postcode, radius bounds, time zone)."""
    offer = (local_offer or "").strip() or None
    if service_area is None and offer is None:
        return None, None
    from app.services import local_business  # noqa: PLC0415

    if not local_business.enabled(db):
        raise HTTPException(status_code=422, detail=local_business.LOCAL_MODE_DISABLED)
    if product.business_type is None:
        raise HTTPException(
            status_code=422,
            detail="a service area or local offer needs the product to be a local "
                   "business first (business_type on the product)")
    area = service_area.model_dump() if service_area is not None else None
    return area, offer


def check_new_strategy_allowed(db: Session, current_user: User) -> None:
    """The account-level checks every new strategy passes: the plan's
    max_strategies (402) and today's AI cap (429).

    Shared by create_strategy and F06 Quickstart (app/api/quickstart.py), which
    creates a strategy too and must not be a way around either limit.
    """
    # F-AI-01: the plan's max_strategies. Counted over the caller's OWN
    # strategies, across all their products -- never another account's.
    owned_strategies = db.execute(
        select(func.count(Strategy.id))
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == current_user.id)
    ).scalar_one()
    try:
        check_plan_limit(current_user, "max_strategies", owned_strategies)
    except PlanLimitExceeded as exc:
        raise HTTPException(status_code=402, detail=plan_limit_response(exc))
    _refuse_if_daily_ai_limit_reached(db, current_user)


def plan_budget(db: Session, flow_type: FlowType,
                max_budget_usd: float | None) -> tuple[int, int | None]:
    """(budget_micros, steps_per_phase) for a new strategy, or 422.

    Shared by create_strategy and F06 Quickstart."""
    budget_micros = _budget_micros(
        max_budget_usd if max_budget_usd is not None
        else settings.pipeline_max_usd_default
    )
    # F-AI-01b: fit the run to the budget -- fewer steps per phase for a small
    # one -- rather than letting it stop short. None = the full pipeline.
    try:
        steps_per_phase = budget_plan.plan_steps_per_phase(
            budget_micros, flow_type, usage_meter.price_table(db))
    except budget_plan.BudgetTooSmall as exc:
        raise HTTPException(
            status_code=422,
            detail=f"A budget of ${exc.budget_micros / 1_000_000:.2f} cannot run a "
                   f"complete pipeline; this flow needs at least "
                   f"${exc.minimum_micros / 1_000_000:.2f}.",
        )
    return budget_micros, budget_plan.apply_research_mode(steps_per_phase, flow_type)


@router.get("/strategies/{strategy_id}", response_model=StrategyStatusOut)
def get_strategy(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StrategyStatusOut:
    """Overall status + per-phase progress for every pipeline in the flow.

    Built by strategy_read.pipeline_status, which the connector also uses
    (app/mcp/tools/strategies.py)."""
    strategy = _owned_strategy(db, strategy_id, current_user)
    return StrategyStatusOut(**strategy_read.pipeline_status(db, strategy))


@router.post("/strategies/{strategy_id}/resume", response_model=StrategyOut, status_code=202)
def resume_strategy(
    strategy_id: uuid.UUID,
    body: StrategyResumeIn | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StrategyOut:
    """Re-enqueue the research pipeline for a strategy that stopped early.

    `run_pipeline` is resumable by construction: the engine asks for the first
    step with no persisted row, so a re-enqueue continues from the crash point
    and never replays a completed step (the unique constraint on the
    research_steps row enforces that regardless of timing).

    Nothing could trigger that resume from outside the worker. Celery's own
    retry gives up after max_retries, and monitoring.detect_stale_pipeline_steps
    is deliberately detection-only -- "strategies are flagged and logged, never
    mutated", because the M1 engine owns status transitions. A strategy whose
    worker died therefore stayed stuck in `researching` forever with no way for
    the owner or an operator to restart it.
    """
    strategy = _owned_strategy(db, strategy_id, current_user)

    # Terminal states: run_pipeline itself refuses these, but answer with a
    # clear 409 rather than a 202 that quietly does nothing.
    if strategy.status in (StrategyStatus.VERIFIED, StrategyStatus.NEEDS_HUMAN_REVIEW):
        raise HTTPException(
            status_code=409,
            detail=f"strategy status is '{strategy.status.value}' - the pipeline "
                   "has already finished; there is nothing to resume",
        )
    # A strategy whose outreach is live stays `verified` (StrategyStatus
    # .EXECUTING is never assigned -- product defect #19), so the terminal-state
    # check above is what keeps a resume from resetting a running campaign's
    # strategy to 'researching'. The old EXECUTING guard here never fired.

    # F-AI-01: a run that stopped on its budget resumes with a larger one.
    if body is not None and body.max_budget_usd is not None:
        new_micros = _budget_micros(body.max_budget_usd)
        spent = usage_meter.spent_micros(db, strategy.id)
        if new_micros <= spent:
            raise HTTPException(
                status_code=422,
                detail=f"max_budget_usd must exceed the ${spent / 1_000_000:.2f} "
                       "already spent on this strategy",
            )
        strategy.budget_micros = new_micros
    _refuse_if_daily_ai_limit_reached(db, current_user)
    # F07: forecast the rest of the run; a refusal (429) leaves nothing changed.
    spend_guard_api.guard_strategy_resume(db, current_user, strategy)
    if strategy.status is StrategyStatus.BUDGET_EXHAUSTED:
        strategy.status = StrategyStatus.PENDING
        strategy.error = None
    db.commit()
    db.refresh(strategy)

    worker_tasks.run_pipeline.delay(str(strategy.id))
    return _strategy_out(db, strategy)


@router.post("/strategies/{strategy_id}/reverify", response_model=StrategyOut,
             status_code=202)
def reverify_strategy(
    strategy_id: uuid.UUID,
    body: StrategyReverifyIn | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StrategyOut:
    """Run the 10 verification passes again on a strategy that ended in
    `needs_human_review`, reusing its finished research.

    Before this, that state was a dead end: /resume refuses it and nothing else
    starts verification, so the only way forward was a brand-new strategy and a
    second payment for research that already existed. This does NOT mark
    anything verified -- every pass is judged again from scratch and the status
    becomes `verified` only if all ten come back PASS.

    Only `needs_human_review` is accepted: the research is complete there by
    construction (verification only starts after the last step).
    """
    strategy = _owned_strategy(db, strategy_id, current_user)
    if strategy.status is not StrategyStatus.NEEDS_HUMAN_REVIEW:
        raise HTTPException(
            status_code=409,
            detail=f"strategy status is '{strategy.status.value}' - only a "
                   "strategy waiting for human review can be re-verified",
        )

    if body is not None and body.max_budget_usd is not None:
        new_micros = _budget_micros(body.max_budget_usd)
        spent = usage_meter.spent_micros(db, strategy.id)
        if new_micros <= spent:
            raise HTTPException(
                status_code=422,
                detail=f"max_budget_usd must exceed the ${spent / 1_000_000:.2f} "
                       "already spent on this strategy",
            )
        strategy.budget_micros = new_micros

    # F07: forecast the verification run; a refusal (429) leaves nothing changed.
    spend_guard_api.guard_strategy_reverify(db, current_user, strategy)
    strategy.status = StrategyStatus.VERIFYING
    strategy.error = None
    db.commit()
    db.refresh(strategy)

    worker_tasks.run_verification.delay(
        str(strategy.id), body.max_attempts if body is not None else None)
    return _strategy_out(db, strategy)


@router.post("/strategies/{strategy_id}/override-passes", response_model=StrategyOut)
def override_failed_passes(
    strategy_id: uuid.UUID,
    body: StrategyPassOverrideIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StrategyOut:
    """Human sign-off on 1-3 failed verification passes of the latest COMPLETE
    verification run; moves the strategy to `verified`. Allowed from
    `needs_human_review`, `budget_exhausted`, or a `verifying` run that has gone
    quiet (killed worker).

    Recorded as a human decision (who, when, why) in the pass log and the
    security audit trail; the judge's original FAIL rows are kept. The Legal &
    compliance pass can never be overridden. See
    app/services/verification_override.py for the rules.
    """
    strategy = _owned_strategy(db, strategy_id, current_user)
    if not body.acknowledge:
        raise HTTPException(
            status_code=422,
            detail="acknowledge must be true: you are passing these checks "
                   "yourself, not the automated judge",
        )
    try:
        overridden = verification_override.apply_override(
            strategy, pass_nos=body.pass_nos, reason=body.reason,
            user_id=current_user.id, user_email=current_user.email)
    except verification_override.OverrideRefused as exc:
        db.rollback()
        security_audit.record(
            db, action=security_audit.STRATEGY_PASSES_OVERRIDE_DENIED, request=request,
            user_id=current_user.id, target_type="strategy", target_id=strategy.id,
            details={"reason": exc.detail})
        db.commit()
        raise HTTPException(status_code=exc.status, detail=exc.detail)

    strategy.status = StrategyStatus.VERIFIED
    strategy.error = None
    security_audit.record(
        db, action=security_audit.STRATEGY_PASSES_OVERRIDDEN, request=request,
        user_id=current_user.id, target_type="strategy", target_id=strategy.id,
        details={"passes": overridden, "reason": body.reason.strip()})
    db.commit()
    db.refresh(strategy)
    # Autopilot launch: a person's sign-off is what Autopilot was waiting for.
    from app.workers import autopilot_tasks  # noqa: PLC0415

    autopilot_tasks.enqueue_advance(db, strategy.id)
    return _strategy_out(db, strategy)


@router.delete("/strategies/{strategy_id}")
def delete_strategy(
    strategy_id: uuid.UUID,
    body: StrategyDeleteIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Permanently delete a strategy, after re-checking the account password.

    WHOSE PASSWORD. The person who is signed in (request.state.actor). In a
    workspace, current_user is the OWNER whose data this is, and a manager
    must confirm with their own password, not know the owner's. SDRs and
    viewers never get here: app/services/rbac.py refuses DELETE for both.

    ORDER. Rate limit (well-formed requests only), then ownership (404 -- an id
    from another account is not confirmed to exist, and no password is tested
    against it), then the live-campaign guard, then the password. The limit
    shares RATE_LIMIT_AUTH and its window with login but has its OWN bucket, so
    mistyping here cannot lock anyone out of signing in, while a stolen access
    token still cannot be used to brute-force the password.

    WHAT GOES. Everything that hangs off the strategy -- research steps, leads,
    batches, sequences, messages, analytics -- through the database's ON DELETE
    CASCADE / SET NULL rules. Deleted with a Core DELETE rather than
    session.delete(): the ORM relationships have no passive_deletes, so the ORM
    would first try to NULL every child's NOT NULL strategy_id. The
    tamper-evident activity trail keeps its rows (opaque refs, no FK) by design.

    AUDIT. The deletion and its security_audit_events row commit together; a
    refused attempt is recorded and committed on its own.
    """
    actor: User = getattr(request.state, "actor", None) or current_user
    enforce_rate_limit(f"acct:{actor.id}", "password_confirm", "RATE_LIMIT_AUTH",
                       AUTH_WINDOW_SECONDS)

    strategy = _owned_strategy(db, strategy_id, current_user)

    # Review L3: a send task has claimed a message and is transmitting it now.
    in_flight = db.execute(
        select(Message.id).join(Lead, Lead.id == Message.lead_id)
        .where(Lead.strategy_id == strategy.id, Message.status == MessageStatus.SENDING)
        .limit(1)
    ).first()
    if in_flight is not None:
        raise HTTPException(
            status_code=409,
            detail="A message of this strategy is being sent right now. Try the "
                   "delete again in a minute.",
        )
    if _campaign_is_sending(db, strategy):
        raise HTTPException(
            status_code=409,
            detail="This strategy's campaign is still sending. Pause the campaign "
                   "before deleting the strategy.",
        )

    if not auth_svc.verify_password(body.password, actor.password_hash):
        security_audit.record(
            db, action=security_audit.STRATEGY_DELETE_DENIED, request=request,
            user_id=actor.id, owner_user_id=current_user.id,
            target_type="strategy", target_id=strategy.id,
            details={"reason": "invalid_password"})
        db.commit()
        raise HTTPException(status_code=403, detail=INVALID_PASSWORD)

    deleted_at = datetime.now(timezone.utc)
    security_audit.record(
        db, action=security_audit.STRATEGY_DELETED, request=request,
        user_id=actor.id, owner_user_id=current_user.id,
        target_type="strategy", target_id=strategy.id,
        details={"product_id": str(strategy.product_id),
                 "status": strategy.status.value,
                 "flow_type": strategy.flow_type.value,
                 "deleted_at": deleted_at.isoformat()})
    db.flush()
    db.expunge(strategy)
    db.execute(delete(Strategy).where(Strategy.id == strategy_id)
               .execution_options(synchronize_session=False))
    db.commit()
    logger.info("strategy %s deleted by user %s (owner %s)", strategy_id, actor.id,
                current_user.id)
    return {"deleted": True, "id": str(strategy_id), "deleted_at": deleted_at.isoformat()}


class RunOutboundIn(BaseModel):
    #: Contact the strategy's verified, not-yet-enrolled leads before any new
    #: lead search: with one or more waiting, no search is started.
    verified_leads_first: bool = False
    #: Requested lead source for sourcing: "apollo", "hunter", "dataset", or None
    #: for auto-selection based on strategy defaults and ICP matching.
    source: Literal["apollo", "hunter", "dataset"] | None = None


@router.get("/strategies/{strategy_id}/run-outbound/preview")
def run_outbound_preview(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """What "verified leads first" would find for this strategy: how many
    verified leads no sequence has enrolled yet, and whether a standing
    sequence would enrol them. Read only; 404 for a strategy that is not yours."""
    strategy = _owned_strategy(db, strategy_id, current_user)
    return {"strategy_id": str(strategy.id),
            "verified_waiting": pipeline_run.verified_waiting(db, strategy),
            "standing_sequence": standing_enrollment.has_standing_sequence(db, strategy.id)}


class AutoRunIn(BaseModel):
    """A daily Run Pipeline at a local time, in an IANA zone.

    `timezone` is a NAME ("America/New_York"), never an abbreviation or an
    offset: "9am EST" is UTC-5 in winter and UTC-4 in summer, so an offset is
    wrong for half the year (docs/features/auto-run-schedule.md).
    """
    local_time: str = Field(description="Local wall-clock time, HH:MM, e.g. 09:00")
    timezone: str = Field(max_length=64,
                          description="IANA zone name, e.g. America/New_York")


@router.get("/strategies/{strategy_id}/auto-run")
def get_auto_run(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """This strategy's daily auto Run Pipeline schedule, if it has one.

    `enabled` false means nothing runs on a schedule, which is the default for
    every strategy. Read only; 404 for a strategy that is not yours."""
    strategy = _owned_strategy(db, strategy_id, current_user)
    return {"strategy_id": str(strategy.id), **pipeline_schedule.describe(strategy)}


@router.put("/strategies/{strategy_id}/auto-run")
def set_auto_run(
    strategy_id: uuid.UUID,
    body: AutoRunIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Switch on (or move) the daily Run Pipeline for ONE strategy.

    The run happens server-side on the hourly beat burst, so it needs no
    browser, phone or computer to be on. It calls exactly what the "Run
    Pipeline" button calls, with "verified leads first" ON -- an unattended
    run never pays a provider for new leads while leads it already has sit
    uncontacted.

    404 for a strategy that is not yours; 422 `invalid_schedule` for a time
    that is not HH:MM or a zone that is not an IANA name."""
    strategy = _owned_strategy(db, strategy_id, current_user)
    try:
        parsed = datetime.strptime(body.local_time.strip(), "%H:%M").time()
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"error": "invalid_schedule",
                    "message": "local_time must be a 24-hour HH:MM time, for example 09:00"},
        ) from exc
    try:
        pipeline_schedule.set_schedule(db, strategy, local_time=parsed,
                                       timezone_name=body.timezone)
    except pipeline_schedule.InvalidSchedule as exc:
        raise HTTPException(
            status_code=422,
            detail={"error": "invalid_schedule", "message": str(exc)},
        ) from exc
    db.commit()
    db.refresh(strategy)
    return {"strategy_id": str(strategy.id), **pipeline_schedule.describe(strategy)}


@router.delete("/strategies/{strategy_id}/auto-run")
def clear_auto_run(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Switch the daily Run Pipeline off. Nothing else about the strategy
    changes, and messages already scheduled are untouched. Idempotent:
    clearing a strategy that has no schedule succeeds and reports
    `enabled: false`. 404 for a strategy that is not yours."""
    strategy = _owned_strategy(db, strategy_id, current_user)
    pipeline_schedule.clear_schedule(db, strategy)
    db.commit()
    db.refresh(strategy)
    return {"strategy_id": str(strategy.id), **pipeline_schedule.describe(strategy)}


class LeadTargetIn(BaseModel):
    """How many leads the owner wants sourced for this strategy in a calendar
    month (docs/features/monthly-lead-target.md). The range is checked by the
    service, which names the plan's limit in its refusal."""
    monthly_lead_target: StrictInt = Field(
        description="Leads wanted this calendar month (UTC), from 1 to the plan's "
                    "lead limit for one strategy")


#: Both writes share one bucket, sized like the other small per-row writes.
_LEAD_TARGET_RATE = ("lead_target_write", "RATE_LIMIT_CRM_WRITE")


class IcpUpdateRequest(BaseModel):
    """Request model for updating ICP criteria.

    Accepts a dict with optional fields like industries, locations, keywords, etc.
    """
    icp: dict = Field(description="ICP criteria dict (e.g., industries, locations)")


@router.get("/strategies/{strategy_id}/icp")
def get_icp(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Retrieve ICP criteria for a strategy.

    Returns {strategy_id, icp, has_criteria} where has_criteria is a boolean
    for frontend convenience (True if icp is not empty dict else False).

    404 for a strategy that is not yours.
    """
    strategy = _owned_strategy(db, strategy_id, current_user)
    icp_dict = icp_criteria.get_icp_criteria(db, strategy_id, current_user.id)
    has_criteria = bool(icp_dict)
    return {
        "strategy_id": str(strategy.id),
        "icp": icp_dict,
        "has_criteria": has_criteria,
    }


@router.patch("/strategies/{strategy_id}/icp")
def patch_icp(
    strategy_id: uuid.UUID,
    request: IcpUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Update ICP criteria for a strategy.

    Returns {strategy_id, icp, summary} where summary is a human-readable
    string describing the criteria.

    404 for a strategy that is not yours.
    """
    strategy = _owned_strategy(db, strategy_id, current_user)
    return icp_criteria.update_icp_criteria(
        db, strategy_id, current_user.id, request.icp
    )


@router.get("/strategies/{strategy_id}/lead-target")
def get_lead_target(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """This strategy's monthly lead target and how it is being paced: sourced
    this month, remaining, days left, today's quota, the next search's size,
    and a plain `reason` when nothing is being sourced or the target cannot
    be reached. `monthly_lead_target` null means none is set, the default.
    Read only; 404 for a strategy that is not yours."""
    strategy = _owned_strategy(db, strategy_id, current_user)
    return {"strategy_id": str(strategy.id), **lead_target.describe(db, strategy)}


@router.put("/strategies/{strategy_id}/lead-target")
def set_lead_target(
    strategy_id: uuid.UUID,
    body: LeadTargetIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Set (or change) the monthly lead target of ONE strategy.

    Lead sourcing is then spread over the days left in the month toward that
    number, server-side, and only while the deployment setting
    `lead_target_enabled` is on. It never goes past the plan's lead limit or
    the account's spend cap, and it starts nothing by itself here.

    404 for a strategy that is not yours; 422 `lead_target_invalid` for a
    number below 1; 422 `lead_target_above_plan` for a number above the
    plan's lead limit for one strategy -- refused, never clamped."""
    enforce_rate_limit(str(current_user.id), *_LEAD_TARGET_RATE)
    strategy = _owned_strategy(db, strategy_id, current_user)
    try:
        lead_target.set_target(db, strategy, body.monthly_lead_target)
    except lead_target.TargetAbovePlan as exc:
        db.rollback()
        raise HTTPException(
            status_code=422,
            detail={"error": "lead_target_above_plan", "message": str(exc),
                    "limit": exc.limit},
        ) from exc
    except lead_target.InvalidTarget as exc:
        db.rollback()
        raise HTTPException(
            status_code=422,
            detail={"error": "lead_target_invalid", "message": str(exc)},
        ) from exc
    db.commit()
    db.refresh(strategy)
    return {"strategy_id": str(strategy.id), **lead_target.describe(db, strategy)}


@router.delete("/strategies/{strategy_id}/lead-target")
def clear_lead_target(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Remove the monthly lead target. Lead sourcing returns to its usual
    fixed size; leads already sourced and batches already running are
    untouched. Idempotent. 404 for a strategy that is not yours."""
    enforce_rate_limit(str(current_user.id), *_LEAD_TARGET_RATE)
    strategy = _owned_strategy(db, strategy_id, current_user)
    lead_target.clear_target(db, strategy)
    db.commit()
    db.refresh(strategy)
    return {"strategy_id": str(strategy.id), **lead_target.describe(db, strategy)}


@router.post("/strategies/{strategy_id}/run-outbound", status_code=202)
def run_outbound(
    strategy_id: uuid.UUID,
    request: Request,
    body: RunOutboundIn | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Run the pipeline for ONE verified, active strategy (the Pipeline page's
    "Run Pipeline" button) and report what each step really did.

    All of it is `pipeline_run.run` (docs/features/run-pipeline.md), which the
    `run_outbound` connector tools call too:
      1. starts ONE lead-sourcing batch unless one is already in flight or it
         is refused (Autopilot enabled, plan lead room, spend cap, no search
         criteria on record); a batch that looks stuck is reported as such;
      2. enrols verified, not-yet-enrolled leads into the strategy's standing
         sequence, if it has one;
      3. nudges Autopilot and says whether anything was queued;
      4. dispatches THIS strategy's due messages -- no other account's.

    Not idempotent in cost: a call can start paid sourcing, so it is rate
    limited per account per strategy. With `verified_leads_first` and verified
    leads still waiting, step 1 starts no search (`sourcing: "skipped"`).
    404 for a strategy that is not yours,
    409 for one that is not verified or whose campaign is paused. The body
    carries `ok`, `summary`, `nothing_happened` and one field per step.
    """

    # FIRST statement, outside the try: the limit must be consumed before any
    # side effect, and `except Exception` below would otherwise turn a limiter
    # failure into a 500 instead of letting the refusal through.
    enforce_rate_limit(pipeline_run.rate_identity(current_user.id, strategy_id),
                       pipeline_run.RATE_SCOPE, pipeline_run.RATE_SETTING)
    try:
        strategy = _owned_strategy(db, strategy_id, current_user)
        refused = pipeline_run.refusal(strategy, "run-outbound")
        if refused:
            raise HTTPException(status_code=409, detail=refused)
        return pipeline_run.run(db, strategy, current_user,
                               verified_leads_first=bool(body and body.verified_leads_first),
                               source_requested=body.source if body else None)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("run_outbound_error", strategy_id=str(strategy_id),
                    user_id=str(current_user.id), error=str(exc),
                    error_type=type(exc).__name__)
        raise HTTPException(status_code=500, detail="run outbound failed") from exc


class BulkDeleteLeadsIn(BaseModel):
    statuses: list[str] = Field(default=["dropped"])
    delete_all: bool = Field(default=False)


@router.post("/strategies/{strategy_id}/leads/bulk-delete", status_code=200)
def bulk_delete_leads(
    strategy_id: uuid.UUID,
    body: BulkDeleteLeadsIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Permanently delete leads by status from a strategy.

    Provides a way to clean up imported leads that don't match the ICP.
    Statuses can be: sourced, enriched, email_found, flagged, dropped.
    """
    strategy = _owned_strategy(db, strategy_id, current_user)

    # Convert string status values to LeadStatus enum
    valid_statuses = [LeadStatus(s) for s in body.statuses]

    # Build the delete query
    delete_stmt = delete(Lead).where(
        Lead.strategy_id == strategy_id,
        Lead.status.in_(valid_statuses)
    )

    # Execute and count
    result = db.execute(delete_stmt)
    deleted_count = result.rowcount
    db.commit()

    logger.info(
        "bulk-delete-leads: strategy %s, deleted %d leads by statuses %s, user %s",
        strategy_id, deleted_count, body.statuses, current_user.id,
    )

    return {
        "strategy_id": str(strategy_id),
        "deleted_count": deleted_count,
        "statuses": body.statuses,
        "message": f"Deleted {deleted_count} leads",
    }


@router.get("/strategies/{strategy_id}/campaign")
def campaign_overview(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Campaign overview: leads by status, sends today vs cap, reply rate,
    meetings booked, bounce rate, paused/active state (M3 Chunk 5).

    Owner-scoped like every other /strategies route. This endpoint had NO
    auth dependency at all until now: anyone who knew or guessed a strategy
    UUID could read that account's lead counts, send volume against its
    daily cap, reply/bounce/booking rates and per-channel breakdown, with no
    credentials. It survived the Phase A audit because
    test_campaign_cross_tenant_isolation requested "/campaigns" (plural),
    which matches no route -- the 404 it asserted came from the router, so
    the test was green without ever reaching this handler.
    """
    strategy = _owned_strategy(db, strategy_id, current_user)
    owner = db.get(Product, strategy.product_id)

    lead_counts = dict(db.execute(
        select(Lead.status, func.count(Lead.id))
        .where(Lead.strategy_id == strategy_id).group_by(Lead.status)
    ).all())
    leads_by_status = {s.value: lead_counts.get(s, 0) for s in LeadStatus}

    sent = db.execute(
        select(func.count(Message.id)).join(Lead, Lead.id == Message.lead_id)
        .where(Lead.strategy_id == strategy_id,
               Message.status.in_([MessageStatus.SENT, MessageStatus.BOUNCED]))
    ).scalar_one()

    def _outcome_count(event: OutcomeEvent) -> int:
        return db.execute(
            select(func.count(Outcome.id)).join(Lead, Lead.id == Outcome.lead_id)
            .where(Lead.strategy_id == strategy_id, Outcome.event == event)
        ).scalar_one()

    replied = _outcome_count(OutcomeEvent.REPLIED)
    bounced = _outcome_count(OutcomeEvent.BOUNCED)
    booked = _outcome_count(OutcomeEvent.BOOKED)
    unsubscribed = db.execute(                  # people, not clicks of their link
        select(func.count(func.distinct(Outcome.lead_id))).join(Lead, Lead.id == Outcome.lead_id)
        .where(Lead.strategy_id == strategy_id, Outcome.event == OutcomeEvent.UNSUBSCRIBED)
    ).scalar_one()

    now = datetime.now(timezone.utc)
    sends_today = cap_today = None
    product = owner
    account = db.execute(
        select(GmailAccount).where(GmailAccount.user_id == product.user_id)
    ).scalar_one_or_none()
    # Product defect #21: the caps and the bounce threshold the send path and
    # the auto-pause really use -- a workspace compliance rule can lower them.
    from app.services import compliance_rules  # noqa: PLC0415

    if account is not None:
        sends_today = engine.sends_today(db, str(account.id), now)
        # F03: the same cap the send path enforces (stepped ramp when the
        # Deliverability Autopilot is on; unchanged when it is off), with the
        # rule cap and the mailbox-health cap applied the way
        # outreach_tasks.send_message_impl applies them.
        from app.services import deliverability_autopilot, mailbox_health  # noqa: PLC0415

        effective_cap = compliance_rules.campaign_daily_cap(db, strategy, "email")
        health_cap = mailbox_health.gate(db, account.user_id, str(account.id))["cap"]
        if health_cap is not None:
            effective_cap = (health_cap if effective_cap is None
                             else min(effective_cap, health_cap))
        cap_today = engine.ramp_allowance(db, account, now.date(), effective_cap,
                                          autopilot=deliverability_autopilot.enabled(db))

    # ---- per-channel stats (M4 Chunk 3) ---------------------------------
    from app.db.models import ChannelType, InboundReply, WhatsAppTemplate
    from app.services import send_holds
    from app.services.whatsapp_window import window_state_for_lead

    def _channel_block(channel: ChannelType) -> dict:
        sent_c = db.execute(
            select(func.count(Message.id)).join(Lead, Lead.id == Message.lead_id)
            .where(Lead.strategy_id == strategy_id,
                   Message.channel == channel,
                   Message.status.in_([MessageStatus.SENT, MessageStatus.BOUNCED]))
        ).scalar_one()
        # A message a send-time guard HOLDS (bounce shield, champion tracker,
        # plan limit: FAILED + prefix) was never attempted, so it is not a
        # delivery failure (app/services/send_holds.py).
        failed_c = db.execute(
            select(func.count(Message.id)).join(Lead, Lead.id == Message.lead_id)
            .where(Lead.strategy_id == strategy_id,
                   Message.channel == channel,
                   Message.status.in_([MessageStatus.FAILED, MessageStatus.BOUNCED]),
                   send_holds.not_held_clause())
        ).scalar_one()
        replied_c = db.execute(
            select(func.count(Outcome.id)).join(Lead, Lead.id == Outcome.lead_id)
            .where(Lead.strategy_id == strategy_id,
                   Outcome.event == OutcomeEvent.REPLIED,
                   Outcome.channel == channel.value)
        ).scalar_one()
        return {
            "sent_total": sent_c,
            "delivery_rate": round((sent_c - failed_c) / sent_c, 4) if sent_c else None,
            "reply_rate": round(replied_c / sent_c, 4) if sent_c else None,
        }

    email_stats = _channel_block(ChannelType.EMAIL)
    email_stats["sends_today"] = sends_today
    email_stats["daily_cap_today"] = cap_today

    wa_stats = _channel_block(ChannelType.WHATSAPP)
    wa_stats["sends_today"] = engine.whatsapp_sends_today(db, now)
    wa_stats["daily_cap_today"] = engine.whatsapp_daily_allowance(
        db, now.date(), compliance_rules.campaign_daily_cap(db, strategy, "whatsapp"))
    wa_stats["window_open_count"] = sum(
        1 for lead_row in db.execute(
            select(Lead).where(Lead.strategy_id == strategy_id,
                               Lead.whatsapp_last_inbound_at.isnot(None))
        ).scalars()
        if window_state_for_lead(lead_row, now).open
    )
    template_ids = db.execute(
        select(Message.whatsapp_template_id)
        .join(Lead, Lead.id == Message.lead_id)
        .where(Lead.strategy_id == strategy_id,
               Message.whatsapp_template_id.isnot(None))
        .distinct()
    ).scalars().all()
    wa_stats["templates_in_use"] = [
        {"id": str(t.id), "name": t.name, "language": t.language,
         "status": t.status.value}
        for t in (db.get(WhatsAppTemplate, tid) for tid in template_ids)
        if t is not None
    ]
    needs_attention = db.execute(
        select(func.count(Message.id)).join(Lead, Lead.id == Message.lead_id)
        .where(Lead.strategy_id == strategy_id,
               Message.status == MessageStatus.NEEDS_TEMPLATE)
    ).scalar_one()
    wa_stats["needs_template_count"] = needs_attention

    # Messages held because the owner's current plan does not cover them
    # (app/services/plan_holds.py), with their distinct reasons, so the
    # campaign page can say why steps are not going out.
    plan_errors = db.execute(
        select(Message.error).join(Lead, Lead.id == Message.lead_id)
        .where(Lead.strategy_id == strategy_id,
               send_holds.held_clause((send_holds.PLAN_LIMIT_PREFIX,)))
    ).scalars().all()
    plan_reasons = sorted({(e or "")[len(send_holds.PLAN_LIMIT_PREFIX):]
                           for e in plan_errors})

    return {
        "strategy_id": str(strategy.id),
        "campaign_state": strategy.campaign_state,
        "campaign_pause_reason": strategy.campaign_pause_reason,
        "leads_by_status": leads_by_status,
        "sent_total": sent,
        "sends_today": sends_today,
        "daily_cap_today": cap_today,
        "channels": {"email": email_stats, "whatsapp": wa_stats},
        "reply_rate": round(replied / sent, 4) if sent else 0.0,
        "bounce_rate": round(bounced / sent, 4) if sent else 0.0,
        # The auto-pause fires when the bounce rate is ABOVE this.
        "bounce_pause_threshold": compliance_rules.bounce_threshold(db, strategy),
        "meetings_booked": booked,
        "unsubscribed": unsubscribed,
        "plan_holds": {"count": len(plan_errors), "reasons": plan_reasons[:5]},
    }


# NOTE: a GET /strategies list route used to live here (added for the M6
# CLI's `clienthunter status` command). It was removed because
# app/api/ui_support.py registers the SAME path earlier in app/main.py's
# include_router() order, so this one was silently unreachable -- by the
# frontend AND by the CLI. ui_support.py's version is what's actually
# served; it now has the owner-check this one had. CLI compatibility
# (its response shape is lighter than StrategyStatusOut -- no per-phase
# progress/verification) is a follow-up: either point the CLI at a
# lighter shape intentionally, or give this route a distinct path like
# /strategies/full and update the CLI to use it.