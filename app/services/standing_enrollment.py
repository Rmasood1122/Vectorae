"""Standing sequence: the verified leads of a strategy are enrolled into ONE
email sequence, with no per-batch click, until an end date.

Spec: docs/features/standing-sequence.md.

WHY THIS EXISTS
Nothing enrolled a lead the daily sourcing job or a manual batch produced:
`sequence_engine.enroll_leads` was reached only from Autopilot, the manual
`POST /sequences/{id}/enroll` and two connector tools, and the manual route
asks for a lawful-basis confirmation on every call. A person who built one
sequence had to press Enroll after every batch, for ever.

WHAT IT DOES
A sequence carries `auto_enroll` and `auto_enroll_ends_at`. A run of
`enroll_new_leads` enrols the strategy's VERIFIED leads that are in NO
sequence of that strategy -- ones verified before switch-on included -- into
the standing sequence, paced by the same caps Autopilot uses
(app/services/outreach_segment.py). Three callers: the lead chain's finalize
hook, the Run Pipeline service, and the hourly `sweep` below (beat entry
`standing-enrollment-sweep`), so it does not depend on a batch or a click.

ONE RUN PER STRATEGY AT A TIME. `sequence_engine.enroll_leads` commits once
PER LEAD, so a run is many transactions and a row lock cannot cover it. A run
therefore holds a PostgreSQL advisory lock keyed on the strategy for its whole
duration (`_run_lock`); a second run does not wait, it returns
`run_in_progress`. What a run reports, activates and audits is counted from
the rows THIS run wrote, never from a return value or an exception.

"FOR A MONTH" BOUNDS ENROLMENT ONLY. Switching on sets `auto_enroll_ends_at`
to now + N days (DEFAULT_DAYS = 30). After it nobody new is enrolled
(`auto_enroll_ended`) and the sequence is NOT completed, so people already
enrolled receive their remaining steps. `campaign_ends_at` is a different,
untouched control that stops the whole sequence.

IT DOES NOT STOP SILENTLY. Every run writes its outcome to the sequence
(`auto_enroll_last_*`), and a refusal a person must act on is sent to the
account owner by email and push -- once per distinct reason, not per run, and
marked as told only AFTER a delivery succeeded. The notice is a fixed
sentence per reason: never a lead, never free text typed by a user.

LEGAL GUARD -- the confirmation is given ONCE and STORED, never skipped.
Switching auto_enroll on needs `confirmed=True` plus the CURRENT text version
(the Autopilot opt-in mechanism, app/services/autopilot.py set_opt_in): who,
when, the version and the exact text are written to the sequence row and to
compliance_audit_log + security_audit_events in the same commit. The manual
launch text (launch_consent.TEXT) cannot be reused -- it says "I have read
the list of leads", and a standing sequence enrols people nobody has read
yet -- so this module has its own text. `enroll_new_leads` refuses unless the
stored version equals VERSION: bump VERSION when TEXT changes and every
standing sequence stops enrolling until a person confirms again, exactly as
Autopilot pauses. A run that attempts anyone commits a "run started" audit
row BEFORE the first enrolment and a "run finished" row after the last, so a
crash in between leaves a record of what was about to be sent.

EMAIL ONLY, AND NEVER BESIDE AUTOPILOT. Autopilot checks a WhatsApp opt-in
and phone consent before it assigns a lead to those channels; this path does
not, so a sequence with any non-email step cannot be a standing one. A
strategy with Autopilot enabled cannot have one either: both enrol "verified
and in no sequence", and two enrolers on one pool is how a lead gets two
first touches.

NOTHING ON THE SEND PATH CHANGES (R-L1). Enrolment goes through
`sequence_engine.enroll_leads` (suppression, exclusions, audience, address,
SequenceStopped) after `autopilot.launch_gate` -- the same refusals a person
pressing Launch meets (verified phone, verified strategy, active campaign,
campaign window, deliverability preflight, plan, pre-send review). Every
message it schedules still passes every send-time check, daily send approval
included.

TENANCY (R-C4). Every query here is scoped by `strategy.id`; the caller has
already ownership-checked the strategy (a route) or took it from the batch
being finalized (the worker). The owner a notification or audit row goes to
is resolved from the strategy itself (notifications.owner_of_strategy).
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import event, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import (
    AutopilotLaunch,
    ChannelType,
    ComplianceAuditLog,
    Lead,
    Message,
    Sequence,
    SequenceEnrollment,
    SequenceStatus,
    Strategy,
    User,
)

logger = logging.getLogger(__name__)

#: Bump the VERSION whenever the TEXT changes. The version and the exact text
#: a person confirmed are stored on the sequence; a stored version that is not
#: this one enrols nothing (reason `confirmation_stale`).
#:
#: NOT REVIEWED BY A LAWYER. Every sentence is held to what the code does
#: (tests/test_standing_enrollment.py TestTheConfirmationSaysWhatTheCodeDoes):
#: email only; the backlog of already-verified leads as well as later ones;
#: paced and reachability-filtered, so "not every lead" and "not straight
#: away"; bounded by the stored end date; and switching off stops NEW
#: enrolments only.
VERSION = "standing-lawful-basis-2026-12-03-v2"
TEXT = (
    "I confirm that I have a lawful basis to contact by email (CAN-SPAM, GDPR, CASL, "
    "PDPA as they apply) the people Vectorae finds and verifies for this strategy. "
    "That includes people already verified for this strategy who are not yet in any of "
    "its sequences, and people found after today. I have not reviewed these people one "
    "by one. Until the automatic-enrolment end date recorded with this confirmation and "
    "shown on this sequence, Vectorae enrols verified leads of this strategy into this "
    "sequence automatically, a limited number at a time and only those it can reach, so "
    "not every lead is enrolled and not straight away, and real emails are sent to them "
    "from my connected accounts. Switching automatic enrolment off, or reaching its end "
    "date, stops new enrolments only: people already enrolled keep receiving the "
    "remaining steps of this sequence unless I remove them or pause the campaign."
)

#: "For a month": how long auto-enrol runs when the person names no duration.
DEFAULT_DAYS = 30
MAX_DAYS = 365

AUDIT_CHANNEL = "standing_enrollment"
AUDIT_ON = "standing_enrollment_on"
AUDIT_OFF = "standing_enrollment_off"
SECURITY_ON = "sequence.auto_enroll_on"
SECURITY_OFF = "sequence.auto_enroll_off"
#: A run that attempts at least one lead writes TWO compliance rows linked by
#: `checks_json["run_id"]` (the table is append-only, so the first row is never
#: updated): STARTED is committed before the first enrolment, FINISHED after
#: the last with the count this run actually wrote. A STARTED row with no
#: FINISHED row is a run that died in between. compliance_audit_log.decision
#: is String(30): both names fit, the longer "standing_enrollment_run_*" would
#: not on PostgreSQL.
AUDIT_RUN_STARTED = "standing_run_started"
AUDIT_RUN_FINISHED = "standing_run_finished"
AUDIT_RUN = AUDIT_RUN_FINISHED
SECURITY_RUN = "sequence.auto_enroll_run"
#: event_bus.EVENTS key the owner is told with (push / Slack), beside an email.
NOTIFY_EVENT = "campaign_paused"

#: Why a run enrolled nothing. Stable strings: callers and logs match on them.
NO_STANDING_SEQUENCE = "no_standing_sequence"
NO_NEW_LEADS = "no_new_leads"
CONFIRMATION_MISSING = "confirmation_missing"
CONFIRMATION_STALE = "confirmation_stale"
CAMPAIGN_PAUSED = "campaign_paused"
CAMPAIGN_ENDED = "campaign_ended"
PENDING_APPROVAL = "sequence_pending_approval"
OWNER_NOT_FOUND = "owner_not_found"
LAUNCH_REFUSED = "launch_refused"
AUTO_ENROLL_ENDED = "auto_enroll_ended"
AUTOPILOT_ON = "autopilot_on"
CHANNEL_NOT_EMAIL = "channel_not_email"
#: Another run for the same strategy holds the run lock. Not a refusal: that
#: run is doing the work, and this one read and wrote nothing.
RUN_IN_PROGRESS = "run_in_progress"
#: enroll_leads raised something unexpected and nobody was enrolled. The
#: exception is re-raised to the caller after the run has been recorded.
RUN_ERROR = "run_error"

#: Reasons that are not a stop a person can act on: nobody is told about these.
_QUIET_REASONS = frozenset({NO_STANDING_SEQUENCE, NO_NEW_LEADS, OWNER_NOT_FOUND,
                            RUN_IN_PROGRESS, RUN_ERROR})

#: What the owner reads, by reason (the part before any ":"). No lead data.
_NOTICE = {
    CONFIRMATION_MISSING: "No lawful-basis confirmation is stored for it. Switch automatic "
                          "enrolment off and on again to confirm.",
    CONFIRMATION_STALE: "The confirmation text has changed since you confirmed it. Switch "
                        "automatic enrolment off and on again to confirm the current text.",
    "sequence_paused": "The sequence is paused.",
    "sequence_completed": "The sequence is completed, so it takes no new leads.",
    PENDING_APPROVAL: "A launch of this sequence is waiting for a manager's approval.",
    CAMPAIGN_PAUSED: "The strategy's campaign is paused. Resume it to enrol leads again.",
    CAMPAIGN_ENDED: "The sequence's campaign duration has ended.",
    AUTO_ENROLL_ENDED: "Automatic enrolment reached its end date. People already enrolled "
                       "keep receiving their remaining steps; nobody new is enrolled. "
                       "Set a new end date to continue.",
    AUTOPILOT_ON: "Autopilot is on for this strategy and enrols its leads itself. Turn "
                  "Autopilot off to let this sequence enrol them.",
    CHANNEL_NOT_EMAIL: "The sequence now has a step that is not email. Automatic "
                       "enrolment is email only for now.",
}

#: The launch gate's refusal is free text (it can quote a pause reason a user
#: typed, a domain, a plan name), so it is NEVER put in a notification. The
#: owner reads one of these fixed sentences, chosen by category; the gate's
#: own words stay in the stored outcome and the API (`detail`).
LAUNCH_PHONE = "phone_not_verified"
LAUNCH_REVIEW = "review_blocked"
LAUNCH_OTHER = "other"
_LAUNCH_NOTICE = {
    LAUNCH_PHONE: "Your phone number is not verified. Verify it so outreach can start.",
    LAUNCH_REVIEW: "The pre-send review blocked this sequence's content. Open the "
                   "sequence review to see why.",
    LAUNCH_OTHER: "The launch checks refused it. Open the sequence in Vectorae to read "
                  "the reason.",
}
_DEFAULT_NOTICE = "It cannot enrol leads right now."


class StandingEnrollmentError(ValueError):
    """Switching auto-enrol on was refused; nothing was changed."""


class ConfirmationRequired(StandingEnrollmentError):
    """The lawful-basis confirmation is missing or for an old text."""


class StandingSequenceExists(StandingEnrollmentError):
    """The strategy already has a standing sequence on this channel."""

    def __init__(self, existing: Sequence) -> None:
        self.sequence_id = existing.id
        super().__init__(
            f"This strategy already enrols new {existing.channel.value} leads into "
            f"“{existing.name}”. Switch automatic enrolment off there first: a strategy "
            "has one standing sequence per channel.")


class StandingUnavailable(StandingEnrollmentError):
    """This sequence can never be a standing one (win-back, or stopped)."""


class EmailOnly(StandingEnrollmentError):
    """The sequence, or one of its steps, is not on the email channel."""

    def __init__(self) -> None:
        super().__init__(
            "Automatic enrolment is available on email sequences only for now: this "
            "sequence, or one of its steps, uses another channel.")


class AutopilotIsOn(StandingEnrollmentError):
    """The strategy has Autopilot enabled; two enrolers on one pool is refused."""

    def __init__(self) -> None:
        super().__init__(
            "Autopilot is on for this strategy and already enrols its leads. Turn "
            "Autopilot off first, then switch automatic enrolment on.")


class DurationInvalid(StandingEnrollmentError):
    """auto_enroll_days outside 1..MAX_DAYS."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def lawful_basis() -> dict:
    """The confirmation text a person must accept to switch auto-enrol on."""
    return {"version": VERSION, "text": TEXT, "default_days": DEFAULT_DAYS,
            "max_days": MAX_DAYS}


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------


def _standing_sequences(db: Session, strategy_id, *, fresh: bool = False) -> list[Sequence]:
    """The strategy's auto_enroll sequences, oldest first (a stable order).

    `fresh` overwrites rows this session already holds with what the database
    says now (the sessions here do not expire on commit): a run asks for it
    after taking the run lock, so its checks read today's row."""
    query = (select(Sequence)
             .where(Sequence.strategy_id == strategy_id, Sequence.auto_enroll.is_(True))
             .order_by(Sequence.created_at, Sequence.id))
    if fresh:
        query = query.execution_options(populate_existing=True)
    return list(db.execute(query).scalars().all())


def has_standing_sequence(db: Session, strategy_id) -> bool:
    """Does this strategy have a sequence with auto-enrol switched on?

    True even when that sequence could not enrol right now (stopped, stale
    confirmation): `enroll_new_leads` reports why."""
    return db.execute(
        select(Sequence.id)
        .where(Sequence.strategy_id == strategy_id, Sequence.auto_enroll.is_(True))
        .limit(1)
    ).first() is not None


def confirmation_problem(sequence: Sequence) -> str | None:
    """Why the stored confirmation does not cover an enrolment today, or None."""
    if (sequence.auto_enroll_confirmed_at is None
            or not sequence.auto_enroll_text_version
            or not sequence.auto_enroll_confirmed_text):
        return CONFIRMATION_MISSING
    if sequence.auto_enroll_text_version != VERSION:
        return CONFIRMATION_STALE
    return None


def autopilot_is_on(db: Session, strategy_id) -> bool:
    """Is Autopilot ENABLED for this strategy (autopilot_launches.enabled)?"""
    return db.execute(
        select(AutopilotLaunch.id)
        .where(AutopilotLaunch.strategy_id == strategy_id,
               AutopilotLaunch.enabled.is_(True))
        .limit(1)
    ).first() is not None


def _email_only(sequence_channel, step_channels) -> bool:
    """True when the sequence and every step are on email. A step channel of
    None means "the sequence's channel" (SequenceStep.effective_channel)."""
    return all((channel or sequence_channel) is ChannelType.EMAIL
               for channel in [sequence_channel, *step_channels])


def _sequence_is_email_only(sequence: Sequence) -> bool:
    return _email_only(sequence.channel, [step.channel for step in sequence.steps])


# --------------------------------------------------------------------------
# Switching it on / off (audited)
# --------------------------------------------------------------------------


def check_switch_on(db: Session, *, strategy_id, channel, audience: str | None,
                    confirmed: bool | None, text_version: str | None,
                    sequence: Sequence | None = None, step_channels=None,
                    days: int | None = None) -> None:
    """Raise StandingEnrollmentError when auto-enrol may not be switched on.

    Takes the facts rather than a row so sequence CREATION can ask before
    anything is created. `sequence` is the existing row when there is one (it
    is not its own conflict). `step_channels` are the steps' channels (None =
    the sequence's); read from `sequence` when not given."""
    from app.services import local_business  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    if audience == local_business.AUDIENCE_CUSTOMERS:
        # R-L4: win-back is consent-only and enrols imported customers, never
        # sourced leads; there is nothing for a standing sequence to do.
        raise StandingUnavailable(
            "Automatic enrolment is not available on a customer (win-back) sequence.")
    if sequence is not None and engine.sequence_is_stopped(sequence):
        raise StandingUnavailable(
            f"This sequence is {sequence.status.value}; it cannot take new leads.")
    if step_channels is None:
        step_channels = [step.channel for step in sequence.steps] if sequence else []
    if not _email_only(channel, list(step_channels)):
        raise EmailOnly()
    if days is not None and not (isinstance(days, int) and not isinstance(days, bool)
                                 and 1 <= days <= MAX_DAYS):
        raise DurationInvalid(f"auto_enroll_days must be between 1 and {MAX_DAYS}.")
    if autopilot_is_on(db, strategy_id):
        raise AutopilotIsOn()
    if confirmed is not True or text_version != VERSION:
        raise ConfirmationRequired(
            "Switching on automatic enrolment needs your confirmation that you have a "
            "lawful basis to contact the leads it will enrol: send "
            f"auto_enroll_confirmed=true and auto_enroll_text_version=\"{VERSION}\" "
            "(the text is at GET /launch/standing-lawful-basis).")
    for other in _standing_sequences(db, strategy_id):
        if other.channel == channel and (sequence is None or other.id != sequence.id):
            raise StandingSequenceExists(other)


def set_auto_enroll(db: Session, sequence: Sequence, *, enabled: bool,
                    confirmed: bool | None = None, text_version: str | None = None,
                    days: int | None = None, actor_id, owner_id, request=None,
                    now: datetime | None = None) -> Sequence:
    """Switch auto-enrol on or off for `sequence` (already ownership-checked).

    On: checks and STORES the confirmation, and sets `auto_enroll_ends_at` to
    now + `days` (DEFAULT_DAYS when None). Calling it again on a sequence that
    is already on is how the end date is changed: it needs the confirmation
    again and restarts the period from now. Off: keeps the stored confirmation
    and end date as the record of what was confirmed; it stops NEW enrolments
    only -- nobody already enrolled is touched. Both are written to
    compliance_audit_log (kept on erasure) and security_audit_events in the
    same commit. Raises StandingEnrollmentError,
    having changed nothing."""
    from app.services import security_audit  # noqa: PLC0415

    now = _aware(now or _now())
    if enabled:
        check_switch_on(db, strategy_id=sequence.strategy_id, channel=sequence.channel,
                        audience=sequence.audience, confirmed=confirmed,
                        text_version=text_version, sequence=sequence, days=days)
    was = bool(sequence.auto_enroll)
    sequence.auto_enroll = bool(enabled)
    checks = {"sequence_id": str(sequence.id), "strategy_id": str(sequence.strategy_id),
              "actor_user_id": str(actor_id), "at": now.isoformat(), "was_enabled": was}
    if enabled:
        sequence.auto_enroll_confirmed_by_user_id = actor_id
        sequence.auto_enroll_confirmed_at = now
        sequence.auto_enroll_text_version = VERSION
        sequence.auto_enroll_confirmed_text = TEXT
        sequence.auto_enroll_ends_at = now + timedelta(days=days or DEFAULT_DAYS)
        # A fresh confirmation is a fresh start: tell the owner again if it stops.
        sequence.auto_enroll_notified_json = None
        checks.update({"text_version": VERSION, "text": TEXT,
                       "auto_enroll_days": days or DEFAULT_DAYS,
                       "auto_enroll_ends_at": sequence.auto_enroll_ends_at.isoformat()})
    db.add(ComplianceAuditLog(
        user_id=owner_id, lead_id=None, message_id=None, channel=AUDIT_CHANNEL,
        region=None, regime=None, decision=AUDIT_ON if enabled else AUDIT_OFF,
        checks_json=checks))
    security_audit.record(
        db, action=SECURITY_ON if enabled else SECURITY_OFF, request=request,
        user_id=actor_id, owner_user_id=owner_id, target_type="sequence",
        target_id=sequence.id, details={"text_version": VERSION} if enabled else None)
    db.commit()
    db.refresh(sequence)
    return sequence


# --------------------------------------------------------------------------
# Enrolling
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Candidate:
    """The columns of one lead that the reachability checks and the segment
    caps read. Whole leads carry their enrichment (30 KB each), and this list
    has no limit."""

    id: uuid.UUID
    email: str | None
    phone: str | None
    linkedin_url: str | None
    company: str | None
    fpta_overall: float | None
    ai_booking_likelihood: float | None
    company_domain: str | None
    source: str | None
    full_name: str | None

    @property
    def enrichment_json(self) -> dict:
        """The one key of it the exclusion check reads."""
        return {"company_domain": self.company_domain}


def _candidates(db: Session, strategy: Strategy) -> list[Candidate]:
    """The strategy's VERIFIED prospect leads in NO sequence of the strategy,
    oldest first -- the order outreach_segment keeps, so a lead held back
    today is ahead of tomorrow's arrivals."""
    from app.services import local_business  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    enrolled = (select(SequenceEnrollment.lead_id)
                .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
                .where(Sequence.strategy_id == strategy.id))
    return [Candidate(*row) for row in db.execute(
        select(Lead.id, Lead.email, Lead.phone, Lead.linkedin_url, Lead.company,
               Lead.fpta_overall, Lead.ai_booking_likelihood,
               Lead.enrichment_json["company_domain"].as_string(),
               Lead.source, Lead.full_name)
        .where(Lead.strategy_id == strategy.id,
               Lead.status.in_(tuple(engine.ENROLLABLE_STATUSES)),
               Lead.source != local_business.CUSTOMER_SOURCE,
               Lead.id.not_in(enrolled))
        .order_by(Lead.created_at, Lead.id)
    ).all()]


def unenrolled_verified_leads(db: Session, strategy: Strategy) -> list[Candidate]:
    """The strategy's verified leads in no sequence of the strategy, minus
    those enrolment would never reach (no email, not fit for a first email,
    suppressed, excluded, left the company). Read by Run Pipeline's "verified leads first" option
    (pipeline_run.verified_waiting): a lead that can never be enrolled must
    not count as waiting, or it would hold off every new lead search."""
    from app.services import autopilot, guardrails, lead_hygiene  # noqa: PLC0415

    guard_owner = guardrails.active_owner(db, strategy.id)
    leads = _candidates(db, strategy)
    unfit = lead_hygiene.unfit_ids(db, leads)
    return [lead for lead in leads
            if lead.email and lead.id not in unfit
            and autopilot._unreachable_reason(db, lead, strategy, guard_owner) is None]


def _reachable(db: Session, strategy: Strategy, sequence: Sequence,
               leads: list[Candidate]) -> list[Candidate]:
    """`leads` minus those enrolment would skip anyway (no address for the
    first step, suppressed, excluded, left the company).

    Asked BEFORE the caps with Autopilot's own predicates: a lead that takes
    a capped place and is then skipped by `enroll_leads` stays un-enrolled,
    would be chosen again on every run, and would starve everyone behind it.
    Filtering is not enrolling -- `enroll_leads` re-checks each of them."""
    from app.services import autopilot, guardrails, lead_hygiene  # noqa: PLC0415

    steps = sorted(sequence.steps, key=lambda s: s.step_no)
    first = steps[0].effective_channel(sequence) if steps else sequence.channel
    if first is ChannelType.LINKEDIN:
        def has_address(lead: Candidate) -> bool:
            return bool(lead.linkedin_url)
    elif first in (ChannelType.WHATSAPP, ChannelType.PHONE):
        def has_address(lead: Candidate) -> bool:
            return bool(lead.phone)
    else:
        unfit = lead_hygiene.unfit_ids(db, leads)

        def has_address(lead: Candidate) -> bool:
            return bool(lead.email) and lead.id not in unfit
    guard_owner = guardrails.active_owner(db, strategy.id)
    return [lead for lead in leads
            if has_address(lead)
            and autopilot._unreachable_reason(db, lead, strategy, guard_owner) is None]


def _refusal(db: Session, strategy: Strategy, sequence: Sequence,
             owner: User | None, now: datetime) -> tuple[str | None, str | None]:
    """(reason, detail): why `sequence` may not take leads right now, or
    (None, None). Cheap, stable reasons first; the full launch gate last.
    `detail` is the launch gate's own refusal, whole."""
    from app.services import autopilot  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    if engine.sequence_is_stopped(sequence):
        return f"sequence_{sequence.status.value}", None
    if sequence.status is SequenceStatus.PENDING_APPROVAL:
        # An SDR's launch is waiting for a manager; that decision is not ours.
        return PENDING_APPROVAL, None
    ends_at = _aware(sequence.campaign_ends_at)
    if ends_at is not None and ends_at <= now:
        # The hourly end_expired_campaigns sweep has not marked it yet.
        return CAMPAIGN_ENDED, None
    problem = confirmation_problem(sequence)
    if problem:
        return problem, None
    enrol_until = _aware(sequence.auto_enroll_ends_at)
    if enrol_until is None or enrol_until <= now:
        # "For a month". No end date (a hand-edited row) is not "for ever".
        # The sequence is NOT stopped by this: enrolled people keep their steps.
        return AUTO_ENROLL_ENDED, None
    if not _sequence_is_email_only(sequence):
        return CHANNEL_NOT_EMAIL, None          # a step appended after switch-on
    if autopilot_is_on(db, strategy.id):
        return AUTOPILOT_ON, None
    if strategy.campaign_state != engine.CAMPAIGN_ACTIVE:
        return CAMPAIGN_PAUSED, None
    if owner is None:
        return OWNER_NOT_FOUND, None
    refused = autopilot.launch_gate(db, strategy, sequence, owner)
    if refused:
        return f"{LAUNCH_REFUSED}: {refused}", str(refused)
    return None, None


def _lock_statement(strategy_id):
    return select(Strategy.id).where(Strategy.id == strategy_id).with_for_update()


def _lock_strategy(db: Session, strategy_id) -> None:
    """Row lock on the strategy, held until the CURRENT TRANSACTION ends.

    NOT what serialises an enrolment run -- `enroll_leads` commits per lead,
    which would release this after the first one; `_run_lock` does that. Kept
    for callers whose check-and-insert is one transaction
    (lead_tasks.start_discovery_batch, pipeline_run). SQLite ignores FOR
    UPDATE."""
    db.execute(_lock_statement(strategy_id))


#: Public names, no behaviour of their own. `lock_strategy`:
#: lead_tasks.start_discovery_batch and pipeline_run take the same row lock so
#: "is a batch in flight?" and the insert cannot be raced. `NOTICE`: the
#: owner-facing sentence per reason, reused by pipeline_run's summary.
lock_strategy = _lock_strategy
NOTICE = _NOTICE


# --------------------------------------------------------------------------
# One run per strategy at a time
# --------------------------------------------------------------------------

_LOCK_NAMESPACE = "vectorae.standing_enrollment"

#: The non-PostgreSQL fallback (the SQLite test suite, one process): strategy
#: lock keys with a run in flight.
_LOCAL_RUNS: set[int] = set()
_LOCAL_GUARD = threading.Lock()


def _lock_key(strategy_id) -> int:
    """A stable signed 64-bit key for `strategy_id` (advisory locks take a
    bigint). sha256, not hash(): Python salts hash() per process, and the API
    and the worker must compute the same key."""
    digest = hashlib.sha256(f"{_LOCK_NAMESPACE}:{strategy_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _try_lock_statement(key: int):
    """Take the advisory lock if it is free; never waits. True when taken."""
    return select(func.pg_try_advisory_xact_lock(key))


@contextlib.contextmanager
def _run_lock(db: Session, strategy_id):
    """Yield True when this caller now holds the strategy's run lock, False
    when another run holds it (the caller must then do nothing). Never waits.

    PostgreSQL: an advisory lock taken on a connection of its OWN, inside a
    transaction that stays open until the run is over. Why not the session's
    connection, and why transaction-level:

      * `db` cannot hold it. SessionLocal (app/db/base.py) is a plain
        sessionmaker over a pooled engine, so every `commit()` hands the
        connection back to the pool and the next statement may be given a
        different one -- and `enroll_leads` commits once per lead. A lock
        "on the session's connection" would be on whichever connection the
        first statement happened to get.
      * production's DATABASE_URL is Neon's POOLED endpoint (render.yaml,
        PgBouncer): there even one client connection is moved between server
        connections at every transaction end, so a session-level advisory
        lock (pg_advisory_lock / pg_advisory_unlock) can be taken on one
        backend and "released" on another, and leak. A transaction that stays
        open pins one backend, and pg_try_advisory_xact_lock is released by
        the server when that transaction ends -- on close, on rollback, and
        when the process or the connection dies. There is no unlock to
        forget.

    The lock connection runs no other statement, so the session's commits do
    not touch it. Cost: one extra pooled connection per run. If that
    connection is lost mid-run the lock is released early; the unique
    constraint on (sequence, lead) and the run's own count still hold.

    Anything else (SQLite in tests): an in-process set, same contract."""
    key = _lock_key(strategy_id)
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    if engine.dialect.name != "postgresql":
        with _LOCAL_GUARD:
            held = key not in _LOCAL_RUNS
            if held:
                _LOCAL_RUNS.add(key)
        try:
            yield held
        finally:
            if held:
                with _LOCAL_GUARD:
                    _LOCAL_RUNS.discard(key)
        return
    connection = engine.connect()
    try:
        yield bool(connection.execute(_try_lock_statement(key)).scalar())
    finally:
        # Ends the transaction, which is what releases the lock.
        try:
            connection.close()
        except Exception:  # noqa: BLE001 -- a dead connection has released it already
            logger.warning("standing_enrollment_lock_close_failed strategy=%s", strategy_id)
            with contextlib.suppress(Exception):
                connection.invalidate()


# --------------------------------------------------------------------------
# What a run wrote
# --------------------------------------------------------------------------


def _enroll_segment(db: Session, sequence: Sequence, lead_ids: list,
                    now: datetime) -> dict:
    """Enrol `lead_ids` and report what THIS call wrote:
    {"enrolled", "messages", "already_enrolled", "stopped", "error"}.

    `enroll_leads` is NOT one transaction: `_schedule_step_message` commits
    after every lead. So when a lead someone else enrolled first raises the
    unique constraint's IntegrityError, the leads before it are already
    committed and their emails scheduled -- and `enroll_leads`' return value
    is lost with the exception. Nothing here trusts a return value or an
    exception: the enrolment rows this session flushes for this sequence are
    collected as they are written, and the counts are what the database holds
    of them afterwards.

    After an IntegrityError each lead is tried alone, so one raced lead does
    not cost the leads behind it. `stopped`: the sequence was paused or
    completed under the run (SequenceStopped). `error`: any other exception,
    returned for the caller to re-raise once the run is recorded. Never
    raises."""
    from app.services import sequence_engine as engine  # noqa: PLC0415

    flushed: list = []

    def collect(session, _context) -> None:
        for row in session.new:
            if isinstance(row, SequenceEnrollment) and row.sequence_id == sequence.id:
                flushed.append(row.id)

    # The real Session even when `db` is a proxy around one.
    target = object_session(sequence) or db
    outcome = {"enrolled": 0, "messages": 0, "already_enrolled": 0, "stopped": False,
               "error": None}
    event.listen(target, "after_flush", collect)
    try:
        try:
            engine.enroll_leads(db, sequence, now=now, lead_ids=lead_ids)
        except IntegrityError:
            db.rollback()
            for lead_id in lead_ids:
                try:
                    engine.enroll_leads(db, sequence, now=now, lead_ids=[lead_id])
                except IntegrityError:
                    db.rollback()
    except engine.SequenceStopped:
        # Stopped between the refusal check and here (the expiry sweep).
        db.rollback()
        outcome["stopped"] = True
    except Exception as exc:  # noqa: BLE001 -- recorded, then re-raised by the caller
        db.rollback()
        outcome["error"] = exc
    finally:
        event.remove(target, "after_flush", collect)

    if flushed:
        # Read back: a flushed row that was rolled back is not there.
        mine = select(SequenceEnrollment.lead_id).where(
            SequenceEnrollment.id.in_(flushed), SequenceEnrollment.sequence_id == sequence.id)
        outcome["enrolled"] = int(db.execute(
            select(func.count()).select_from(mine.subquery())).scalar_one() or 0)
        steps = sorted(sequence.steps, key=lambda step: step.step_no)
        if steps and outcome["enrolled"]:
            outcome["messages"] = int(db.execute(
                select(func.count(Message.id))
                .where(Message.sequence_id == sequence.id,
                       Message.step_no == steps[0].step_no,
                       Message.lead_id.in_(mine))).scalar_one() or 0)
    taken = int(db.execute(
        select(func.count(func.distinct(SequenceEnrollment.lead_id)))
        .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
        .where(Sequence.strategy_id == sequence.strategy_id,
               SequenceEnrollment.lead_id.in_(lead_ids))).scalar_one() or 0)
    outcome["already_enrolled"] = max(taken - outcome["enrolled"], 0)
    return outcome


def _run_checks(sequence: Sequence, run_id: str, attempted: int, now: datetime) -> dict:
    """What both audit rows of a run say: under whose stored confirmation,
    which version, which sequence, how many were about to be enrolled. Ids of
    the sequence and the confirmer and counts only -- never a lead (R-S5)."""
    confirmed_at = _aware(sequence.auto_enroll_confirmed_at)
    confirmer = sequence.auto_enroll_confirmed_by_user_id
    return {"run_id": run_id, "sequence_id": str(sequence.id),
            "strategy_id": str(sequence.strategy_id),
            "confirmed_by_user_id": str(confirmer) if confirmer else None,
            "confirmed_at": confirmed_at.isoformat() if confirmed_at else None,
            "text_version": sequence.auto_enroll_text_version,
            "attempted": attempted, "at": now.isoformat()}


def _audit_started(db: Session, sequence: Sequence, owner_id, run_id: str,
                   attempted: int, now: datetime) -> None:
    """The "run started" row. The caller COMMITS it before the first
    enrolment, so emails scheduled by a run that then dies are on record."""
    db.add(ComplianceAuditLog(
        user_id=owner_id, lead_id=None, message_id=None, channel=AUDIT_CHANNEL,
        region=None, regime=None, decision=AUDIT_RUN_STARTED,
        checks_json=_run_checks(sequence, run_id, attempted, now)))


def _audit_finished(db: Session, sequence: Sequence, owner_id, run_id: str,
                    attempted: int, wrote: dict, now: datetime) -> None:
    """The "run finished" row for `run_id`, with what the run actually wrote,
    and one security event. Written for every started run, a run that ended
    up enrolling nobody included. The caller commits."""
    from app.services import security_audit  # noqa: PLC0415

    error = wrote["error"]
    db.add(ComplianceAuditLog(
        user_id=owner_id, lead_id=None, message_id=None, channel=AUDIT_CHANNEL,
        region=None, regime=None, decision=AUDIT_RUN_FINISHED,
        checks_json={**_run_checks(sequence, run_id, attempted, now),
                     "enrolled": wrote["enrolled"],
                     "messages_scheduled": wrote["messages"],
                     "already_enrolled": wrote["already_enrolled"],
                     # The exception's class only: its text can quote a row.
                     "error": type(error).__name__ if error is not None else None}))
    # user_id stays None: no person acted at this moment; the confirmer is in
    # the compliance rows.
    security_audit.record(
        db, action=SECURITY_RUN, owner_user_id=owner_id, target_type="sequence",
        target_id=sequence.id,
        details={"text_version": sequence.auto_enroll_text_version,
                 "enrolled": wrote["enrolled"]})


# --------------------------------------------------------------------------
# Telling the owner
# --------------------------------------------------------------------------


def _launch_category(detail: str | None) -> str:
    """Which fixed sentence a launch-gate refusal gets. Matched on the two
    refusals autopilot.launch_gate itself words; everything else is `other`."""
    text = (detail or "").strip()
    if text.startswith("Verify your phone number"):
        return LAUNCH_PHONE
    if text.startswith("The pre-send review blocked"):
        return LAUNCH_REVIEW
    return LAUNCH_OTHER


def notice_key(reason: str, detail: str | None = None) -> str:
    """The key a stop is remembered and told under: the reason code, plus the
    category for a launch refusal. Never the gate's free text."""
    code = reason.split(":")[0]
    if code == LAUNCH_REFUSED:
        return f"{LAUNCH_REFUSED}:{_launch_category(detail)}"
    return code


def notice_text(key: str) -> str:
    """The fixed sentence the owner reads for `key` (see notice_key)."""
    code, _, category = key.partition(":")
    if code == LAUNCH_REFUSED:
        return _LAUNCH_NOTICE.get(category, _LAUNCH_NOTICE[LAUNCH_OTHER])
    return _NOTICE.get(code, _DEFAULT_NOTICE)


def _notify_stopped(db: Session, strategy: Strategy, sequence: Sequence, owner_id,
                    reason: str, detail: str | None, now: datetime) -> bool:
    """Tell the owner auto-enrol stopped -- once per distinct stop
    (`notice_key`; the Autopilot rule, autopilot._notify): email, plus push
    through the event bus.

    The "already told" marker is stored only AFTER a delivery succeeded (the
    email was accepted, or the push was queued). When both fail nothing is
    stored, so the next run tries again -- a lost notice is not lost for good.
    Returns whether the owner was told by this call. Never raises. The words
    are a fixed sentence per stop: no lead, and none of `detail`."""
    code = reason.split(":")[0]
    if owner_id is None or code in _QUIET_REASONS:
        return False
    key = notice_key(reason, detail)
    if key in (sequence.auto_enroll_notified_json or {}):
        return False
    title = "Automatic enrolment stopped"
    body = (f"Automatic enrolment into the sequence “{sequence.name}” is not "
            f"enrolling leads. {notice_text(key)}")
    link = f"/strategies/detail?id={strategy.id}"
    delivered = False
    try:
        owner = db.get(User, owner_id)
        if owner is not None and owner.email and not owner.is_suspended:
            from html import escape  # noqa: PLC0415

            from app.services import email_sender, event_bus  # noqa: PLC0415

            text = (f"{body}\n\nOpen the strategy: {event_bus.web_link(link)}\n\nYou get "
                    "this email because automatic enrolment is on for one of your "
                    "Vectorae sequences. You are told once per reason.")
            email_sender.send_email(
                to=owner.email, subject=f"Vectorae: {title.lower()}", text=text,
                html="".join(f"<p>{escape(p)}</p>" for p in text.split("\n\n")))
            delivered = True
    except Exception as exc:  # noqa: BLE001 -- the push may still get through
        logger.warning("standing_enrollment_notice_email_failed sequence=%s error=%s",
                       sequence.id, type(exc).__name__)
    try:
        from app.workers import notification_tasks  # noqa: PLC0415

        # False = the broker refused it and an inline delivery was attempted,
        # whose own failure is swallowed there: not a delivery we can count.
        if notification_tasks.enqueue_event(
                owner_id, NOTIFY_EVENT, title=title, body=body, deep_link=link,
                data={"strategyId": str(strategy.id), "sequenceId": str(sequence.id),
                      "reason": code}, webhook_payload=None):
            delivered = True
    except Exception:  # noqa: BLE001
        logger.exception("standing_enrollment_notice_push_failed sequence=%s", sequence.id)
    if not delivered:
        logger.warning("standing_enrollment_notice_undelivered sequence=%s reason=%s",
                       sequence.id, key)
        return False
    try:
        notified = dict(sequence.auto_enroll_notified_json or {})
        notified[key] = now.isoformat()
        sequence.auto_enroll_notified_json = notified
        flag_modified(sequence, "auto_enroll_notified_json")
        db.commit()
    except Exception:  # noqa: BLE001 -- told but unmarked: the worst case is told twice
        db.rollback()
        logger.exception("standing_enrollment_notice_mark_failed sequence=%s", sequence.id)
    return True


def _record_run(db: Session, strategy: Strategy, owner_id, outcomes: dict,
                now: datetime) -> None:
    """Store each sequence's outcome on its row, then tell the owner about a
    stop. `outcomes` is {sequence: (reason, detail, enrolled, held_back)};
    `held_back` is None when the run never got as far as pacing. A sequence
    that was open forgets what it told, so a stop that comes back is told
    again."""
    for sequence, (reason, _detail, enrolled, held_back) in outcomes.items():
        sequence.auto_enroll_last_run_at = now
        sequence.auto_enroll_last_reason = reason
        sequence.auto_enroll_last_enrolled = enrolled
        sequence.auto_enroll_last_held_back = held_back
        if (reason is None or reason == NO_NEW_LEADS) and sequence.auto_enroll_notified_json:
            sequence.auto_enroll_notified_json = None
    db.commit()
    for sequence, (reason, detail, _enrolled, _held_back) in outcomes.items():
        if reason:
            _notify_stopped(db, strategy, sequence, owner_id, reason, detail, now)


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------


def enroll_new_leads(db: Session, strategy: Strategy, *,
                     now: datetime | None = None) -> dict:
    """Enrol `strategy`'s verified, not-yet-enrolled leads into its standing
    sequence.

    Returns {"sequence_id", "enrolled", "held_back", "reason",
    "already_enrolled", "detail"}. `reason` is None when leads were enrolled
    and otherwise says why none were; nothing about a stopped sequence, a
    stale confirmation, a passed end date or a paused campaign raises.
    `detail` is the launch gate's refusal in full when `reason` starts with
    `launch_refused` (also in `reason`, after the colon), else None.
    `held_back` counts eligible leads the pacing caps left for a later run --
    they are not dropped and not marked. `already_enrolled` counts leads of
    the segment someone else enrolled first.

    `enrolled` is the number of enrolment rows THIS run wrote, read back from
    the database -- the DRAFT -> ACTIVE move, the stored outcome and the audit
    rows are derived from the same number.

    One run per strategy at a time (`_run_lock`). When another run holds the
    lock this one does not wait: it returns `reason: run_in_progress`,
    enrolled 0, having read and written nothing; nothing is stored and nobody
    is told. Every refusal is checked AFTER the lock is taken.

    Every other run stores its outcome on the sequence; a run that attempts
    anyone commits a "run started" audit row before the first enrolment and a
    "run finished" row after the last; and a stop a person must act on is sent
    to the owner once per distinct reason.

    An unexpected exception from `enroll_leads` is re-raised AFTER the run has
    been finished and stored, so what it wrote before failing is on record.

    Email only, so a strategy has at most one standing sequence; the loop
    still serves several oldest first (a race at switch-on can leave two),
    from ONE paced segment so the caps bound the run. `sequence_id` is the
    first sequence that enrolled, else the first one considered.
    """
    now = _aware(now or _now())
    result = {"sequence_id": None, "enrolled": 0, "held_back": 0, "reason": None,
              "already_enrolled": 0, "detail": None}
    # Before the lock: a strategy with no standing sequence (most of them, on
    # every finalized batch) must not cost a second connection.
    first = db.execute(
        select(Sequence.id)
        .where(Sequence.strategy_id == strategy.id, Sequence.auto_enroll.is_(True))
        .order_by(Sequence.created_at, Sequence.id).limit(1)).scalar()
    if first is None:
        result["reason"] = NO_STANDING_SEQUENCE
        return result
    with _run_lock(db, strategy.id) as held:
        if not held:
            result["sequence_id"] = str(first)
            result["reason"] = RUN_IN_PROGRESS
            logger.info("standing_enrollment_run_in_progress strategy=%s", strategy.id)
            return result
        return _run(db, strategy, now, result)


def _run(db: Session, strategy: Strategy, now: datetime, result: dict) -> dict:
    """`enroll_new_leads` with the run lock held."""
    from app.services import notifications, outreach_segment  # noqa: PLC0415

    # Everything below reads what is true NOW, under the lock: the run that
    # held it before us may have paused, ended or switched off what the
    # caller's session loaded earlier.
    db.refresh(strategy)
    sequences = _standing_sequences(db, strategy.id, fresh=True)
    if not sequences:
        result["reason"] = NO_STANDING_SEQUENCE
        return result
    result["sequence_id"] = str(sequences[0].id)
    owner_id = notifications.owner_of_strategy(db, strategy)
    owner = db.get(User, owner_id) if owner_id is not None else None

    outcomes: dict = {}      # sequence -> (reason, detail, enrolled, held_back)
    open_sequences: list[Sequence] = []
    for sequence in sequences:
        reason, detail = _refusal(db, strategy, sequence, owner, now)
        if reason is None:
            open_sequences.append(sequence)
        else:
            outcomes[sequence] = (reason, detail, 0, None)

    def first_refusal() -> tuple[str | None, str | None]:
        for sequence in sequences:
            if sequence in outcomes and outcomes[sequence][0] not in (None, NO_NEW_LEADS):
                return outcomes[sequence][0], outcomes[sequence][1]
        return None, None

    if not open_sequences:
        result["reason"], result["detail"] = first_refusal()
        _record_run(db, strategy, owner_id, outcomes, now)
        return result

    candidates = _candidates(db, strategy)
    eligible_ids: set = set()
    per_sequence: dict = {}
    for sequence in open_sequences:
        mine = [lead for lead in _reachable(db, strategy, sequence, candidates)
                if lead.id not in eligible_ids]
        per_sequence[sequence.id] = {lead.id for lead in mine}
        eligible_ids.update(lead.id for lead in mine)
    eligible = [lead for lead in candidates if lead.id in eligible_ids]
    segment = outreach_segment.select_for(db, eligible)
    held_back = len(eligible) - len(segment)
    result["held_back"] = held_back

    enrolled_sequence = None
    failure: Exception | None = None
    for sequence in open_sequences:
        lead_ids = [lead.id for lead in segment if lead.id in per_sequence[sequence.id]]
        if not lead_ids:
            outcomes[sequence] = (NO_NEW_LEADS, None, 0, held_back)
            continue
        run_id = str(uuid.uuid4())
        # Committed BEFORE anyone is enrolled: enroll_leads commits per lead,
        # so a crash from here on leaves scheduled emails AND this row.
        _audit_started(db, sequence, owner_id, run_id, len(lead_ids), now)
        db.commit()
        wrote = _enroll_segment(db, sequence, lead_ids, now)
        new = wrote["enrolled"]
        if new and sequence.status is SequenceStatus.DRAFT:
            sequence.status = SequenceStatus.ACTIVE     # as a manual launch does
        _audit_finished(db, sequence, owner_id, run_id, len(lead_ids), wrote, now)
        db.commit()
        result["already_enrolled"] += wrote["already_enrolled"]
        result["enrolled"] += new
        if new:
            reason = None
            if enrolled_sequence is None:
                enrolled_sequence = sequence
        elif wrote["stopped"]:
            reason = f"sequence_{sequence.status.value}"
        elif wrote["error"] is not None:
            reason = RUN_ERROR
        else:
            reason = NO_NEW_LEADS
        outcomes[sequence] = (reason, None, new, held_back)
        if wrote["error"] is not None:
            failure = wrote["error"]
            break
    if enrolled_sequence is not None:
        result["sequence_id"] = str(enrolled_sequence.id)
    else:
        result["sequence_id"] = str(open_sequences[0].id)
        refusal = first_refusal()
        if not segment or refusal[0] is None:
            result["reason"] = NO_NEW_LEADS
        else:
            result["reason"], result["detail"] = refusal
    _record_run(db, strategy, owner_id, outcomes, now)
    if failure is not None:
        raise failure
    return result


# --------------------------------------------------------------------------
# The sweep (unattended running)
# --------------------------------------------------------------------------


def sweep(db: Session, *, now: datetime | None = None) -> dict:
    """Run `enroll_new_leads` for every strategy that has a standing sequence
    switched on and either not past its auto-enrol end date, or past it with
    that outcome not stored yet. The hourly beat task
    (app/workers/sequence_tasks.py) calls this, so enrolment does not depend
    on a lead batch finalizing or on anyone pressing Run Pipeline.

    Returns {"strategies", "enrolled", "held_back", "in_progress", "failed"}:
    strategies visited, leads enrolled and held back in total, runs skipped
    because another run held the strategy's lock, and strategies whose run
    raised. One strategy raising is logged (ids and the exception class only)
    and does not stop the others.

    Discovery is ONE query over the `auto_enroll` index, for every account at
    once -- this is a system sweep, like end_expired_campaigns. It yields
    strategy ids only; each run is then scoped to its own strategy (R-C4), and
    a sequence that cannot enrol (paused campaign, stale confirmation, ...)
    is refused inside that run, which stores the reason and tells the owner
    once.

    A sequence PAST its end date is visited until its stored outcome says so
    (`auto_enroll_last_reason == auto_enroll_ended`), and then left alone: the
    run enrols nobody (`_refusal`), stores the outcome and tells the owner,
    so the end of the period does not wait for a batch or a click to be
    reported. Normally that is ONE visit. A sequence that is refused for an
    earlier reason (paused, stale confirmation) keeps being visited, exactly
    as one inside its period is, and is told once per reason. A notice whose
    delivery failed is not retried from here -- the finalize hook and Run
    Pipeline still retry it. A new end date makes it `> now` again."""
    now = _aware(now or _now())
    strategy_ids = db.execute(
        select(Sequence.strategy_id)
        .where(Sequence.auto_enroll.is_(True),
               Sequence.auto_enroll_ends_at.is_not(None),
               or_(Sequence.auto_enroll_ends_at > now,
                   Sequence.auto_enroll_last_reason.is_(None),
                   Sequence.auto_enroll_last_reason != AUTO_ENROLL_ENDED))
        .distinct().order_by(Sequence.strategy_id)).scalars().all()
    totals = {"strategies": 0, "enrolled": 0, "held_back": 0, "in_progress": 0,
              "failed": 0}
    for strategy_id in strategy_ids:
        totals["strategies"] += 1
        try:
            strategy = db.get(Strategy, strategy_id)
            if strategy is None:
                continue
            outcome = enroll_new_leads(db, strategy, now=now)
        except Exception as exc:  # noqa: BLE001 -- one strategy must not stop the rest
            db.rollback()
            totals["failed"] += 1
            logger.error("standing_enrollment_sweep_failed strategy=%s error=%s",
                         strategy_id, type(exc).__name__)
            continue
        totals["enrolled"] += int(outcome["enrolled"] or 0)
        totals["held_back"] += int(outcome["held_back"] or 0)
        if outcome["reason"] == RUN_IN_PROGRESS:
            totals["in_progress"] += 1
    return totals
