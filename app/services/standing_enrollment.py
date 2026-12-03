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
`enroll_new_leads` (called when a lead batch finalizes) enrols the strategy's
VERIFIED leads that are in NO sequence of that strategy -- ones verified
before switch-on included -- into the standing sequence, paced by the same
caps Autopilot uses (app/services/outreach_segment.py).

"FOR A MONTH" BOUNDS ENROLMENT ONLY. Switching on sets `auto_enroll_ends_at`
to now + N days (DEFAULT_DAYS = 30). After it nobody new is enrolled
(`auto_enroll_ended`) and the sequence is NOT completed, so people already
enrolled receive their remaining steps. `campaign_ends_at` is a different,
untouched control that stops the whole sequence.

IT DOES NOT STOP SILENTLY. Every run writes its outcome to the sequence
(`auto_enroll_last_*`), and a refusal a person must act on is sent to the
account owner by email and push -- once per distinct reason, not per run.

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
Autopilot pauses. Each run that enrols anyone adds its own audit row.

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

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import (
    AutopilotLaunch,
    ChannelType,
    ComplianceAuditLog,
    Lead,
    LeadStatus,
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
#: One row per enrolment run that enrolled at least one lead.
AUDIT_RUN = "standing_enrollment_run"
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

#: Reasons that are not a stop: nobody is told about these.
_QUIET_REASONS = frozenset({NO_STANDING_SEQUENCE, NO_NEW_LEADS, OWNER_NOT_FOUND})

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
                       "Switch it on again to continue.",
    AUTOPILOT_ON: "Autopilot is on for this strategy and enrols its leads itself. Turn "
                  "Autopilot off to let this sequence enrol them.",
    CHANNEL_NOT_EMAIL: "The sequence now has a step that is not email. Automatic "
                       "enrolment is email only for now.",
}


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


def _standing_sequences(db: Session, strategy_id) -> list[Sequence]:
    """The strategy's auto_enroll sequences, oldest first (a stable order)."""
    return list(db.execute(
        select(Sequence)
        .where(Sequence.strategy_id == strategy_id, Sequence.auto_enroll.is_(True))
        .order_by(Sequence.created_at, Sequence.id)
    ).scalars().all())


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


def _candidates(db: Session, strategy: Strategy) -> list[Lead]:
    """The strategy's VERIFIED prospect leads in NO sequence of the strategy,
    oldest first -- the order outreach_segment keeps, so a lead held back
    today is ahead of tomorrow's arrivals."""
    from app.services import local_business  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    enrolled = (select(SequenceEnrollment.lead_id)
                .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
                .where(Sequence.strategy_id == strategy.id))
    return list(db.execute(
        select(Lead)
        .where(Lead.strategy_id == strategy.id,
               Lead.status.in_(tuple(engine.ENROLLABLE_STATUSES)),
               Lead.source != local_business.CUSTOMER_SOURCE,
               Lead.id.not_in(enrolled))
        .order_by(Lead.created_at, Lead.id)
    ).scalars().all())


def _reachable(db: Session, strategy: Strategy, sequence: Sequence,
               leads: list[Lead]) -> list[Lead]:
    """`leads` minus those enrolment would skip anyway (no address for the
    first step, suppressed, excluded, left the company).

    Asked BEFORE the caps with Autopilot's own predicates: a lead that takes
    a capped place and is then skipped by `enroll_leads` stays un-enrolled,
    would be chosen again on every run, and would starve everyone behind it.
    Filtering is not enrolling -- `enroll_leads` re-checks each of them."""
    from app.services import autopilot, guardrails  # noqa: PLC0415

    steps = sorted(sequence.steps, key=lambda s: s.step_no)
    first = steps[0].effective_channel(sequence) if steps else sequence.channel
    if first is ChannelType.LINKEDIN:
        def has_address(lead: Lead) -> bool:
            return bool(lead.linkedin_url)
    elif first in (ChannelType.WHATSAPP, ChannelType.PHONE):
        def has_address(lead: Lead) -> bool:
            return bool(lead.phone)
    else:
        def has_address(lead: Lead) -> bool:
            return bool(lead.email)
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
    """Row lock on the strategy, held until the transaction ends: a second
    standing run for the same strategy waits here instead of reading the same
    candidates. (SQLite ignores FOR UPDATE; the unique constraint on
    sequence_enrollments is the backstop everywhere.)"""
    db.execute(_lock_statement(strategy_id))


def _enroll_segment(db: Session, sequence: Sequence, lead_ids: list,
                    now: datetime) -> tuple[int, int]:
    """(enrolled, already_enrolled) for `lead_ids`.

    `enroll_leads` writes the whole segment in one transaction, so one lead
    another run enrolled first (a unique-constraint IntegrityError) would
    lose all of it. Then each lead is tried alone: the raced one counts as
    already enrolled and the rest are enrolled. Raises SequenceStopped."""
    from app.services import sequence_engine as engine  # noqa: PLC0415

    try:
        return engine.enroll_leads(db, sequence, now=now, lead_ids=lead_ids), 0
    except IntegrityError:
        db.rollback()
    enrolled = 0
    for lead_id in lead_ids:
        try:
            enrolled += engine.enroll_leads(db, sequence, now=now, lead_ids=[lead_id])
        except IntegrityError:
            db.rollback()
    taken = int(db.execute(
        select(func.count(func.distinct(SequenceEnrollment.lead_id)))
        .join(Sequence, Sequence.id == SequenceEnrollment.sequence_id)
        .where(Sequence.strategy_id == sequence.strategy_id,
               SequenceEnrollment.lead_id.in_(lead_ids))).scalar_one() or 0)
    return enrolled, max(taken - enrolled, 0)


def _audit_run(db: Session, sequence: Sequence, owner_id, enrolled: int,
               now: datetime) -> None:
    """One audit row for a run that enrolled someone: under whose stored
    confirmation, which version, which sequence, how many. Counts and ids of
    the sequence and the confirmer only -- never a lead (R-S5). The caller
    commits."""
    from app.services import security_audit  # noqa: PLC0415

    confirmed_at = _aware(sequence.auto_enroll_confirmed_at)
    confirmer = sequence.auto_enroll_confirmed_by_user_id
    db.add(ComplianceAuditLog(
        user_id=owner_id, lead_id=None, message_id=None, channel=AUDIT_CHANNEL,
        region=None, regime=None, decision=AUDIT_RUN,
        checks_json={"sequence_id": str(sequence.id),
                     "strategy_id": str(sequence.strategy_id),
                     "confirmed_by_user_id": str(confirmer) if confirmer else None,
                     "confirmed_at": confirmed_at.isoformat() if confirmed_at else None,
                     "text_version": sequence.auto_enroll_text_version,
                     "enrolled": enrolled, "at": now.isoformat()}))
    # user_id stays None: no person acted at this moment; the confirmer is in
    # the compliance row above.
    security_audit.record(
        db, action=SECURITY_RUN, owner_user_id=owner_id, target_type="sequence",
        target_id=sequence.id,
        details={"text_version": sequence.auto_enroll_text_version, "enrolled": enrolled})


def _notify_stopped(db: Session, strategy: Strategy, sequence: Sequence, owner_id,
                    reason: str, detail: str | None, now: datetime) -> bool:
    """Tell the owner auto-enrol stopped -- once per distinct `reason` (the
    Autopilot rule, autopilot._notify): email, plus push through the event
    bus. What was told is stored on the sequence. Never raises, never names a
    lead."""
    if owner_id is None or reason.split(":")[0] in _QUIET_REASONS:
        return False
    notified = dict(sequence.auto_enroll_notified_json or {})
    if reason in notified:
        return False
    notified[reason] = now.isoformat()
    sequence.auto_enroll_notified_json = notified
    flag_modified(sequence, "auto_enroll_notified_json")
    db.commit()
    key = reason.split(":")[0]
    why = detail or _NOTICE.get(key, "It cannot enrol leads right now.")
    title = "Automatic enrolment stopped"
    body = (f"Automatic enrolment into the sequence “{sequence.name}” is not "
            f"enrolling leads. {why}")
    link = f"/strategies/detail?id={strategy.id}"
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
    except Exception as exc:  # noqa: BLE001 -- the push and the stored reason still stand
        logger.warning("standing_enrollment_notice_email_failed sequence=%s error=%s",
                       sequence.id, type(exc).__name__)
    try:
        from app.workers import notification_tasks  # noqa: PLC0415

        notification_tasks.enqueue_event(
            owner_id, NOTIFY_EVENT, title=title, body=body, deep_link=link,
            data={"strategyId": str(strategy.id), "sequenceId": str(sequence.id),
                  "reason": key}, webhook_payload=None)
    except Exception:  # noqa: BLE001
        logger.exception("standing_enrollment_notice_push_failed sequence=%s", sequence.id)
    return True


def _record_run(db: Session, strategy: Strategy, owner_id, outcomes: dict,
                now: datetime) -> None:
    """Store each sequence's outcome on its row, then tell the owner about a
    stop. `outcomes` is {sequence: (reason, detail, enrolled)}. A sequence
    that was open forgets what it told, so a stop that comes back is told
    again."""
    for sequence, (reason, _detail, enrolled) in outcomes.items():
        sequence.auto_enroll_last_run_at = now
        sequence.auto_enroll_last_reason = reason
        sequence.auto_enroll_last_enrolled = enrolled
        if (reason is None or reason == NO_NEW_LEADS) and sequence.auto_enroll_notified_json:
            sequence.auto_enroll_notified_json = None
    db.commit()
    for sequence, (reason, detail, _enrolled) in outcomes.items():
        if reason:
            _notify_stopped(db, strategy, sequence, owner_id, reason, detail, now)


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
    they are not dropped and not marked. `already_enrolled` counts leads a
    concurrent run enrolled first.

    Every run stores its outcome on the sequence, a run that enrolled anyone
    writes one audit row, and a stop a person must act on is sent to the
    owner once per distinct reason.

    Idempotent: an enrolled lead is no longer a candidate, the strategy row is
    locked while candidates are read and enrolled, and the unique constraint
    on (sequence, lead) backs both.

    Email only, so a strategy has at most one standing sequence; the loop
    still serves several oldest first (a race at switch-on can leave two),
    from ONE paced segment so the caps bound the run. `sequence_id` is the
    first sequence that enrolled, else the first one considered.
    """
    from app.services import notifications, outreach_segment  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    now = _aware(now or _now())
    result = {"sequence_id": None, "enrolled": 0, "held_back": 0, "reason": None,
              "already_enrolled": 0, "detail": None}
    # Before anything is read: a second run for this strategy waits here.
    _lock_strategy(db, strategy.id)
    sequences = _standing_sequences(db, strategy.id)
    if not sequences:
        result["reason"] = NO_STANDING_SEQUENCE
        return result
    result["sequence_id"] = str(sequences[0].id)
    owner_id = notifications.owner_of_strategy(db, strategy)
    owner = db.get(User, owner_id) if owner_id is not None else None

    outcomes: dict = {}                 # sequence -> (reason, detail, enrolled)
    open_sequences: list[Sequence] = []
    for sequence in sequences:
        reason, detail = _refusal(db, strategy, sequence, owner, now)
        if reason is None:
            open_sequences.append(sequence)
        else:
            outcomes[sequence] = (reason, detail, 0)

    def first_refusal() -> tuple[str | None, str | None]:
        for sequence in sequences:
            if sequence in outcomes and outcomes[sequence][0] not in (None, NO_NEW_LEADS):
                return outcomes[sequence][0], outcomes[sequence][1]
        return None, None

    if not open_sequences:
        result["reason"], result["detail"] = first_refusal()
        _record_run(db, strategy, owner_id, outcomes, now)
        return result

    # The launch gate may have committed or rolled back (releasing the lock):
    # take it again, and hold it from this read to enroll_leads' commit.
    _lock_strategy(db, strategy.id)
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
    result["held_back"] = len(eligible) - len(segment)

    enrolled_sequence = None
    for sequence in open_sequences:
        lead_ids = [lead.id for lead in segment if lead.id in per_sequence[sequence.id]]
        if not lead_ids:
            outcomes[sequence] = (NO_NEW_LEADS, None, 0)
            continue
        try:
            new, already = _enroll_segment(db, sequence, lead_ids, now)
        except engine.SequenceStopped:
            # Stopped between the check above and here (the expiry sweep).
            db.rollback()
            outcomes[sequence] = (f"sequence_{sequence.status.value}", None, 0)
            continue
        result["already_enrolled"] += already
        if new:
            if sequence.status is SequenceStatus.DRAFT:
                sequence.status = SequenceStatus.ACTIVE     # as a manual launch does
            _audit_run(db, sequence, owner_id, new, now)
            db.commit()
            if enrolled_sequence is None:
                enrolled_sequence = sequence
        outcomes[sequence] = (None if new else NO_NEW_LEADS, None, new)
        result["enrolled"] += new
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
    return result
