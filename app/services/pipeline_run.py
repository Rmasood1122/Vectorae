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
     size, the same criteria). Never a second while one runs: that pays
     providers twice (M-46), so the strategy row is locked from the in-flight
     check to the insert, and a strategy whose Autopilot is enabled is left
     to Autopilot, which sources its own batch. An in-flight batch that has
     not moved for a while is reported as stopped, with the action that
     clears it (`sourcing_action`); it is never failed by the click itself.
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

import contextlib
import contextvars
import logging
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ComplianceError
from app.db.models import LeadBatch, Strategy, StrategyStatus, User
from app.services import lead_target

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
#: `sourcing` when the caller asked for verified leads first and some are
#: waiting: no search was attempted, on purpose (not a refusal).
SKIPPED = "skipped"

BATCH_IN_FLIGHT = "batch_in_flight"
PLAN_LEAD_ROOM = "plan_lead_room"
NO_ICP = "no_icp"
OWNER_NOT_FOUND = "owner_not_found"
SPEND_REFUSED = "spend_guard_refused"
AUTOPILOT_SOURCES = "autopilot_sources"
PUBLISH_FAILED = "publish_failed"
FORECAST_NOT_LINKED = "forecast_not_linked"
#: Run Pipeline v2, only while `lead_target_multiplier_enabled` is on: this
#: month's lead target (times its multiplier) is already sourced.
LEAD_TARGET_MET = "lead_target_met"

#: Verified leads first, and some are waiting: no search, on purpose.
VERIFIED_WAITING = "verified_leads_waiting"

_SOURCING_TEXT = {
    BATCH_IN_FLIGHT: "A lead search for this strategy is already running.",
    AUTOPILOT_SOURCES: ("Autopilot does the lead search for this strategy, so Run Pipeline "
                        "did not start one of its own. Turn Autopilot off to search from "
                        "this button."),
    PUBLISH_FAILED: ("A lead search was created but could not be handed to the worker, so "
                     "it was marked failed: nothing was searched and nothing was spent. "
                     "Run the pipeline again."),
    FORECAST_NOT_LINKED: ("The lead search is running, but its spend forecast could not be "
                          "attached to it."),
    STEP_ERROR: "The lead search could not be started.",
    PLAN_LEAD_ROOM: ("Your plan's lead limit for this strategy is reached, so no new "
                     "leads were searched for. Upgrade the plan or remove leads."),
    NO_ICP: ("This strategy has no lead-search criteria on record yet, so no search was "
             "started. Use Find leads once; Run Pipeline reuses those criteria."),
    OWNER_NOT_FOUND: "The account that owns this strategy was not found.",
    LEAD_TARGET_MET: ("This month's lead target for this strategy is already sourced, so "
                      "no new lead search was started."),
    VERIFIED_WAITING: ("Verified leads in this strategy have not been contacted yet, so no "
                       "new lead search was started (verified leads first)."),
}

#: `sourcing_action`: what the person can do about the sourcing answer, as a
#: stable string a client can put a button on. One value today: the search
#: listed as running stopped and can be cleared
#: (POST /strategies/{id}/leads/search/clear-stalled,
#: app/services/lead_search_recovery.py). None when there is nothing to press.
ACTION_CLEAR_STALLED = "clear_stalled"

#: Page size of the newest-first walk over a strategy's batches for criteria.
#: NOT a limit on how far back the walk goes (see known_icp).
_ICP_PAGE = 50


def _now() -> datetime:
    """The service's ONE clock reading per run (tests pin this)."""
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def stalled_after() -> timedelta:
    """How long an in-flight batch may go without its row changing before a
    click REPORTS it as looking stuck.

    It is the recovery services' own heartbeat window (lead_batch_resume and
    lead_recovery: twice the hard step limit), reused on purpose: a batch
    older than this is exactly one the recovery routes stop treating as
    running, so "it stopped, clear it" is said when the clear will act.
    This is only a report. It is NOT a fourth "is this batch running?" rule
    (M-46 lists three and says not to merge them): `batch_in_flight` alone
    still decides whether a new batch may start, and nothing here fails or
    resets a batch. The one thing that does clear a stalled batch,
    lead_search_recovery.clear_stalled, asks `stalled_since` below, so what
    the click calls stuck and what the clear will act on are the same rows."""
    from app.services import lead_batch_resume  # noqa: PLC0415

    return lead_batch_resume._active_window()


def stalled_since(updated_at: datetime | None, created_at: datetime | None,
                  now: datetime) -> datetime | None:
    """When an in-flight batch last moved, if that is longer ago than
    `stalled_after()`; None for one that moved inside the window (it may be
    running) or has no timestamp at all. The ONE test of "stalled", shared by
    the click's report and by lead_search_recovery."""
    last_moved = _aware(updated_at or created_at)
    if last_moved is None or now - last_moved <= stalled_after():
        return None
    return last_moved


def stalled_message(started: datetime | None, last_moved: datetime) -> str:
    """The sentence for a search that stopped: what happened and the one thing
    to do about it. The owner can do it themselves (`ACTION_CLEAR_STALLED`)."""
    began = _aware(started) or last_moved
    return (f"The lead search that started on {began:%Y-%m-%d} stopped and never finished "
            f"(no progress since {last_moved:%Y-%m-%d %H:%M} UTC). Clear it to start a new "
            "one. Clearing deletes no lead.")


# --------------------------------------------------------------------------
# "A search is already running": the one refusal every paid batch start shares
# --------------------------------------------------------------------------

#: The 409 `detail.error` of a batch start refused because one is in flight
#: (the Find-leads route and the source_dataset_leads connector tool).
SEARCH_IN_FLIGHT_ERROR = "lead_search_in_flight"

SEARCH_RUNNING_TEXT = ("A lead search for this strategy is already running, so a second one "
                       "was not started: two searches at once pay for the same leads twice. "
                       "Wait for it to finish, then try again.")
CLEAR_STALLED_HINT = ('Open this strategy\'s Stuck leads card and press "Clear stuck '
                      'search", then try again.')


class SearchInFlight(Exception):
    """A lead batch of the strategy is in flight, so no new one may start.
    `message` is the sentence for the person; `stalled_since` is set (and
    `action` is ACTION_CLEAR_STALLED) when that batch stopped moving."""

    def __init__(self, batch_id, *, message: str, stalled_since: datetime | None = None):
        super().__init__(f"lead batch {batch_id} is in flight")
        self.batch_id = batch_id
        self.message = message
        self.stalled_since = stalled_since
        self.action = ACTION_CLEAR_STALLED if stalled_since is not None else None

    def detail(self) -> dict:
        """The 409 body, the same for every caller."""
        return {"error": SEARCH_IN_FLIGHT_ERROR, "message": self.message,
                "batch_id": str(self.batch_id), "action": self.action,
                "stalled_since": (self.stalled_since.isoformat()
                                  if self.stalled_since else None)}


def refuse_if_search_running(db: Session, strategy: Strategy, *, lock: bool = False,
                             now: datetime | None = None) -> None:
    """Raise SearchInFlight when `lead_tasks.batch_in_flight` finds a batch of
    this (already ownership-checked) strategy; otherwise return.

    `lock=True` first takes the strategy row lock the daily job, Run Pipeline
    and the clear take (standing_enrollment.lock_strategy). Call it that way
    IMMEDIATELY before adding the new batch row and commit straight after:
    the lock lives until that commit, so two callers cannot both read "none"
    and both pay the providers (M-46). `lock=False` is the cheap early
    refusal, before any model call or forecast is paid for.

    The rule lives here, not in a route, so the REST route and the connector
    tool cannot drift apart (M-93)."""
    from app.services import standing_enrollment  # noqa: PLC0415
    from app.workers import lead_tasks  # noqa: PLC0415

    if lock:
        standing_enrollment.lock_strategy(db, strategy.id)
    running = lead_tasks.batch_in_flight(db, strategy.id)
    if running is None:
        return
    now = _aware(now) if now is not None else _now()
    row = db.execute(
        select(LeadBatch.updated_at, LeadBatch.created_at)
        .where(LeadBatch.id == running, LeadBatch.strategy_id == strategy.id)
    ).first()
    last_moved = (stalled_since(row.updated_at, row.created_at, now)
                  if row is not None else None)
    if last_moved is None:
        raise SearchInFlight(running, message=SEARCH_RUNNING_TEXT)
    raise SearchInFlight(
        running, stalled_since=last_moved,
        message=f"{stalled_message(row.created_at, last_moved)} {CLEAR_STALLED_HINT}")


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
    No model call, in this order:
      1. Autopilot's cached criteria (what `update_icp` edits);
      2. the strategy's most recent batch that carries any -- however many
         newer batches carry none. Every daily batch made before the daily
         job passed criteria has none, so a fixed look-back (it was 20
         batches) read "no criteria" for a strategy sourced daily for three
         weeks, and the daily job then skipped it for ever (GAP-OUT-18);
      3. the ICP `ensure_pattern_key` stored on the strategy row at its first
         lead search (icp_extraction.stored_icp) -- canonical form, so
         lower-cased. Reached only when no batch carries criteria.
    "Carries any" is "would filter a search" (lead_tasks.has_search_criteria):
    NULL, `{}` and `{"titles": []}` do not."""
    from app.services import autopilot, icp_extraction  # noqa: PLC0415
    from app.workers.lead_tasks import has_search_criteria  # noqa: PLC0415

    row = autopilot.row_for(db, strategy_id)
    if row is not None and has_search_criteria(row.icp_json):
        return dict(row.icp_json)
    # SQL drops the rows that never had the column set; the emptiness rule
    # itself stays in ONE place (has_search_criteria) and is applied here,
    # because `{}`, JSON null and keys holding empty lists are not portable
    # to filter on across the JSON column's backends.
    offset = 0
    while True:
        page = db.execute(
            select(LeadBatch.icp_criteria_json)
            .where(LeadBatch.strategy_id == strategy_id,
                   LeadBatch.icp_criteria_json.isnot(None))
            .order_by(LeadBatch.created_at.desc(), LeadBatch.id)
            .limit(_ICP_PAGE).offset(offset)
        ).scalars().all()
        for criteria in page:
            if has_search_criteria(criteria):
                return dict(criteria)
        if len(page) < _ICP_PAGE:
            break
        offset += _ICP_PAGE
    stored = icp_extraction.stored_icp(db.get(Strategy, strategy_id))
    if has_search_criteria(stored):
        return dict(stored)
    return None


def _sourcing(status: str, reason: str | None = None, *, message: str | None = None,
              batch_id=None, requested: int | None = None,
              stalled_since: datetime | None = None, action: str | None = None) -> dict:
    return {"sourcing": status, "sourcing_reason": reason,
            "sourcing_message": message or _SOURCING_TEXT.get(reason or ""),
            "sourcing_batch_id": str(batch_id) if batch_id is not None else None,
            "sourcing_requested_leads": requested,
            "sourcing_stalled_since": stalled_since.isoformat() if stalled_since else None,
            "sourcing_action": action}


def _in_flight(db: Session, strategy: Strategy, batch_id, now: datetime) -> dict:
    """The answer for a strategy with a batch running -- and, when that batch
    has not moved for longer than `stalled_after()`, the truth that it stopped
    and the action that clears it (`sourcing_action`). The batch is not
    touched by the click: it may be mid-run (M-46), and failing it here would
    let a second one double-spend. Clearing is a person's decision, made on
    its own route with a preview first (lead_search_recovery)."""
    row = db.execute(
        select(LeadBatch.updated_at, LeadBatch.created_at)
        .where(LeadBatch.id == batch_id, LeadBatch.strategy_id == strategy.id)
    ).first()
    last_moved = (stalled_since(row.updated_at, row.created_at, now)
                  if row is not None else None)
    if last_moved is None:
        return _sourcing(IN_FLIGHT, BATCH_IN_FLIGHT, batch_id=batch_id)
    return _sourcing(
        IN_FLIGHT, BATCH_IN_FLIGHT, batch_id=batch_id, stalled_since=last_moved,
        action=ACTION_CLEAR_STALLED,
        message=stalled_message(row.created_at, last_moved))


def _source(db: Session, strategy: Strategy, errors: list[str], now: datetime,
            source_requested: str | None = None) -> dict:
    """The sourcing step: decide (`_decide_sourcing`), then END THE
    TRANSACTION.

    The decision takes a row lock on the strategy. A refusal returned with
    that lock still held -- through the enrolment step's launch gate and any
    model call, until whatever committed first -- and the worker's daily job
    for the strategy waited on it. Committed, not rolled back: nothing the
    session holds unflushed is lost. A started batch has committed already,
    so this is then a no-op; a raise is left to `_step`, which rolls back."""
    answer = _decide_sourcing(db, strategy, errors, now, source_requested)
    try:
        db.commit()                     # releases the strategy row lock
    except Exception:  # noqa: BLE001 -- the answer above is still true; release anyway
        db.rollback()
        logger.exception("pipeline_run sourcing_release_failed strategy=%s", strategy.id)
    return answer


def _decide_sourcing(db: Session, strategy: Strategy, errors: list[str],
                     now: datetime, source_requested: str | None = None) -> dict:
    """Start one discovery batch unless one is running or it is refused.
    Cheapest check first; nothing is created before the last one passes.

    A failure AFTER a batch row exists is answered here, with what is true
    about that row, and recorded in `errors`; anything raised earlier is left
    to `_step`, whose "could not be started" is then accurate.

    source_requested: only "hunter" changes anything -- it names the batch's
    email finder. Sourcing is dataset-only, so "apollo" and "dataset" are
    both accepted and both source from the dataset (reported, not fixed:
    docs/features/source-param-removal.md "Out of scope")."""
    from app.api import spend_guard as spend_guard_api  # noqa: PLC0415
    from app.services import (  # noqa: PLC0415
        business_dataset,
        notifications,
        standing_enrollment,
    )
    from app.workers import lead_tasks  # noqa: PLC0415

    # Row lock on the strategy BEFORE the in-flight check (as the daily job
    # takes it): a click racing another click, or the daily job, waits here.
    standing_enrollment.lock_strategy(db, strategy.id)
    running = lead_tasks.batch_in_flight(db, strategy.id)
    if running is not None:
        return _in_flight(db, strategy, running, now)
    if standing_enrollment.autopilot_is_on(db, strategy.id):
        # Autopilot's advance (queued by step 3 of this same click) sources
        # its own batch and never asks `batch_in_flight`, so starting one
        # here as well is two paid searches from one click.
        return _sourcing(REFUSED, AUTOPILOT_SOURCES)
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
    requested = lead_target.per_run(db)
    # Run Pipeline v2, "find 3x the lead target": while
    # lead_target_multiplier_enabled is OFF (the default) this is one flag
    # read and `requested` is untouched. On, for a strategy with a monthly
    # target, the run asks for the plan's `this_run`, so the forecast below
    # sees the real size; a plan that asks for nothing is refused here.
    multiplied = _multiplied_request(db, strategy, owner, criteria, now)
    if multiplied is not None:
        if multiplied <= 0:
            return _sourcing(REFUSED, LEAD_TARGET_MET)
        requested = multiplied
    try:
        # F07, as the Find-leads button and Autopilot: refused before a batch exists.
        forecast = spend_guard_api.guard_enrichment_run(db, owner, strategy, requested)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return _sourcing(REFUSED, str(detail.get("error") or SPEND_REFUSED),
                         message=str(detail.get("message")
                                     or "Lead sourcing was refused by your spend limits."))
    try:
        # Locks the strategy row again and re-asks `batch_in_flight` in the
        # same transaction as the insert: the forecast above may have
        # committed, which released the first lock.
        try:
            # `source_requested` is NOT passed: choose_source stopped reading it
            # when sourcing went dataset-only, and the dead parameter was
            # removed on 2026-12-12 (docs/features/source-param-removal.md).
            # It still reaches `email_finder_provider` below, which is the one
            # thing it decides.
            source_provider = business_dataset.choose_source(db, criteria)
        except ValueError as e:
            # choose_source raises ValueError when ICP criteria is not set
            logger.info("pipeline_run no_search_criteria strategy=%s", strategy.id)
            raise lead_tasks.NoSearchCriteria(
                f"no lead-search criteria for strategy {strategy.id}"
            ) from e
        batch = lead_tasks.start_discovery_batch(
            db, strategy.id, icp_criteria=criteria,
            source_provider=source_provider,
            email_finder_provider=source_requested if source_requested == "hunter" else None,
            requested_leads=requested)
    except lead_tasks.DiscoveryInFlight as exc:
        return _in_flight(db, strategy, exc.batch_id, now)
    except lead_tasks.NoSearchCriteria:
        return _sourcing(REFUSED, NO_ICP)
    except lead_tasks.DiscoveryPublishFailed as exc:
        # Logged with its traceback where it happened. The batch is FAILED,
        # so it blocks neither the next click nor the daily job.
        errors.append("sourcing")
        return _sourcing(STEP_ERROR, PUBLISH_FAILED, batch_id=exc.batch_id)
    batch_id, requested = batch.id, batch.requested_leads
    try:
        spend_guard_api.link(db, forecast, batch_id=batch_id)
    except Exception:  # noqa: BLE001 -- the batch IS running; say so, and say this failed
        db.rollback()
        logger.exception("pipeline_run forecast_link_failed strategy=%s batch=%s",
                         strategy.id, batch_id)
        errors.append("sourcing")
        return _sourcing(STARTED, FORECAST_NOT_LINKED, batch_id=batch_id,
                         requested=requested)
    return _sourcing(STARTED, batch_id=batch_id, requested=requested)


def _multiplied_request(db: Session, strategy: Strategy, owner: User, criteria,
                        now: datetime) -> int | None:
    """What `lead_target_multiplier.plan_for_run` asks for this click, or None
    to keep the number the click uses today.

    None whenever the 3x layer has nothing to say: its flag is off, monthly
    targets are off (the top-up is gated on that switch, so the two must
    agree), the strategy has no target, or the criteria name no source. A
    number -- 0 included -- only for a strategy with a target. Reads only and
    never raises: any failure keeps today's number."""
    from app.services import business_dataset, lead_target_multiplier  # noqa: PLC0415

    try:
        if not lead_target_multiplier.enabled(db) or not lead_target.enabled(db):
            return None
        try:
            source = business_dataset.choose_source(db, criteria)
        except ValueError:
            return None         # refused as NO_ICP a few lines below
        plan = lead_target_multiplier.plan_for_run(
            db, strategy, now=now, owner_user_id=owner.id, source=source,
            criteria=criteria)
        if plan.reason in (lead_target_multiplier.FLAG_OFF, lead_target_multiplier.NO_TARGET,
                           lead_target_multiplier.NOT_OWNER):
            return None
        logger.info("pipeline_run lead_target_multiplier strategy=%s this_run=%s "
                    "limited_by=%s reason=%s", strategy.id, plan.this_run,
                    plan.limited_by, plan.reason)
        return int(plan.this_run)
    except Exception as exc:  # noqa: BLE001 -- the multiplier never stops a click
        logger.error("pipeline_run lead_target_multiplier_failed strategy=%s error_type=%s",
                     strategy.id, type(exc).__name__)
        return None


def verified_waiting(db: Session, strategy: Strategy) -> int:
    """Verified leads of `strategy` that no sequence of it has enrolled and
    that enrolment could reach (standing_enrollment.unenrolled_verified_leads)."""
    from app.services import standing_enrollment  # noqa: PLC0415

    return len(standing_enrollment.unenrolled_verified_leads(db, strategy))


def _skip_for_waiting(waiting: int, has_standing: bool) -> dict:
    """The sourcing answer when verified leads are waiting to be contacted."""
    text = (f"{waiting} verified lead(s) in this strategy have not been contacted yet, so "
            "no new lead search was started (verified leads first).")
    if not has_standing:
        text += (" Automatic enrolment is off for this strategy: enrol them with Enroll "
                 "leads on the sequence, or switch automatic enrolment on.")
    return _sourcing(SKIPPED, VERIFIED_WAITING, message=text)


def _due_count(db: Session, strategy_id, now: datetime) -> int:
    """This strategy's SCHEDULED messages due at `now` -- the rows dispatch
    selects (same scope: outreach_tasks._strategy_scope). Read before the
    dispatch so the ones it holds back for the stagger can be counted."""
    from app.db.models import Lead, Message, MessageStatus  # noqa: PLC0415
    from app.workers import outreach_tasks  # noqa: PLC0415

    return int(db.execute(
        select(func.count(Message.id))
        .join(Lead, Lead.id == Message.lead_id)
        .where(Message.status == MessageStatus.SCHEDULED, Message.scheduled_at <= now,
               *outreach_tasks._strategy_scope(strategy_id))
    ).scalar_one() or 0)


def _duration(minutes: int) -> str:
    if minutes < 90:
        return f"{minutes} minutes"
    hours = minutes / 60
    if hours < 48:
        return f"{hours:.0f} hours" if hours >= 10 else f"{hours:.1f}".rstrip("0").rstrip(
            ".") + " hours"
    return f"{hours / 24:.0f} days"


def held_messages_text(held: int) -> str:
    """The sentence for first messages the dispatch left for a later round.

    An ESTIMATE from the held count and what one account gets out per round
    (outreach_tasks.first_touches_per_sweep -- the dispatch's own arithmetic),
    with its conditions said out loud. It used to promise "the rest follow at
    the next sending sweep (within about 30 minutes)", which is false for any
    backlog larger than one round: 396 held at the defaults is about 14
    rounds, seven hours."""
    from app.config import settings  # noqa: PLC0415
    from app.workers import outreach_tasks  # noqa: PLC0415

    lead_in = (f"{held} more first message(s) are due and were not handed over yet: first "
               "messages are spaced out rather than sent at once.")
    conditions = ("if sending stays approved and the mailboxes are within their daily "
                  "limits.")
    every = settings.beat_sweep_minutes
    per_round = outreach_tasks.first_touches_per_sweep()
    if not per_round:
        # Stagger off: nothing is held by spacing, so say only what is known.
        return f"{lead_in} They are tried again at the next sending round (every {every} " \
               f"minutes), {conditions}"
    rounds = -(-held // per_round)
    pace = (f"About {per_round} first message(s) per account go out in each sending round "
            f"(every {every} minutes)")
    if rounds <= 1:
        return (f"{lead_in} {pace}, so these should go out in the next round (in about "
                f"{every} minutes), {conditions}")
    return (f"{lead_in} {pace}, so these need about {rounds} more rounds (roughly "
            f"{_duration(rounds * every)}), {conditions}")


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


#: A person's words for each standing-enrolment reason
#: (app/services/standing_enrollment.py), keyed by the STRING. Every reason
#: that service can return has an entry here or in its own owner notices
#: (standing_enrollment.NOTICE, used for any code not listed) --
#: tests/test_pipeline_run.py reads the reasons out of that module's source
#: and fails when one has no sentence. The generic fallback stays, so a
#: reason added there can never break a run; it only fails that test.
_ENROLLMENT_TEXT = {
    "no_new_leads": "No verified lead is waiting to be enrolled.",
    "no_standing_sequence": "This strategy has no standing sequence.",
    "confirmation_missing": ("The standing sequence has no lawful-basis confirmation on "
                             "record; switch automatic enrolment off and on to confirm."),
    "confirmation_stale": ("The standing sequence's lawful-basis confirmation is for an "
                           "older text; switch automatic enrolment off and on to confirm."),
    "campaign_paused": "The campaign is paused. Resume it to enrol leads again.",
    "campaign_ended": "The standing sequence's campaign has ended.",
    "sequence_pending_approval": ("A launch of the standing sequence is waiting for a "
                                  "manager's approval, so nobody was enrolled."),
    "sequence_paused": "The standing sequence is paused.",
    "sequence_completed": "The standing sequence is completed, so it takes no new leads.",
    "owner_not_found": _SOURCING_TEXT[OWNER_NOT_FOUND],
    "auto_enroll_ended": ("Nobody new was enrolled: automatic enrolment reached its end "
                          "date. People already enrolled keep receiving their remaining "
                          "steps. Set a new end date to continue."),
    "autopilot_on": ("Nobody was enrolled by the standing sequence: Autopilot is on for "
                     "this strategy and enrols its leads itself. Turn Autopilot off to let "
                     "the standing sequence enrol them."),
    "channel_not_email": ("Nobody was enrolled: the standing sequence now has a step that "
                          "is not email, and automatic enrolment is email only for now. "
                          "Remove that step or switch automatic enrolment off."),
    "launch_refused": "Enrolment was refused by the launch checks.",
    "run_in_progress": ("Another enrolment run for this strategy is already in progress, "
                        "so this click enrolled nobody itself; that run is enrolling the "
                        "waiting leads."),
    "run_error": ("The enrolment run failed part-way and enrolled nobody. Run the pipeline "
                  "again. If it fails again, open the Doctor page to see what is blocking "
                  "this strategy, or enrol the waiting leads yourself with Enroll leads on "
                  "the sequence."),
}


def _enrollment_text(outcome: dict | None) -> str | None:
    """Why enrolment enrolled nobody, in a person's words; None if it did."""
    from app.services import standing_enrollment  # noqa: PLC0415

    if outcome is None:
        return ("This strategy has no standing sequence, so new leads are not enrolled "
                "automatically. Switch on automatic enrolment on one sequence.")
    if outcome.get("enrolled"):
        return None
    reason = str(outcome.get("reason") or "no_new_leads")
    code, _, tail = reason.partition(":")
    refused = str(outcome.get("detail") or tail).strip()
    if code == "launch_refused" and refused:
        return "Enrolment was refused: " + refused
    return (_ENROLLMENT_TEXT.get(code) or standing_enrollment.NOTICE.get(code)
            or f"Nobody was enrolled ({code.replace('_', ' ')}).")


# --------------------------------------------------------------------------
# Run Pipeline v2: the run record and the kickoff notice
# (docs/features/run-pipeline-v2-orchestrator.md, run-pipeline-v2-run-notice.md)
# --------------------------------------------------------------------------
#: The two switches that make a run leave a record. Both default to False;
#: while both are off `run` is `_run_steps` and nothing below is entered.
NOTICE_FLAG = "run_notice_enabled"
DIGEST_FLAG = "run_weekly_digest_enabled"

#: How this run was asked for (`pipeline_runs.trigger_source`). A context
#: variable rather than an argument of `run`, so the three entry points say
#: it without changing the call every caller and test already makes.
_TRIGGER: contextvars.ContextVar[str] = contextvars.ContextVar(
    "pipeline_run_trigger", default="manual")

#: What of a run's result is kept on its record: codes and counts only, never
#: a sentence (a sentence can quote a provider), a name or an address (R-S5).
_SUMMARY_KEYS = ("sourcing", "sourcing_reason", "sourcing_requested_leads", "autopilot",
                 "messages_dispatched_now", "messages_held_for_next_sweep",
                 "verified_waiting", "nothing_happened", "ok")


@contextlib.contextmanager
def triggered_by(trigger: str):
    """Name what asked for the run(s) started inside the block: one of
    `pipeline_stages.record.TRIGGERS`. Read only when a record is written."""
    token = _TRIGGER.set(trigger)
    try:
        yield
    finally:
        _TRIGGER.reset(token)


def _flag(db: Session, key: str) -> bool:
    """A v2 switch, read defensively: only a stored `true` is on (M-82)."""
    from app.services import system_settings  # noqa: PLC0415

    try:
        return system_settings.get(db, key) is True
    except Exception:  # noqa: BLE001 -- unreadable means off
        return False


def _record_summary(result: dict) -> dict:
    summary = {key: result.get(key) for key in _SUMMARY_KEYS}
    summary["enrolled"] = int((result.get("enrollment") or {}).get("enrolled") or 0)
    summary["errors"] = list(result.get("errors") or [])
    return summary


def _record_start(db: Session, strategy: Strategy, user: User, now: datetime | None):
    """The run's record, committed before any stage (M-110), or None when
    both switches are off or the record could not be written. Never raises:
    a run is never refused for want of its record."""
    if not (_flag(db, NOTICE_FLAG) or _flag(db, DIGEST_FLAG)):
        return None
    from app.services.pipeline_stages import record  # noqa: PLC0415

    try:
        return record.start(db, strategy.id, user, trigger=_TRIGGER.get(),
                            now=_aware(now) if now is not None else None)
    except Exception as exc:  # noqa: BLE001 -- the run goes on without a record
        db.rollback()
        logger.error("pipeline_run record_start_failed strategy=%s error_type=%s",
                     strategy.id, type(exc).__name__)
        return None


def _record_finish(db: Session, run_row, status: str, *, summary: dict | None = None,
                   error: str | None = None) -> None:
    """Close the record. Never raises."""
    from app.services.pipeline_stages import record  # noqa: PLC0415

    try:
        record.finish(db, run_row, status, summary=summary, error=error)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.error("pipeline_run record_finish_failed run=%s error_type=%s",
                     getattr(run_row, "id", None), type(exc).__name__)


def _kickoff(db: Session, strategy: Strategy, user: User, run_id, started_at, trigger: str,
             result: dict) -> None:
    """The kickoff mails for a recorded run: the owner and every manager, the
    owner alone when there is no manager (run_notice.send_kickoff). Each
    reader's slot is claimed in `pipeline_claims` under the run before their
    mail is handed over, so a repeat for the same run mails nobody twice.
    Never raises, and never changes the run's result."""
    try:
        if not _flag(db, NOTICE_FLAG):
            return
        from app.services import pipeline_claims, run_notice  # noqa: PLC0415

        claim, release = pipeline_claims.for_run(db)
        run_notice.send_kickoff(db, strategy, run_id=run_id, started_at=started_at,
                                started_by=user, trigger=trigger, result=result,
                                enabled=True, claim=claim, release=release)
    except Exception as exc:  # noqa: BLE001 -- a notice must never fail a run
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.error("pipeline_run kickoff_failed strategy=%s run=%s error_type=%s",
                     strategy.id, run_id, type(exc).__name__)


def run(db: Session, strategy: Strategy, user: User, *, now: datetime | None = None,
        enqueue=None, verified_leads_first: bool = False,
        source_requested: str | None = None) -> dict:
    """Run the pipeline for ONE strategy and report every step (`_run_steps`
    has the contract). The one entry point of the route, both connector tools
    and the daily schedule, so what follows cannot differ between them (M-93).

    RUN PIPELINE v2, OFF BY DEFAULT. While `run_notice_enabled` and
    `run_weekly_digest_enabled` are both off this is `_run_steps` and nothing
    else: no row, no commit, no key in the result. With either on, the run is
    recorded in `pipeline_runs` BEFORE any step (M-110), closed afterwards --
    `failed` when a step failed or the run raised -- and the result gains
    `run_id`. With `run_notice_enabled` on, the kickoff mails are then sent.
    A record or a mail that fails is logged and never fails the run."""
    run_row = _record_start(db, strategy, user, now)
    if run_row is None:
        return _run_steps(db, strategy, user, now=now, enqueue=enqueue,
                          verified_leads_first=verified_leads_first,
                          source_requested=source_requested)
    from app.services.pipeline_stages import record  # noqa: PLC0415

    run_id, started_at, trigger = run_row.id, run_row.started_at, run_row.trigger_source
    try:
        result = _run_steps(db, strategy, user, now=now, enqueue=enqueue,
                            verified_leads_first=verified_leads_first,
                            source_requested=source_requested)
    except BaseException as exc:
        # The raise is the caller's (a ComplianceError is never swallowed,
        # R-L6). The record says the run ended; the type only, never the text.
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        _record_finish(db, run_row, record.FAILED, error=f"raised: {type(exc).__name__}")
        raise
    result["run_id"] = str(run_id)
    errors = list(result.get("errors") or [])
    _record_finish(db, run_row, record.FAILED if errors else record.COMPLETED,
                   summary=_record_summary(result),
                   error=("steps failed: " + ", ".join(errors)) if errors else None)
    _kickoff(db, strategy, user, run_id, started_at, trigger, result)
    return result


def _run_steps(db: Session, strategy: Strategy, user: User, *, now: datetime | None = None,
               enqueue=None, verified_leads_first: bool = False,
               source_requested: str | None = None) -> dict:
    """Run the pipeline for ONE strategy and report every step.

    `strategy` is already ownership-checked and has passed `refusal`; `user`
    is who pressed the button (logged by id only). `now` is the ONE instant
    the whole run is judged at -- `_now()` when not given -- and is handed to
    the stalled-batch report, enrolment and dispatch alike; `enqueue` is the
    dispatch seam tests use. Never raises for a refused step.

    `verified_leads_first`: when the strategy still has verified leads no
    sequence has enrolled (`verified_waiting`), no lead search is started --
    sourcing answers `skipped` / `verified_leads_waiting` -- and the run goes
    on to enrol (standing sequence only) and dispatch. With none waiting,
    sourcing runs as usual.

    `source_requested`: requested lead source ("apollo", "hunter", "dataset", or
    None for auto-selection)."""
    from app.services import standing_enrollment  # noqa: PLC0415
    from app.workers import autopilot_tasks  # noqa: PLC0415
    from app.workers.outreach_tasks import dispatch_due_messages_impl  # noqa: PLC0415

    errors: list[str] = []
    strategy_id = strategy.id
    now = _aware(now) if now is not None else _now()

    # 1. Sourcing -------------------------------------------------------------
    # `_step`'s fallback is for a failure BEFORE any batch row exists; one
    # after it is answered by `_source` itself, with what is true of the row.
    result: dict = {"strategy_id": str(strategy_id),
                    "verified_leads_first": verified_leads_first, "verified_waiting": None}
    waiting = 0
    if verified_leads_first:
        # A failed count is reported and sourcing goes ahead as if none waited:
        # the option holds off a search, it never blocks the rest of the run.
        waiting = _step(db, "verified_waiting", strategy, errors,
                        lambda: verified_waiting(db, strategy), 0)
        result["verified_waiting"] = waiting
    if waiting:
        result.update(_skip_for_waiting(waiting, bool(_step(
            db, "enrollment", strategy, errors,
            lambda: standing_enrollment.has_standing_sequence(db, strategy_id), False))))
    else:
        result.update(_step(db, "sourcing", strategy, errors,
                            lambda: _source(db, strategy, errors, now, source_requested),
                            _sourcing(STEP_ERROR, STEP_ERROR)))

    # 2. Enrolment into the standing sequence ---------------------------------
    # Two steps under one name, so a run that RAISES still reports that the
    # strategy has a standing sequence: `standing_sequence: true`, `enrollment:
    # null` and "enrollment" in `errors` is "it has one and enrolling failed".
    # Nothing is said about how many were enrolled -- a run that fails
    # part-way has stored what it wrote on the sequence itself.
    has_standing = _step(
        db, "enrollment", strategy, errors,
        lambda: standing_enrollment.has_standing_sequence(db, strategy_id), False)
    enrollment = None
    if has_standing:
        enrollment = _step(
            db, "enrollment", strategy, errors,
            lambda: standing_enrollment.enroll_new_leads(db, strategy, now=now), None)
    result["standing_sequence"] = has_standing
    result["enrollment"] = enrollment
    enrolled = int((enrollment or {}).get("enrolled") or 0)

    # 3. Autopilot: the true result -------------------------------------------
    queued = _step(db, "autopilot", strategy, errors,
                   lambda: bool(autopilot_tasks.enqueue_advance(db, strategy_id)), None)
    result["autopilot"] = STEP_ERROR if queued is None else (QUEUED if queued else OFF)
    result["advance_queued"] = bool(queued)      # the field older clients read

    # 4. Dispatch: this strategy's due messages only --------------------------
    # First-touch messages are STAGGERED by the dispatch (send-stagger.md):
    # those that do not fit before the next sweep are left SCHEDULED for it.
    # Counted here, because "3 handed to sending" while 40 wait reads as a fault.
    def _dispatch() -> tuple[list, int]:
        due = _due_count(db, strategy_id, now)
        sent = dispatch_due_messages_impl(db, now, enqueue, strategy_id=strategy_id)
        return sent, max(due - len(sent), 0)

    dispatched, held_messages = _step(db, "dispatch", strategy, errors, _dispatch, ([], 0))
    result["messages_dispatched_now"] = len(dispatched)
    result["messages_held_for_next_sweep"] = held_messages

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
    # A clean start has no message; a start with a problem (reason set) does.
    if result["sourcing_message"] and (result["sourcing"] != STARTED
                                       or result["sourcing_reason"]):
        why.append(result["sourcing_message"])
    # A skip for waiting leads already says automatic enrolment is off.
    if (not enrolled and "enrollment" not in errors
            and not (result["sourcing"] == SKIPPED and enrollment is None)):
        why.append(_enrollment_text(enrollment))
    if held_messages:
        why.append(held_messages_text(held_messages))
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
        "dispatched=%s verified_waiting=%s errors=%s", strategy_id, getattr(user, "id", None),
        result["sourcing"], result["sourcing_reason"], enrolled, result["autopilot"],
        len(dispatched), result["verified_waiting"], ",".join(errors) or None)
    return result
