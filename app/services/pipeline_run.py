"""Run Pipeline: one click, one strategy, the truth about what happened.

Spec: docs/features/run-pipeline.md.

WHY THIS EXISTS
`POST /strategies/{id}/run-outbound` (the Pipeline page's button) and the
`run_outbound` connector tool each carried their own copy of the same body,
and that body:
  * answered `advance_queued: True` whatever happened -- a strategy without
    Autopilot enqueues nothing (autopilot_tasks.enqueue_advance);
  * dispatched EVERY account's due messages and reported the total as this
    strategy's (dispatch_due_messages_impl had no scope);
  * found no leads and enrolled nobody unless Autopilot was on, and Autopilot
    sources exactly one batch per strategy, ever (M-46);
  * had no rate limit, though it is the manual trigger for paid work.
A third caller, `run_outbound_in_workspace`, raised for every caller.

WHAT `run` DOES, FOR ONE STRATEGY
  1. Sourcing. If no lead batch of the strategy is in flight, start ONE --
     the daily job's batch (lead_tasks.start_discovery_batch, the daily job's
     size). Never a second while one runs: that pays providers twice (M-46).
  2. Enrolment. If the strategy has a standing sequence, enrol its verified,
     not-yet-enrolled leads (standing_enrollment.enroll_new_leads); its
     result is reported unchanged.
  3. Autopilot. The existing nudge, and its TRUE result.
  4. Dispatch. Enqueue this strategy's due messages -- only this strategy's.

Each step is reported on its own; `nothing_happened` says so when none of
them did anything, with the reasons. A step that raises is reported as an
error by NAME (never by exception text) and the later steps still run: a
batch that was started must not be hidden behind a 500 from a later step.

WHAT IT DOES NOT DO
It adds no send path and touches no send-time gate (R-L1): enrolment goes
through the standing sequence's stored confirmation and the launch gate,
and a dispatched message still passes every check in send_message_impl.
A ComplianceError is never caught here (R-L6).

TENANCY (R-C4). The caller has ownership-checked `strategy` (the route with
`_owned_strategy`, the tools with `crm_service.owned_strategy`). Every read
and write below is scoped by `strategy.id`.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ComplianceError
from app.db.models import LeadBatch, Strategy, StrategyStatus, User

logger = logging.getLogger(__name__)

# ---- rate limit (shared by the route and both connector tools) -------------
#: One bucket per (account, strategy): a person with many client strategies
#: clicks each once a morning, and a loop on one strategy stops after
#: RATE_LIMIT_LEADS_SOURCE calls in the window -- the limit the Find-leads
#: button has, because this starts the same paid chain.
RATE_SCOPE = "pipeline_run"
RATE_SETTING = "RATE_LIMIT_LEADS_SOURCE"

# ---- result vocabulary: stable strings, callers match on them --------------
STARTED = "started"
IN_FLIGHT = "in_flight"
REFUSED = "refused"
QUEUED = "queued"
OFF = "off"
STEP_ERROR = "error"

BATCH_IN_FLIGHT = "batch_in_flight"
PLAN_LEAD_ROOM = "plan_lead_room"
NO_ICP = "no_icp"
OWNER_NOT_FOUND = "owner_not_found"
SPEND_REFUSED = "spend_guard_refused"

_SOURCING_TEXT = {
    BATCH_IN_FLIGHT: "A lead search for this strategy is already running.",
    PLAN_LEAD_ROOM: ("Your plan's lead limit for this strategy is reached, so no new "
                     "leads were searched for. Upgrade the plan or remove leads."),
    NO_ICP: ("This strategy has no lead-search criteria on record yet, so no search was "
             "started. Use Find leads once; Run Pipeline reuses those criteria."),
    OWNER_NOT_FOUND: "The account that owns this strategy was not found.",
}

#: How many of a strategy's most recent batches are read for criteria.
_ICP_LOOKBACK = 20


def rate_identity(user_id, strategy_id) -> str:
    """The rate-limit identity: one bucket per account per strategy."""
    return f"{user_id}:{strategy_id}"


def refusal(strategy: Strategy, what: str = "run-outbound") -> str | None:
    """Why this strategy may not be run at all (the callers' 409), or None.
    `what` is the caller's own name for the action, as its users see it."""
    from app.services.sequence_engine import CAMPAIGN_ACTIVE  # noqa: PLC0415

    if strategy.status is not StrategyStatus.VERIFIED:
        return (f"strategy status is '{strategy.status.value}' — "
                f"{what} requires a verified strategy")
    if strategy.campaign_state != CAMPAIGN_ACTIVE:
        return "campaign is paused — resume it before running the pipeline"
    return None


# --------------------------------------------------------------------------
# Step 1: sourcing
# --------------------------------------------------------------------------


def known_icp(db: Session, strategy_id: uuid.UUID) -> dict | None:
    """The lead-search criteria already on record for this strategy, or None.
    No model call: Autopilot's cached criteria first (what `update_icp`
    edits), then the strategy's most recent batch that carries any."""
    from app.services import autopilot  # noqa: PLC0415

    row = autopilot.row_for(db, strategy_id)
    if row is not None and isinstance(row.icp_json, dict) and row.icp_json:
        return dict(row.icp_json)
    recent = db.execute(
        select(LeadBatch.icp_criteria_json)
        .where(LeadBatch.strategy_id == strategy_id)
        .order_by(LeadBatch.created_at.desc())
        .limit(_ICP_LOOKBACK)
    ).scalars().all()
    for criteria in recent:
        if isinstance(criteria, dict) and criteria:
            return dict(criteria)
    return None


def _sourcing(status: str, reason: str | None = None, *, message: str | None = None,
              batch_id=None, requested: int | None = None) -> dict:
    return {"sourcing": status, "sourcing_reason": reason,
            "sourcing_message": message or _SOURCING_TEXT.get(reason or ""),
            "sourcing_batch_id": str(batch_id) if batch_id is not None else None,
            "sourcing_requested_leads": requested}


def _source(db: Session, strategy: Strategy) -> dict:
    """Start one discovery batch unless one is running or it is refused.
    Cheapest check first; nothing is created before the last one passes."""
    from app.api import spend_guard as spend_guard_api  # noqa: PLC0415
    from app.services import business_dataset, notifications  # noqa: PLC0415
    from app.workers import lead_tasks  # noqa: PLC0415

    running = lead_tasks.batch_in_flight(db, strategy.id)
    if running is not None:
        return _sourcing(IN_FLIGHT, BATCH_IN_FLIGHT, batch_id=running)
    room = lead_tasks.strategy_lead_room(db, strategy.id)
    if room is not None and room <= 0:
        # The chain enforces this per lead, but only AFTER the provider search
        # has been paid for; a full strategy is refused before anything starts.
        return _sourcing(REFUSED, PLAN_LEAD_ROOM)
    criteria = known_icp(db, strategy.id)
    if not criteria:
        # A batch with no criteria is an UNFILTERED provider search, and its
        # leads would be enrolled by the standing sequence. Refused instead.
        return _sourcing(REFUSED, NO_ICP)
    owner_id = notifications.owner_of_strategy(db, strategy)
    owner = db.get(User, owner_id) if owner_id is not None else None
    if owner is None:
        return _sourcing(REFUSED, OWNER_NOT_FOUND)
    requested = lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN
    try:
        # F07, as the Find-leads button and Autopilot: refused before a batch exists.
        forecast = spend_guard_api.guard_enrichment_run(db, owner, strategy, requested)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return _sourcing(REFUSED, str(detail.get("error") or SPEND_REFUSED),
                         message=str(detail.get("message")
                                     or "Lead sourcing was refused by your spend limits."))
    batch = lead_tasks.start_discovery_batch(
        db, strategy.id, icp_criteria=criteria,
        source_provider=business_dataset.choose_source(db, criteria))
    spend_guard_api.link(db, forecast, batch_id=batch.id)
    return _sourcing(STARTED, batch_id=batch.id, requested=batch.requested_leads)


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------


def _step(db: Session, name: str, strategy: Strategy, errors: list[str], fn, failed):
    """Run one step. A failure is logged with its traceback, recorded by NAME
    and answered with `failed`; the session is rolled back so the next step
    starts clean. A compliance refusal is never swallowed (R-L6)."""
    try:
        return fn()
    except ComplianceError:
        raise
    except Exception:  # noqa: BLE001 -- one step must not hide the others
        db.rollback()
        logger.exception("pipeline_run step_failed step=%s strategy=%s", name, strategy.id)
        errors.append(name)
        return failed


#: A person's words for the standing-enrolment reason codes that are stable
#: (app/services/standing_enrollment.py). Keyed by the STRING, not the
#: constant, and with a generic fallback: a reason added there must never
#: break this module, only read less well until it is listed.
_ENROLLMENT_TEXT = {
    "no_new_leads": "No verified lead is waiting to be enrolled.",
    "no_standing_sequence": "This strategy has no standing sequence.",
    "confirmation_missing": ("The standing sequence has no lawful-basis confirmation on "
                             "record; switch automatic enrolment off and on to confirm."),
    "confirmation_stale": ("The standing sequence's lawful-basis confirmation is for an "
                           "older text; switch automatic enrolment off and on to confirm."),
    "campaign_paused": "The campaign is paused.",
    "campaign_ended": "The standing sequence's campaign has ended.",
    "sequence_pending_approval": "The standing sequence is waiting for approval.",
    "sequence_paused": "The standing sequence is paused.",
    "sequence_completed": "The standing sequence is completed, so it takes no new leads.",
    "owner_not_found": _SOURCING_TEXT[OWNER_NOT_FOUND],
}


def _enrollment_text(outcome: dict | None) -> str | None:
    """Why enrolment enrolled nobody, in a person's words; None if it did."""
    if outcome is None:
        return ("This strategy has no standing sequence, so new leads are not enrolled "
                "automatically. Switch on automatic enrolment on one sequence.")
    if outcome.get("enrolled"):
        return None
    reason = str(outcome.get("reason") or "no_new_leads")
    code, _, tail = reason.partition(":")
    if code == "launch_refused":
        return "Enrolment was refused: " + str(outcome.get("detail") or tail).strip()
    return _ENROLLMENT_TEXT.get(code, f"Nobody was enrolled ({code.replace('_', ' ')}).")


def run(db: Session, strategy: Strategy, user: User, *, now: datetime | None = None,
        enqueue=None) -> dict:
    """Run the pipeline for ONE strategy and report every step.

    `strategy` is already ownership-checked and has passed `refusal`; `user`
    is who pressed the button (logged by id only). `now` and `enqueue` are
    the dispatch seams tests use. Never raises for a refused step."""
    from app.services import standing_enrollment  # noqa: PLC0415
    from app.workers import autopilot_tasks  # noqa: PLC0415
    from app.workers.outreach_tasks import dispatch_due_messages_impl  # noqa: PLC0415

    errors: list[str] = []
    strategy_id = strategy.id

    # 1. Sourcing -------------------------------------------------------------
    result: dict = {"strategy_id": str(strategy_id)}
    result.update(_step(db, "sourcing", strategy, errors, lambda: _source(db, strategy),
                        _sourcing(STEP_ERROR, STEP_ERROR,
                                  message="The lead search could not be started.")))

    # 2. Enrolment into the standing sequence ---------------------------------
    def _enroll() -> tuple[bool, dict | None]:
        if not standing_enrollment.has_standing_sequence(db, strategy_id):
            return False, None
        return True, standing_enrollment.enroll_new_leads(db, strategy, now=now)

    has_standing, enrollment = _step(db, "enrollment", strategy, errors, _enroll,
                                     (False, None))
    result["standing_sequence"] = has_standing
    result["enrollment"] = enrollment
    enrolled = int((enrollment or {}).get("enrolled") or 0)

    # 3. Autopilot: the true result -------------------------------------------
    queued = _step(db, "autopilot", strategy, errors,
                   lambda: bool(autopilot_tasks.enqueue_advance(db, strategy_id)), None)
    result["autopilot"] = STEP_ERROR if queued is None else (QUEUED if queued else OFF)
    result["advance_queued"] = bool(queued)      # the field older clients read

    # 4. Dispatch: this strategy's due messages only --------------------------
    dispatched = _step(
        db, "dispatch", strategy, errors,
        lambda: dispatch_due_messages_impl(db, now, enqueue, strategy_id=strategy_id), [])
    result["messages_dispatched_now"] = len(dispatched)

    # ---- the verdict ---------------------------------------------------------
    result["errors"] = errors
    result["ok"] = not errors
    did = []
    if result["sourcing"] == STARTED:
        did.append(f"a search for up to {result['sourcing_requested_leads']} new leads started")
    if enrolled:
        held = int(enrollment.get("held_back") or 0)
        did.append(f"{enrolled} lead(s) enrolled" + (f" ({held} held for a later run)"
                                                     if held else ""))
    if queued:
        did.append("Autopilot was nudged")
    if dispatched:
        did.append(f"{len(dispatched)} due message(s) handed to sending")
    nothing = not did
    why = []
    if result["sourcing"] != STARTED and result["sourcing_message"]:
        why.append(result["sourcing_message"])
    if not enrolled and "enrollment" not in errors:
        why.append(_enrollment_text(enrollment))
    result["nothing_happened"] = nothing
    result["nothing_happened_reason"] = " ".join(w for w in why if w) if nothing else None
    failed = ("Failed: " + ", ".join(errors) + ". ") if errors else ""
    if nothing:
        result["summary"] = (failed + "Nothing happened: "
                             + (result["nothing_happened_reason"] or "no message is due."))
    else:
        done = "; ".join(did)
        notes = " ".join(w for w in why if w)
        result["summary"] = (failed + done[0].upper() + done[1:] + "."
                             + (" " + notes if notes else ""))
    logger.info(
        "pipeline_run strategy=%s user=%s sourcing=%s reason=%s enrolled=%s autopilot=%s "
        "dispatched=%s errors=%s", strategy_id, getattr(user, "id", None),
        result["sourcing"], result["sourcing_reason"], enrolled, result["autopilot"],
        len(dispatched), ",".join(errors) or None)
    return result
