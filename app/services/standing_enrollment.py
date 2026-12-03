"""Standing sequence: every newly verified lead of a strategy is enrolled into
ONE sequence, with no per-batch click.

Spec: docs/features/standing-sequence.md.

WHY THIS EXISTS
Nothing enrolled a lead the daily sourcing job or a manual batch produced:
`sequence_engine.enroll_leads` was reached only from Autopilot, the manual
`POST /sequences/{id}/enroll` and two connector tools, and the manual route
asks for a lawful-basis confirmation on every call. A person who built one
sequence had to press Enroll after every batch, for ever.

WHAT IT DOES
A sequence carries `auto_enroll`. When a lead batch finalizes
(app/workers/lead_tasks.py), `enroll_new_leads` enrols the strategy's VERIFIED
leads that are in NO sequence of that strategy into the standing sequence,
paced by the same caps Autopilot uses (app/services/outreach_segment.py).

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
Autopilot pauses.

NOTHING ON THE SEND PATH CHANGES (R-L1). Enrolment goes through
`sequence_engine.enroll_leads` (suppression, exclusions, audience, address,
SequenceStopped) after `autopilot.launch_gate` -- the same refusals a person
pressing Launch meets (verified phone, verified strategy, active campaign,
campaign window, deliverability preflight, plan, pre-send review). Every
message it schedules still passes every send-time check, daily send approval
included.

TENANCY (R-C4). Every query here is scoped by `strategy.id`; the caller has
already ownership-checked the strategy (a route) or took it from the batch
being finalized (the worker).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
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
VERSION = "standing-lawful-basis-2026-12-03"
TEXT = (
    "I confirm that I have a lawful basis to contact, on this sequence's channels "
    "(CAN-SPAM, GDPR, CASL, PDPA as they apply), the people Vectorae finds and verifies "
    "for this strategy, including people found after today whom I have not reviewed "
    "one by one. Until I switch this off or the sequence ends, Vectorae enrols each "
    "newly verified lead of this strategy into this sequence automatically and sends "
    "real messages from my connected accounts. I can remove leads, pause the campaign "
    "or switch automatic enrolment off at any time."
)

AUDIT_CHANNEL = "standing_enrollment"
AUDIT_ON = "standing_enrollment_on"
AUDIT_OFF = "standing_enrollment_off"
SECURITY_ON = "sequence.auto_enroll_on"
SECURITY_OFF = "sequence.auto_enroll_off"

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


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def lawful_basis() -> dict:
    """The confirmation text a person must accept to switch auto-enrol on."""
    return {"version": VERSION, "text": TEXT}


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


# --------------------------------------------------------------------------
# Switching it on / off (audited)
# --------------------------------------------------------------------------


def check_switch_on(db: Session, *, strategy_id, channel, audience: str | None,
                    confirmed: bool | None, text_version: str | None,
                    sequence: Sequence | None = None) -> None:
    """Raise StandingEnrollmentError when auto-enrol may not be switched on.

    Takes the facts rather than a row so sequence CREATION can ask before
    anything is created. `sequence` is the existing row when there is one (it
    is not its own conflict)."""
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
                    actor_id, owner_id, request=None,
                    now: datetime | None = None) -> Sequence:
    """Switch auto-enrol on or off for `sequence` (already ownership-checked).

    On: checks and STORES the confirmation. Off: keeps the stored confirmation
    as the record of what was confirmed; switching it on again needs a fresh
    one. Both are written to compliance_audit_log (kept on erasure) and
    security_audit_events in the same commit. Raises StandingEnrollmentError,
    having changed nothing."""
    from app.services import security_audit  # noqa: PLC0415

    now = _aware(now or _now())
    if enabled:
        check_switch_on(db, strategy_id=sequence.strategy_id, channel=sequence.channel,
                        audience=sequence.audience, confirmed=confirmed,
                        text_version=text_version, sequence=sequence)
    was = bool(sequence.auto_enroll)
    sequence.auto_enroll = bool(enabled)
    checks = {"sequence_id": str(sequence.id), "strategy_id": str(sequence.strategy_id),
              "actor_user_id": str(actor_id), "at": now.isoformat(), "was_enabled": was}
    if enabled:
        sequence.auto_enroll_confirmed_by_user_id = actor_id
        sequence.auto_enroll_confirmed_at = now
        sequence.auto_enroll_text_version = VERSION
        sequence.auto_enroll_confirmed_text = TEXT
        checks.update({"text_version": VERSION, "text": TEXT})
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
    from app.db.models import ChannelType  # noqa: PLC0415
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
             now: datetime) -> str | None:
    """Why `sequence` may not take leads right now, or None. Cheap, stable
    reasons first; the full launch gate last."""
    from app.services import autopilot, notifications  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    if engine.sequence_is_stopped(sequence):
        return f"sequence_{sequence.status.value}"
    if sequence.status is SequenceStatus.PENDING_APPROVAL:
        # An SDR's launch is waiting for a manager; that decision is not ours.
        return PENDING_APPROVAL
    ends_at = _aware(sequence.campaign_ends_at)
    if ends_at is not None and ends_at <= now:
        # The hourly end_expired_campaigns sweep has not marked it yet.
        return CAMPAIGN_ENDED
    problem = confirmation_problem(sequence)
    if problem:
        return problem
    if strategy.campaign_state != engine.CAMPAIGN_ACTIVE:
        return CAMPAIGN_PAUSED
    owner_id = notifications.owner_of_strategy(db, strategy)
    owner = db.get(User, owner_id) if owner_id is not None else None
    if owner is None:
        return OWNER_NOT_FOUND
    refused = autopilot.launch_gate(db, strategy, sequence, owner)
    if refused:
        return f"{LAUNCH_REFUSED}: {refused}"
    return None


def enroll_new_leads(db: Session, strategy: Strategy, *,
                     now: datetime | None = None) -> dict:
    """Enrol `strategy`'s newly verified leads into its standing sequence.

    Returns {"sequence_id", "enrolled", "held_back", "reason"}. `reason` is
    None when leads were enrolled and otherwise says why none were; nothing
    about a stopped sequence, a stale confirmation or a paused campaign
    raises. `held_back` counts eligible leads the pacing caps left for a
    later run -- they are not dropped and not marked.

    Idempotent: an enrolled lead is no longer a candidate, and `enroll_leads`
    skips an existing enrolment (backed by the unique constraint).

    A strategy may have one standing sequence per channel; they are served
    oldest first, each taking the leads it has an address for from ONE paced
    segment, so the caps bound the run and not each sequence. `sequence_id`
    is the first sequence that enrolled, else the first one considered.
    """
    from app.services import outreach_segment  # noqa: PLC0415
    from app.services import sequence_engine as engine  # noqa: PLC0415

    now = _aware(now or _now())
    result = {"sequence_id": None, "enrolled": 0, "held_back": 0, "reason": None}
    sequences = _standing_sequences(db, strategy.id)
    if not sequences:
        result["reason"] = NO_STANDING_SEQUENCE
        return result
    result["sequence_id"] = str(sequences[0].id)

    open_sequences: list[Sequence] = []
    first_refusal: str | None = None
    for sequence in sequences:
        refusal = _refusal(db, strategy, sequence, now)
        if refusal is None:
            open_sequences.append(sequence)
        elif first_refusal is None:
            first_refusal = refusal
    if not open_sequences:
        result["reason"] = first_refusal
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
    result["held_back"] = len(eligible) - len(segment)

    enrolled_sequence = None
    for sequence in open_sequences:
        lead_ids = [lead.id for lead in segment if lead.id in per_sequence[sequence.id]]
        if not lead_ids:
            continue
        try:
            new = engine.enroll_leads(db, sequence, now=now, lead_ids=lead_ids)
        except engine.SequenceStopped:
            # Stopped between the check above and here (the expiry sweep).
            db.rollback()
            first_refusal = first_refusal or f"sequence_{sequence.status.value}"
            continue
        if new and sequence.status is SequenceStatus.DRAFT:
            sequence.status = SequenceStatus.ACTIVE     # as a manual launch does
            db.commit()
        if new and enrolled_sequence is None:
            enrolled_sequence = sequence
        result["enrolled"] += new
    if enrolled_sequence is not None:
        result["sequence_id"] = str(enrolled_sequence.id)
    else:
        result["sequence_id"] = str(open_sequences[0].id)
        result["reason"] = NO_NEW_LEADS if not segment else (first_refusal or NO_NEW_LEADS)
    return result
