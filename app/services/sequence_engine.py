"""The sequence engine — all outreach business rules live HERE, not in
channels and not in templates.

Hard stop conditions (engine-enforced, per project spec):
    replied -> stop | unsubscribed -> stop + suppression | bounced -> stop
    meeting_booked -> stop.  A stopped enrollment can NEVER send again.

Compliance core (chunk 3):
    - suppression re-checked immediately before EVERY send, no exceptions
    - visible unsubscribe footer with sender identity (CAN-SPAM) +
      List-Unsubscribe / List-Unsubscribe-Post one-click headers
    - per-account daily caps with a configurable warm-up ramp; sends over
      today's allowance are DEFERRED, never dropped
    - business-hours send window in the lead's timezone (fallback config)
    - bounce-rate monitor: campaign auto-pauses above the threshold

Every time-dependent function takes an explicit `now` so behavior is
deterministic and fully testable.
"""

import logging
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    ChannelType,
    EnrollmentStatus,
    GmailAccount,
    Lead,
    LeadStatus,
    Message,
    MessageStatus,
    Outcome,
    OutcomeEvent,
    Product,
    Sequence,
    SequenceEnrollment,
    SequenceStatus,
    SequenceStep,
    Strategy,
    SuppressionEntry,
)
from app.services import crypto, send_days
from app.workers.lead_tasks import is_suppressed

logger = logging.getLogger(__name__)

CAMPAIGN_ACTIVE = "active"
CAMPAIGN_PAUSED_BOUNCE = "paused_bounce_rate"

#: Stop reasons (categorised by sequence_completion._PREFIXES).
STOP_LEAD_REMOVED = "lead_removed"          # the account removed the lead
STOP_NO_ADDRESS = "no_address_for_channel"  # nothing to send this step to

#: Lead statuses that END every sequence the lead is in, whoever sets them:
#: removed (DROPPED), and the closed outcomes. A status writer calls
#: stop_for_status() after setting one of these (app/api/ui_support.py,
#: app/api/crm.py single and bulk patch, crm_sync.apply_lead_status), and the
#: send chokepoint refuses a sequence step to any of them (outreach_tasks), so
#: a writer that forgets cannot send. Before this only DROPPED was stopped by
#: the Pipeline board and blocked at send time; a lead closed or disqualified
#: from the CRM grid kept receiving its sequence.
CLOSED_STATUSES: frozenset[LeadStatus] = frozenset({
    LeadStatus.CLOSED_WON, LeadStatus.CLOSED_LOST, LeadStatus.DISQUALIFIED})
#: UNSUBSCRIBED is a stop, not a close: the recipient asked not to be emailed,
#: so every sequence the lead is in ends, exactly as for a removed lead.
STOPPING_STATUSES: frozenset[LeadStatus] = CLOSED_STATUSES | {
    LeadStatus.DROPPED, LeadStatus.UNSUBSCRIBED}


def status_stop_reason(status: LeadStatus) -> str:
    """The stop reason for a status in STOPPING_STATUSES set inside
    Vectorae: "lead_removed" for DROPPED, "crm_<status>" for a close (both
    categorised by sequence_completion: lead_removed / crm_closed)."""
    if status is LeadStatus.DROPPED:
        return STOP_LEAD_REMOVED
    if status is LeadStatus.UNSUBSCRIBED:
        # "unsubscribed..." is a sequence_completion._PREFIXES entry, so this
        # stop is categorised as UNSUBSCRIBED, not as an unrecognised reason.
        return "unsubscribed_status"
    return f"crm_{status.value}"

#: The lead statuses a sequence may enroll. VERIFIED only: the address passed
#: verification and nobody has decided otherwise. Deliberately NOT
#:   flagged   -- a risky / unknown verdict. The product leaves it to a person
#:                to decide, per lead, by moving it to verified (Pipeline board,
#:                ui_support._ALLOWED_TRANSITIONS); the app's own launch form
#:                enrolls ["verified"] only (frontend/src/lib/api/outreach.ts).
#:   dropped   -- removed by the account, undeliverable, suppressed or erased.
#:   contacted / replied / meeting_booked / later -- already in a conversation
#:                or a sequence; a second sequence would double the cadence.
#:   sourced / enriched / email_found -- not verified yet.
#: Enforced here and at the API (app/api/sequences.EnrollRequest).
ENROLLABLE_STATUSES: frozenset[LeadStatus] = frozenset({LeadStatus.VERIFIED})

#: The sequence statuses that STOP a sequence: it takes no new enrollment and
#: sends nothing. Before GAP-LV-08 this set did not exist and `Sequence.status`
#: gated NOTHING -- no reader on the dispatch path, and `enroll_leads` never
#: looked at it -- so pausing a sequence in the UI did exactly nothing while
#: reading like a switch.
#:
#: DRAFT and PENDING_APPROVAL are deliberately NOT here. They are pre-launch,
#: not stopped: Autopilot creates a DRAFT sequence, enrolls into it, and only
#: then marks it ACTIVE (`app/services/autopilot.py:1083`). Refusing them would
#: break every Autopilot launch. COMPLETED is here because a finished sequence
#: must not silently take new people.
STOPPED_SEQUENCE_STATUSES: frozenset[SequenceStatus] = frozenset({
    SequenceStatus.PAUSED, SequenceStatus.COMPLETED})


class SequenceStopped(ValueError):
    """Raised when a paused or completed sequence is asked to enroll."""

    def __init__(self, sequence: Sequence) -> None:
        self.status = sequence.status
        super().__init__(
            f"sequence is {sequence.status.value}; resume it before enrolling leads")


def sequence_is_stopped(sequence: Sequence) -> bool:
    """True when `sequence` must neither enroll nor send (GAP-LV-08)."""
    return sequence.status in STOPPED_SEQUENCE_STATUSES


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# Send window (lead timezone, business hours, weekend skip)
# --------------------------------------------------------------------------


def lead_timezone(lead: Lead) -> str:
    """The lead's IANA zone: recorded, else resolved from its own location,
    else the strategy's region / the account's zone / the deployment default
    (app/services/lead_timezone.py -- never written back on read)."""
    from app.services import lead_timezone as lead_tz  # noqa: PLC0415

    return lead_tz.resolve(lead)[0]


def next_window_slot(dt: datetime, tz_name: str,
                     window: tuple[int, int, bool] | None = None) -> datetime:
    """Earliest instant >= dt inside the send window (returned in UTC).

    `window` is (start_hour, end_hour, skip_weekends) from a resolved
    compliance rule (Feature 8); None is the deployment baseline. The caller
    must not pass an empty window -- compliance_rules.Effective.window_empty.
    """
    tz = ZoneInfo(tz_name)
    local = dt.astimezone(tz)
    if window is None:
        window = (settings.send_window_start_hour, settings.send_window_end_hour,
                  settings.send_window_skip_weekends)
    start_h, end_h, skip_weekends = window

    for _ in range(14):  # never loops more than two weeks
        if not send_days.is_closed(local.weekday(), skip_weekends):
            if local.time() < time(start_h):
                local = local.replace(hour=start_h, minute=0, second=0, microsecond=0)
                return local.astimezone(timezone.utc)
            if time(start_h) <= local.time() < time(end_h):
                return local.astimezone(timezone.utc)
        # past today's window (or weekend): next day at window start
        local = (local + timedelta(days=1)).replace(
            hour=start_h, minute=0, second=0, microsecond=0
        )
    raise RuntimeError("could not find a send window slot within 14 days")


def in_send_window(dt: datetime, tz_name: str,
                   window: tuple[int, int, bool] | None = None) -> bool:
    return next_window_slot(dt, tz_name, window) <= dt


# --------------------------------------------------------------------------
# Daily caps + warm-up
# --------------------------------------------------------------------------


#: F03 Deliverability Autopilot: the stepped new-mailbox ramp. Each entry is
#: (from this many days after the mailbox's FIRST send, at most this many
#: sends a day). From RAMP_SCHEDULE_DAYS on there is no extra ceiling -- the
#: linear ramp and the daily cap still apply. Applied only with the Autopilot on.
RAMP_SCHEDULE: tuple[tuple[int, int], ...] = ((0, 10), (7, 20), (14, 30), (21, 40))
RAMP_SCHEDULE_DAYS = 28


def ramp_ceiling(days_since_first_send: int) -> int | None:
    """The stepped ceiling for a mailbox this many days into sending, or None
    once it has graduated."""
    if days_since_first_send >= RAMP_SCHEDULE_DAYS:
        return None
    ceiling = RAMP_SCHEDULE[0][1]
    for from_day, per_day in RAMP_SCHEDULE:
        if days_since_first_send >= from_day:
            ceiling = per_day
    return ceiling


def first_send_date(session: Session, sender_ref: str) -> date | None:
    """The UTC date of the first message Vectorae sent from this mailbox."""
    first = session.execute(
        select(func.min(Message.sent_at)).where(
            Message.sender_ref == sender_ref,
            Message.status.in_([MessageStatus.SENT, MessageStatus.BOUNCED]),
            Message.sent_at.is_not(None),
        )
    ).scalar_one()
    if first is None:
        return None
    if isinstance(first, str):  # SQLite aggregate over a DateTime column
        first = datetime.fromisoformat(first)
    if first.tzinfo is not None:
        first = first.astimezone(timezone.utc)
    return first.date()


def daily_allowance(account: GmailAccount, on_date: date, cap: int | None = None, *,
                    stepped: bool = False, first_sent_on: date | None = None) -> int:
    """Warm-up ramp: start low, add the increment each day, cap at the
    configured daily cap. Day 0 = the day the account was connected.
    `cap` (Feature 8 compliance rule) can only lower the ceiling.

    `stepped` (F03 Autopilot) additionally applies RAMP_SCHEDULE counted from
    `first_sent_on` -- the first day the mailbox actually sent, or `on_date`
    for a mailbox that never has (it is new however long ago it was
    connected). Combined by min(): it can only lower the allowance."""
    connected = account.created_at.date() if account.created_at else on_date
    age_days = max(0, (on_date - connected).days)
    ramped = settings.gmail_warmup_start_sends + settings.gmail_warmup_daily_increment * age_days
    ceiling = settings.gmail_daily_cap if cap is None else min(cap, settings.gmail_daily_cap)
    allowance = min(ceiling, ramped)
    if stepped:
        anchor = first_sent_on or on_date
        step = ramp_ceiling(max(0, (on_date - anchor).days))
        if step is not None:
            allowance = min(allowance, step)
    return allowance


def ramp_allowance(session: Session, account: GmailAccount, on_date: date,
                   cap: int | None = None, *, autopilot: bool = False) -> int:
    """daily_allowance with the Autopilot's stepped ramp when it is on -- the
    one place the send path, the health refresh and the stats page get
    today's cap from, so the number shown is the number enforced."""
    if not autopilot:
        return daily_allowance(account, on_date, cap)
    return daily_allowance(account, on_date, cap, stepped=True,
                           first_sent_on=first_send_date(session, str(account.id)))


def sends_today(session: Session, sender_ref: str, now: datetime) -> int:
    day_start = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return session.execute(
        select(func.count(Message.id)).where(
            Message.sender_ref == sender_ref,
            Message.status == MessageStatus.SENT,
            Message.sent_at >= day_start,
        )
    ).scalar_one()


def allowance_left(session: Session, account: GmailAccount, now: datetime,
                   cap: int | None = None, *, autopilot: bool = False) -> int:
    return ramp_allowance(session, account, now.astimezone(timezone.utc).date(), cap,
                          autopilot=autopilot) - sends_today(session, str(account.id), now)


# --------------------------------------------------------------------------
# WhatsApp daily cap + warm-up (M4 Chunk 3) — same defer-never-drop rule
# --------------------------------------------------------------------------


def whatsapp_sends_today(session: Session, now: datetime) -> int:
    day_start = now.astimezone(timezone.utc).replace(hour=0, minute=0,
                                                     second=0, microsecond=0)
    return session.execute(
        select(func.count(Message.id)).where(
            Message.channel == ChannelType.WHATSAPP,
            Message.status == MessageStatus.SENT,
            Message.sent_at >= day_start,
        )
    ).scalar_one()


def whatsapp_daily_allowance(session: Session, on_date: date, cap: int | None = None) -> int:
    """Warm-up ramp for the WhatsApp number, anchored to the date of the
    FIRST WhatsApp message ever sent (there is no per-user account row
    like Gmail's — one business number per deployment)."""
    first_sent = session.execute(
        select(func.min(Message.sent_at)).where(
            Message.channel == ChannelType.WHATSAPP,
            Message.status == MessageStatus.SENT,
        )
    ).scalar_one()
    ceiling = (settings.whatsapp_daily_cap if cap is None
               else min(cap, settings.whatsapp_daily_cap))
    if first_sent is None:
        return min(ceiling, settings.whatsapp_warmup_start_sends)
    first_date = first_sent.date() if isinstance(first_sent, datetime) else on_date
    age_days = max(0, (on_date - first_date).days)
    ramped = (settings.whatsapp_warmup_start_sends
              + settings.whatsapp_warmup_daily_increment * age_days)
    return min(ceiling, ramped)


def whatsapp_allowance_left(session: Session, now: datetime, cap: int | None = None) -> int:
    return whatsapp_daily_allowance(
        session, now.astimezone(timezone.utc).date(), cap
    ) - whatsapp_sends_today(session, now)


# --------------------------------------------------------------------------
# Enrollment lifecycle
# --------------------------------------------------------------------------


def enroll_leads(
    session: Session,
    sequence: Sequence,
    lead_statuses: list[LeadStatus] | None = None,
    now: datetime | None = None,
    lead_ids=None,
    skipped: dict[str, int] | None = None,
) -> int:
    """Enroll matching leads and schedule their step-1 message. Idempotent:
    already-enrolled leads are skipped (unique constraint backs this).

    `lead_ids` (Autopilot launch) narrows the candidates to those leads; every
    other rule below still applies to them. None = every matching lead, as
    before.

    A first step by EMAIL skips the leads app/services/lead_hygiene.py refuses.
    They are logged, and counted by reason into `skipped` when one is given;
    a corrected lead is enrolled the next time."""
    now = now or _now()
    lead_statuses = lead_statuses or [LeadStatus.VERIFIED]
    not_enrollable = sorted(LeadStatus(s).value for s in lead_statuses
                            if LeadStatus(s) not in ENROLLABLE_STATUSES)
    if not_enrollable:
        raise ValueError(f"lead status(es) {', '.join(not_enrollable)} cannot be enrolled; "
                         f"allowed: {', '.join(sorted(s.value for s in ENROLLABLE_STATUSES))}")
    if sequence_is_stopped(sequence):
        # GAP-LV-08: a paused sequence used to enroll perfectly happily, so
        # "pause" was a label, not a control. Checked before any work.
        raise SequenceStopped(sequence)
    steps = sorted(sequence.steps, key=lambda s: s.step_no)
    if not steps:
        raise ValueError("sequence has no steps")

    # The address the FIRST step needs. Feature Group 5: a sequence that opens
    # on LinkedIn needs a profile URL, not an email -- a lead Apollo found no
    # email for is still reachable. Likewise a sequence that opens on WhatsApp
    # (or an AI call) needs a phone number: a phone-only lead is reachable
    # there, and an email-only lead is not (it would be enrolled only to be
    # stopped at its first send for want of an address).
    first_channel = steps[0].effective_channel(sequence)
    if first_channel is ChannelType.LINKEDIN:
        address = Lead.linkedin_url.isnot(None)
    elif first_channel in (ChannelType.WHATSAPP, ChannelType.PHONE):
        address = Lead.phone.isnot(None)
    else:
        address = Lead.email.isnot(None)
    # Local business mode, Part B -- SAFETY GUARD: the two audiences never mix.
    # A customer (win-back) sequence enrolls only the business's imported,
    # opted-in customers (any status but removed/disqualified -- they are not
    # email-verified prospects); every other sequence never enrolls them. The
    # send path re-checks this (local_business.customer_send_block).
    from app.services import local_business  # noqa: PLC0415

    customers = getattr(sequence, "audience", None) == local_business.AUDIENCE_CUSTOMERS
    if customers:
        who = (Lead.source == local_business.CUSTOMER_SOURCE,
               Lead.status.not_in((LeadStatus.DROPPED, LeadStatus.DISQUALIFIED)))
    else:
        who = (Lead.status.in_(lead_statuses),
               Lead.source != local_business.CUSTOMER_SOURCE)
    query = select(Lead).where(
        Lead.strategy_id == sequence.strategy_id,
        *who,
        address,
    )
    if lead_ids is not None:
        wanted = list(lead_ids)
        if not wanted:
            return 0
        query = query.where(Lead.id.in_(wanted))
    # Priority: bulk-imported leads first (they represent intent the user
    # explicitly provided), then LinkedIn connections (warmer channel), then
    # all others ordered by creation time.
    query = query.order_by(
        case((Lead.source == "bulk_import", 0), else_=1),
        case((Lead.linkedin_connection_status == "connected", 0), else_=1),
        Lead.created_at.asc(),
    )
    leads = session.execute(query).scalars().all()

    enrolled = 0
    enrolled_ids: list = []
    existing = {
        e.lead_id for e in session.execute(
            select(SequenceEnrollment).where(SequenceEnrollment.sequence_id == sequence.id)
        ).scalars()
    }
    # F05 Guardrails Studio: the owning account's exclusion lists. None when
    # the feature is off -- then this loop is exactly what it was.
    from app.services import guardrails  # noqa: PLC0415

    guard_owner = guardrails.active_owner(session, sequence.strategy_id)
    from app.services import lead_hygiene  # noqa: PLC0415

    hygiene = first_channel is ChannelType.EMAIL and lead_hygiene.enabled(session)
    unfit: dict[str, int] = {} if skipped is None else skipped
    for lead in leads:
        if lead.id in existing or is_suppressed(session, lead.email, lead.phone,
                                                linkedin=lead.linkedin_url):
            continue
        if guard_owner is not None and guardrails.exclusion_for_lead(
                session, lead, user_id=guard_owner) is not None:
            continue
        problem = lead_hygiene.problem(lead) if hygiene else None
        if problem is not None:
            unfit[problem] = unfit.get(problem, 0) + 1
            continue
        # Part 1 Feature 3: the plan this prospect was enrolled INTO, frozen
        # here. Editing the sequence later must not retroactively turn a
        # completed enrollment into an incomplete one.
        enrollment = SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id,
                                        planned_steps=len(steps))
        session.add(enrollment)
        session.flush()
        _schedule_step_message(session, sequence, enrollment, lead, steps[0], base_time=now)
        enrolled += 1
        enrolled_ids.append(lead.id)
    session.commit()
    if unfit:
        logger.info("enroll: leads not fit for a first email strategy=%s sequence=%s %s",
                    sequence.strategy_id, sequence.id, unfit)

    # Part 1 Feature 2: F-P-T-A is scored AT ENROLLMENT, because that is the
    # moment the four questions become actionable -- and it runs AFTER the
    # commit above, so a scoring failure can never undo an enrollment that
    # already succeeded. Leads already carrying a score are left alone.
    from app.services import fpta_scoring  # noqa: PLC0415

    # Not for customers: F-P-T-A is a B2B prospect score (a model call about
    # the person); a consumer's own-customer record is never profiled.
    if not customers:
        fpta_scoring.score_for_enrollment(session, enrolled_ids, now=now)
    return enrolled


def stop_enrollment(session: Session, enrollment: SequenceEnrollment, reason: str,
                    now: datetime | None = None, *, commit: bool = True) -> None:
    """HARD STOP. Cancels every pending message. Irreversible by design —
    a stopped enrollment can never send again.

    Part 1 Feature 3: also records WHEN it stopped and WHAT KIND of stop it
    was. The category is decided here, at write time, so a call site that
    invents a new reason lands in `other` and is logged — rather than
    silently widening the "dropped without a decision" bucket that the
    completion metric reports.

    "Pending" is send_holds.pending_clause(): scheduled, being sent, waiting
    in the human review queue (AWAITING_REVIEW) or held by a send-time guard.
    A held message used to survive the stop: it was never sent (approval or
    release re-runs the gates, which refuse a stopped enrollment), but it sat
    in the review queue as if a decision were still needed. Its review is
    closed here too (send_review.close_for_cancelled).
    """
    from app.services import sequence_completion  # noqa: PLC0415

    now = now or _now()
    enrollment.status = EnrollmentStatus.STOPPED
    enrollment.stop_reason = reason
    enrollment.stopped_at = now
    enrollment.stop_category = sequence_completion.categorize(reason)
    _cancel_pending(session, enrollment, f"enrollment stopped: {reason}", now)
    if commit:   # commit=False: the caller commits it with its own change
        session.commit()


def _cancel_pending(session: Session, enrollment: SequenceEnrollment, note: str,
                    now: datetime) -> int:
    """Cancel this enrollment's pending messages (send_holds.pending_clause:
    scheduled, sending, in the review queue, or guard-held) and close their
    pending reviews. Changes nothing else. Does not commit. Returns the count."""
    from app.services import send_holds, send_review  # noqa: PLC0415

    pending = session.execute(
        select(Message).where(
            Message.sequence_id == enrollment.sequence_id,
            Message.lead_id == enrollment.lead_id,
            send_holds.pending_clause(),
        )
    ).scalars().all()
    for msg in pending:
        msg.status = MessageStatus.CANCELLED
        msg.error = note
    send_review.close_for_cancelled(session, [msg.id for msg in pending], note=note, now=now)
    return len(pending)


#: On a waiting message whose person is out of office or has a meeting coming.
PAUSED_ERROR_PREFIX = "paused for this person: "


def pause_enrollment(session: Session, enrollment: SequenceEnrollment,
                     until: datetime) -> None:
    """Soft pause (out-of-office): pending messages move past `until`, and
    say so."""
    enrollment.status = EnrollmentStatus.PAUSED
    enrollment.paused_until = until
    lead = session.get(Lead, enrollment.lead_id)
    pending = session.execute(
        select(Message).where(
            Message.sequence_id == enrollment.sequence_id,
            Message.lead_id == enrollment.lead_id,
            Message.status == MessageStatus.SCHEDULED,
        )
    ).scalars().all()
    for msg in pending:
        msg.scheduled_at = next_window_slot(until, lead_timezone(lead))
        msg.error = (f"{PAUSED_ERROR_PREFIX}they are out of office or have a meeting coming "
                     f"up; waits until {until.date().isoformat()}")
    session.commit()


def _clear_pause_reason(session: Session, enrollment: SequenceEnrollment) -> None:
    """The pause is over, so its text must not outlive it. Does not commit."""
    session.execute(
        update(Message)
        .where(Message.sequence_id == enrollment.sequence_id,
               Message.lead_id == enrollment.lead_id,
               Message.status == MessageStatus.SCHEDULED,
               Message.error.startswith(PAUSED_ERROR_PREFIX, autoescape=True))
        .values(error=None))


def resume_due_enrollments(session: Session, now: datetime | None = None) -> int:
    now = now or _now()
    due = session.execute(
        select(SequenceEnrollment).where(
            SequenceEnrollment.status == EnrollmentStatus.PAUSED,
            SequenceEnrollment.paused_until <= now,
        )
    ).scalars().all()
    for e in due:
        e.status = EnrollmentStatus.ACTIVE
        e.paused_until = None
        _clear_pause_reason(session, e)
    session.commit()
    return len(due)


def _schedule_step_message(
    session: Session,
    sequence: Sequence,
    enrollment: SequenceEnrollment,
    lead: Lead,
    step: SequenceStep,
    base_time: datetime,
) -> Message:
    """Create the SCHEDULED message row for a step (body rendered at send
    time; the send task persists it before transmitting)."""
    from app.services import send_time, send_windows  # noqa: PLC0415

    channel = step.effective_channel(sequence)
    window = send_time.resolved_window(session, lead, channel, sequence.strategy)
    # Only a window that opens Saturday is applied here; every other one is
    # applied by the placement below and again at send time, as before.
    opens_saturday = window is not None and window[2] == send_days.SUNDAY_ONLY
    when = next_window_slot(base_time + timedelta(days=step.delay_days if step.step_no > 1 else 0),
                            lead_timezone(lead), window if opens_saturday else None)
    earliest = when     # before any placement: the floor a model slot may not go under
    # Autopilot launch / best time to send (docs/features/autopilot-launch.md):
    # with best_time_scheduling_enabled on (default), move the step to the best
    # slot in the prospect's local time at or after `when` -- never earlier,
    # bounded by the send-time horizon. Flag off: `when` unchanged.
    # A COLD OPENER is held for a better slot only briefly: its delay is the
    # whole of the wait a prospect experiences, while a later step is already
    # serving its own delay_days (docs/features/time-to-first-meeting.md).
    horizon = send_time.first_touch_horizon(session) if step.step_no == 1 else None
    when = send_time.place(session, sequence.strategy, lead, channel, when,
                           window=window, spread_key=lead.id, now=base_time,
                           horizon=horizon)
    # Feature Group 3: with smart send time on, hold the step for the
    # campaign's next top engagement window (bounded; a no-op otherwise). A
    # person's own override window wins over it.
    if not send_time.override_windows(sequence.strategy):
        when = send_windows.next_smart_slot(session, sequence.strategy, when,
                                            lead_timezone(lead), spread_key=lead.id,
                                            max_delay=horizon)
    msg = Message(
        sequence_id=sequence.id,
        lead_id=lead.id,
        # M4 Chunk 3: the step's channel wins; NULL falls back to the
        # sequence's channel (all M3 sequences behave exactly as before).
        channel=channel,
        step_no=step.step_no,
        template=step.template,
        variant=step.variant,
        whatsapp_kind=step.whatsapp_kind,
        whatsapp_template_id=step.whatsapp_template_id,
        status=MessageStatus.SCHEDULED,
        scheduled_at=when,
    )
    session.add(msg)
    session.commit()
    _apply_model_slot(session, sequence, lead, msg, channel, earliest, base_time)
    return msg


def _apply_model_slot(session: Session, sequence: Sequence, lead: Lead, msg: Message,
                      channel, earliest: datetime, now: datetime) -> None:
    """Run Pipeline v2 (docs/features/run-pipeline-v2-lead-send-slot.md): let
    a model move the time a step was JUST queued for, inside the limits the
    scheduler already has. Behind `lead_send_slot_model_enabled` (default
    off): off = one settings read and the message is exactly as queued.

    AFTER the message is committed, on purpose. The model call is metered and
    the meter commits the session, so asked earlier it would commit the
    caller's half-built work (an enrollment with no message). Asked here, a
    crash or a failure at any point leaves the message at the scheduler's own
    time, which is a valid one.

    The model's time is USED only when lead_send_slot.propose accepted it
    (`model_within_limits`): not before the step's earliest time, not past
    the horizon, inside the permitted hours in the lead's zone, inside the
    account's own window, and with mailbox room when it changes the day. Any
    other answer keeps the scheduler's time -- not lead_send_slot's re-derived
    baseline, the time already stored. Only `scheduled_at` of a message still
    SCHEDULED is written. No send-time gate is added, removed or consulted
    here (R-L1): every one still runs on the message when it is due.
    Never raises."""
    from app.services import lead_send_slot  # noqa: PLC0415

    if not lead_send_slot.model_enabled(session):
        return
    try:
        message_id = msg.id
        slot = lead_send_slot.propose(session, sequence.strategy, lead, channel, earliest,
                                      step_no=msg.step_no, now=now, use_model=True)
        if slot.basis != lead_send_slot.BASIS_MODEL:
            return
        session.execute(
            update(Message)
            .where(Message.id == message_id, Message.status == MessageStatus.SCHEDULED,
                   Message.sent_at.is_(None))
            .values(scheduled_at=slot.when)
            .execution_options(synchronize_session=False))
        session.commit()
        session.refresh(msg)
    except Exception as exc:  # noqa: BLE001 -- the scheduler's time stands
        logger.warning("lead send slot: kept the scheduler's time for message %s (%s)",
                       getattr(msg, "id", None), type(exc).__name__)
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass


def schedule_next_step(session: Session, message: Message, now: datetime,
                       counts_as_sent: bool = True) -> Message | None:
    """After a successful send: schedule the following step, or complete
    the enrollment when there is none.

    `counts_as_sent=False` is the SKIP path (app/services/sequence_engine
    ::skip_message): the sequence advances, but the prospect did not receive
    that step, so it must not count towards Feature 3's completion.
    """
    enrollment = session.execute(
        select(SequenceEnrollment).where(
            SequenceEnrollment.sequence_id == message.sequence_id,
            SequenceEnrollment.lead_id == message.lead_id,
        )
    ).scalar_one()
    # Only ADVANCING counts: a transient failure that re-sends the same step
    # arrives here once, when the step finally lands.
    if counts_as_sent and message.step_no > enrollment.current_step:
        enrollment.steps_sent = (enrollment.steps_sent or 0) + 1
    enrollment.current_step = message.step_no

    sequence = session.get(Sequence, message.sequence_id)
    next_steps = [s for s in sequence.steps if s.step_no > message.step_no]
    if enrollment.status is not EnrollmentStatus.ACTIVE:
        session.commit()
        return None
    if not next_steps:
        enrollment.status = EnrollmentStatus.COMPLETED
        enrollment.completed_at = now
        _flag_if_all_skipped(session, enrollment)
        session.commit()
        return None
    step = min(next_steps, key=lambda s: s.step_no)
    lead = session.get(Lead, message.lead_id)
    return _schedule_step_message(session, sequence, enrollment, lead, step, base_time=now)


def skip_message(session: Session, message: Message,
                 reason: str, now: datetime) -> Message | None:
    """M4 Chunk 3 engine rule: mark a message SKIPPED (with the reason,
    e.g. 'skipped_no_optin') and advance the sequence to its NEXT step —
    a lead without WhatsApp opt-in loses the WhatsApp touch, not the whole
    sequence. Returns the next scheduled message, if any."""
    message.status = MessageStatus.SKIPPED
    message.error = reason
    session.commit()
    logger.info("message %s skipped: %s (lead %s)",
                message.id, reason, message.lead_id)
    # Part 1 Feature 3: a skipped step advances the sequence but was never
    # received, so it does not count towards completion.
    return schedule_next_step(session, message, now=now, counts_as_sent=False)


def _flag_if_all_skipped(session: Session, enrollment: SequenceEnrollment) -> None:
    """An enrollment that completed without a single successful send —
    every step skipped — is flagged for user attention via stop_reason
    (visible in the campaign overview); typical cause: an all-WhatsApp
    sequence and a lead who never opted in."""
    statuses = session.execute(
        select(Message.status).where(
            Message.sequence_id == enrollment.sequence_id,
            Message.lead_id == enrollment.lead_id,
        )
    ).scalars().all()
    if statuses and all(st is MessageStatus.SKIPPED for st in statuses):
        from app.services import sequence_completion  # noqa: PLC0415

        enrollment.stop_reason = "completed_all_skipped_needs_attention"
        enrollment.stop_category = sequence_completion.ALL_STEPS_SKIPPED


# --------------------------------------------------------------------------
# Compliant email assembly (chunk 3)
# --------------------------------------------------------------------------


def make_unsubscribe_token(lead_id: uuid.UUID, email: str | None = None) -> str:
    """The token in every email's unsubscribe link. It also carries the
    recipient address (encrypted, like the rest of the token), so an
    unsubscribe still reaches the suppression list after the lead -- or the
    whole sending account -- has been erased (docs/features/gdpr-erasure.md)."""
    payload = {"lead_id": str(lead_id), "purpose": "unsubscribe"}
    if email:
        payload["to"] = email.strip().lower()
    return crypto.encrypt_link_json(payload)     # a delivered link: see app/core/crypto.py


def parse_unsubscribe_payload(token: str) -> tuple[uuid.UUID, str | None]:
    """(lead id, recipient address or None for tokens minted before 2026-10-11)."""
    data = crypto.decrypt_link_json(token)
    if data.get("purpose") != "unsubscribe":
        raise ValueError("not an unsubscribe token")
    return uuid.UUID(data["lead_id"]), (data.get("to") or None)


def parse_unsubscribe_token(token: str) -> uuid.UUID:
    return parse_unsubscribe_payload(token)[0]


def compliance_footer(unsubscribe_url: str, postal_line: str | None = None) -> str:
    """The visible footer: the sender's postal address, then the unsubscribe
    link. The address is, in order: `postal_line` when passed; the one the
    send path set for this campaign (account_profile.footer_address: the
    client's, else the account's); else the deployment's
    `settings.sender_identity` -- which is what a caller with no strategy and
    an account with no address on file get, exactly as before.

    The postal line is always ONE line of plain text: whatever arrives is
    folded onto one line, so nothing in it can add a footer line."""
    from app.services import account_profile  # noqa: PLC0415

    return (
        "\n\n--\n"
        f"{account_profile.footer_line(postal_line)}\n"
        f"Don't want these emails? Unsubscribe instantly: {unsubscribe_url}"
    )


def build_compliant_email(lead: Lead, subject: str, body: str, *,
                          postal_line: str | None = None) -> tuple[str, str, dict, str]:
    """Returns (subject, body_with_footer, headers, token). Headers carry
    RFC 8058 one-click unsubscribe.

    `postal_line`: the postal address for the footer and the CASL notice.
    The send path does not pass it -- it sets the campaign's address with
    account_profile.footer_address around this call (see compliance_footer
    for the order); with neither, both use the deployment string."""
    from app.services import link_domains  # noqa: PLC0415

    # In the send path the token was minted, and its link opened, before this
    # render (unsubscribe_gate.preflight); anywhere else it is minted here.
    token = link_domains.current_token(lead) or make_unsubscribe_token(lead.id, lead.email)
    # settings.recipient_link_base, NOT public_base_url: recipient links move
    # to the deployment's own domain independently of the OAuth redirect URIs
    # public_base_url pins (app/config.py (link_base_url)). The sender's own
    # link host, when it has a verified one, comes first.
    url = f"{link_domains.current_base() or settings.recipient_link_base}/unsubscribe/{token}"
    headers = {
        "List-Unsubscribe": f"<{url}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }
    # Feature Group 9: GDPR / UK and CASL recipients get the notice their
    # regime asks for (right to object / sender + unsubscribe route).
    from app.services import compliance_audit  # noqa: PLC0415

    notice = compliance_audit.region_notice(lead, postal_line=postal_line)
    if notice:
        body = f"{body}\n\n{notice}"
    return subject, body + compliance_footer(url, postal_line), headers, token


# --------------------------------------------------------------------------
# Unsubscribe + bounce handling (shared by endpoint, send task, replies)
# --------------------------------------------------------------------------


def _enrollments_for_lead(session: Session, lead_id: uuid.UUID) -> list[SequenceEnrollment]:
    return session.execute(
        select(SequenceEnrollment).where(SequenceEnrollment.lead_id == lead_id)
    ).scalars().all()


def stop_live_enrollments(session: Session, lead_id: uuid.UUID, reason: str,
                          now: datetime | None = None, *, commit: bool = True) -> int:
    """stop_enrollment() every LIVE (active or paused) enrollment of
    `lead_id`. Returns how many were stopped. Commits unless commit=False
    (then the caller commits it in the same transaction as its own change --
    the CRM bulk patch, gaps-sweep-2 review L4).

    A COMPLETED enrollment keeps its status: it received every step, and
    overwriting it as STOPPED would move it from "completed" to "stopped
    early" in the completion metric (gaps-sweep-2 review M2). Anything still
    pending on it (a Reply Copilot answer, a re-engagement touch, a held
    message) is cancelled all the same, with the reason. STOPPED ones are left
    as they are."""
    now = now or _now()
    stopped = 0
    for enrollment in _enrollments_for_lead(session, lead_id):
        if enrollment.status in (EnrollmentStatus.ACTIVE, EnrollmentStatus.PAUSED):
            stop_enrollment(session, enrollment, reason=reason, now=now, commit=False)
            stopped += 1
        elif enrollment.status is EnrollmentStatus.COMPLETED:
            _cancel_pending(session, enrollment, f"lead status: {reason}", now)
    if commit:
        session.commit()
    return stopped


def stop_for_status(session: Session, lead: Lead, *, reason: str | None = None,
                    now: datetime | None = None, commit: bool = True) -> int:
    """The ONE rule every lead-status writer applies after setting a status:
    a status in STOPPING_STATUSES stops every live enrollment of the lead (and
    so cancels its pending messages). Any other status is a no-op. `reason`
    overrides status_stop_reason() (crm_sync passes "crm_<provider>").
    Returns how many enrollments were stopped."""
    if lead.status not in STOPPING_STATUSES:
        return 0
    return stop_live_enrollments(session, lead.id,
                                 reason or status_stop_reason(lead.status), now=now,
                                 commit=commit)


def _outcome(session: Session, lead: Lead, event: OutcomeEvent,
             message_id: uuid.UUID | None = None, meta: dict | None = None,
             channel: str = "email") -> None:
    session.add(Outcome(lead_id=lead.id, message_id=message_id, event=event,
                        channel=channel, meta_json=meta or {}))


def unsubscribe_lead(session: Session, lead: Lead, source: str,
                     message_id: uuid.UUID | None = None,
                     channel: str = "email") -> None:
    """One action for BOTH the unsubscribe click and an
    unsubscribe_request reply: instant suppression + hard stop.

    Part 1 Feature 9: the per-channel suppression that used to live here is
    now `consent.suppress_everywhere`, for two reasons. It also revokes
    WHATSAPP -- which this function did not, so an unsubscribe by email left
    `whatsapp_opted_in` True and the next WhatsApp step went out anyway. And
    it writes the consent ledger, so "when did they tell you to stop, and
    what did you do about it?" has an answer that outlives the lead row.
    """
    from app.services import consent  # noqa: PLC0415

    consent.suppress_everywhere(session, lead, source=source,
                                reason=f"unsubscribed_{source}",
                                detail=f"unsubscribed via {source} on {channel}")
    _outcome(session, lead, OutcomeEvent.UNSUBSCRIBED, message_id,
             {"source": source}, channel=channel)
    session.commit()
    for enrollment in _enrollments_for_lead(session, lead.id):
        if enrollment.status is not EnrollmentStatus.STOPPED:
            stop_enrollment(session, enrollment, reason="unsubscribed")
    session.commit()
    # Email network: the address leaves every account's email contacts now,
    # not at the next weekly refresh. After the commits above; never raises.
    from app.services import email_network  # noqa: PLC0415

    email_network.purge_address(session, lead.email)
    if source != "link":        # app/api/unsubscribe.py records those, with its verdict
        from app.services import unsubscribe_events as events  # noqa: PLC0415

        # A person's own words (a reply, a STOP, a request on a call) or the
        # owner acting for them. After the commits above; never raises.
        spoken = source.endswith(("reply", "_stop", "_request"))
        events.record(session, lead=lead, message_id=message_id, verdict=events.HUMAN,
                      method=events.REPLY if spoken else events.MANUAL,
                      reasons=[f"source_{source}"], commit=True)


def is_policy_class_bounce(status: str | None) -> bool:
    """True for an RFC 3463 enhanced mail-system status code whose SUBJECT
    digit (the second number of class.subject.detail) is 7 -- Security or
    Policy Status, e.g. Microsoft's `5.7.708` "poor sender reputation".

    That digit is OUR standing with the receiving server, not the recipient:
    a bad address is class X.1.y (Addressing Status), a full or disabled
    mailbox is X.2.y. Only a code this function returns True for may be
    routed to `record_policy_rejection` instead of `record_bounce` --
    GAP-OUT-25: Exchange can accept a send (202) and refuse it downstream
    for this reason, and the recipient did nothing to deserve being dropped
    or counted toward the campaign's bounce rate for it.

    No status at all (a bounce with no parseable DSN, or a channel that
    never carries one) returns False: treating an UNKNOWN code as
    reputation-safe would be a guess, not evidence, so it falls back to the
    existing hard-bounce handling unchanged."""
    if not status:
        return False
    parts = status.strip().split(".")
    if len(parts) != 3:
        return False
    return parts[1].strip() == "7"


#: Why a message to an address that already bounced is cancelled, and why its
#: enrollment stops ("bounced..." is counted as a bounce by sequence_completion).
BOUNCED_BEFORE_ERROR_PREFIX = "address bounced before: "
STOP_BOUNCED_BEFORE = "bounced_address"


def bounced_before(session: Session, owner_id: uuid.UUID | None, lead: Lead) -> bool:
    """Has an email this account sent to this ADDRESS come back for good?

    `record_bounce` drops the lead it was about and nothing else, so the same
    address held as another lead, in another strategy, was written to again
    (finding 8). Owner-scoped (R-C4) and NOT a suppression: the person asked
    for nothing, and another account may hold a better record of them.

    A refusal about OUR standing (record_policy_rejection) is a different
    event and does not count; nor does a notice whose own code says the
    failure is temporary (4.x.x), nor a bounce of an address the lead has
    since had corrected.
    """
    address = (lead.email or "").strip().lower()
    if owner_id is None or not address:
        return False
    rows = session.execute(
        select(Outcome.meta_json, Message.unsubscribe_token)
        .join(Lead, Lead.id == Outcome.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .outerjoin(Message, Message.id == Outcome.message_id)
        .where(Product.user_id == owner_id,
               Outcome.event == OutcomeEvent.BOUNCED, Outcome.channel == "email",
               func.lower(func.trim(Lead.email)) == address)
    ).all()
    for meta, token in rows:
        status = str((meta or {}).get("status") or "")
        if status.startswith("4.") or is_policy_class_bounce(status):
            continue
        if _token_address(token) in (None, address):
            return True
    return False


def _token_address(token: str | None) -> str | None:
    """The address an email was really sent to, read from its own unsubscribe
    link; None when it has none or it cannot be read any more."""
    if not token:
        return None
    try:
        return parse_unsubscribe_payload(token)[1]
    except Exception:  # noqa: BLE001 -- an unreadable token says nothing
        return None


def record_bounce(session: Session, lead: Lead, message: Message | None = None,
                  meta: dict | None = None, channel: str = "email") -> None:
    """Bounce: outcome + stop + drop lead + campaign bounce-rate check."""
    if message is not None:
        message.status = MessageStatus.BOUNCED
    lead.status = LeadStatus.DROPPED
    _outcome(session, lead, OutcomeEvent.BOUNCED,
             message.id if message else None, meta, channel=channel)
    session.commit()
    for enrollment in _enrollments_for_lead(session, lead.id):
        if enrollment.status is not EnrollmentStatus.STOPPED:
            stop_enrollment(session, enrollment, reason="bounced")
    strategy = session.get(Strategy, lead.strategy_id)
    check_bounce_rate(session, strategy)


def record_policy_rejection(session: Session, lead: Lead,
                            message: Message | None = None,
                            meta: dict | None = None, channel: str = "email") -> None:
    """GAP-OUT-25: a delivery-status notice refused the send for OUR sender
    reputation or policy standing (`is_policy_class_bounce`), not a bad
    recipient address. Unlike `record_bounce`: the lead is NOT dropped, its
    enrollments are NOT stopped, and the campaign's bounce rate does not
    count it -- the lead did nothing to warrant any of that. The message is
    still marked honestly as not delivered (REJECTED_DOWNSTREAM, never
    SENT), and a DELIVERY_REJECTED outcome records the failure for
    visibility. Not auto-retried: the send already left the building and a
    resend would face the same reputation problem."""
    if message is not None:
        message.status = MessageStatus.REJECTED_DOWNSTREAM
    _outcome(session, lead, OutcomeEvent.DELIVERY_REJECTED,
             message.id if message else None, meta, channel=channel)
    session.commit()


def check_bounce_rate(session: Session, strategy: Strategy) -> bool:
    """Auto-pause the whole campaign above the threshold (config), once at
    least BOUNCE_MIN_SENDS messages have been sent. Returns True if paused."""
    sent = session.execute(
        select(func.count(Message.id))
        .join(Lead, Lead.id == Message.lead_id)
        .where(Lead.strategy_id == strategy.id,
               Message.status.in_([MessageStatus.SENT, MessageStatus.BOUNCED]))
    ).scalar_one()
    if sent < settings.bounce_min_sends:
        return False
    bounced = session.execute(
        select(func.count(Outcome.id))
        .join(Lead, Lead.id == Outcome.lead_id)
        .where(Lead.strategy_id == strategy.id, Outcome.event == OutcomeEvent.BOUNCED)
    ).scalar_one()
    rate = bounced / sent
    # Feature 8: the workspace's compliance rule may lower the threshold,
    # never raise it past the deployment baseline.
    from app.services import compliance_rules  # noqa: PLC0415

    threshold = compliance_rules.bounce_threshold(session, strategy)
    if rate > threshold and strategy.campaign_state == CAMPAIGN_ACTIVE:
        strategy.campaign_state = CAMPAIGN_PAUSED_BOUNCE
        strategy.campaign_pause_reason = (
            f"bounce rate {rate:.1%} exceeded {threshold:.1%} "
            f"({bounced}/{sent}) — human review required"
        )
        session.commit()
        logger.warning("campaign paused for strategy %s: %s",
                       strategy.id, strategy.campaign_pause_reason)

        # The owner has to know: an auto-paused campaign sends nothing until a
        # human resumes it. dispatch() never raises, so the pause stands even
        # if the push fails.
        from app.services import notifications  # noqa: PLC0415

        owner = notifications.owner_of_strategy(session, strategy)
        if owner is not None:
            notifications.dispatch(
                notifications.notify_campaign_paused(owner, strategy.id)
            )
            # Feature Group 4: Slack ("campaign auto-paused") + webhooks;
            # push=False because the M7 push above already went.
            from app.workers import notification_tasks  # noqa: PLC0415

            notification_tasks.enqueue_event(
                owner, "campaign_paused", push=False, title="Campaign auto-paused",
                body=strategy.campaign_pause_reason or "Bounce rate over the limit.",
                deep_link=f"/campaigns?strategy={strategy.id}",
                data={"strategyId": str(strategy.id)},
                webhook_payload={"strategy_id": str(strategy.id), "trigger": "bounce_rate",
                                 "reason": strategy.campaign_pause_reason,
                                 "bounce_rate": round(rate, 4)},
            )
        else:
            logger.warning("strategy %s has no resolvable owner - no pause "
                           "notification", strategy.id)
        return True
    return False


# --------------------------------------------------------------------------
# Engagement Hub (Feature 4) — a pending meeting pauses outreach
# --------------------------------------------------------------------------
#
# WHY PAUSE AND NOT STOP
# The M3 rule is that a booked meeting is a hard stop (see the module
# docstring, and app/api/webhooks.py where the Calendly path applies it). That
# is right for Calendly, where Vectorae finds out a meeting exists and nothing
# ever tells it the meeting fell through: a link the invitee cancels produces a
# separate `invitee.canceled` delivery that may or may not arrive, so treating
# the booking as terminal is the safe reading.
#
# A booking made on Vectorae's OWN calendar is different. We own the row. We
# know the moment it is cancelled, because the cancellation is a request to
# this API. So the honest state is PAUSED -- "do not send while a meeting is
# pending" -- and a cancelled meeting puts the lead back into the sequence
# where it left off, instead of stranding a warm lead in a state the engine
# defines as irreversible.
#
# stop_enrollment stays exactly as it is and keeps its irreversibility. This is
# an additional state, not a weakening of that one.

MEETING_PAUSE_REASON = "meeting_pending"

# How long after a meeting ends before the sequence is allowed to resume on
# its own. A day, because the useful outcome of a call is recorded by a human
# within a day of it happening (won, lost, replied), and any of those already
# stops the enrollment through the existing rules. This timer only matters for
# the call nobody wrote up -- and there, resuming outreach a full day later is
# better than never touching the lead again.
MEETING_PAUSE_GRACE = timedelta(days=1)


def pause_for_meeting(session: Session, lead: Lead,
                      until: datetime | None = None,
                      now: datetime | None = None) -> int:
    """Pause every ACTIVE enrollment for `lead` while a meeting is pending.

    Returns how many were paused. Never touches STOPPED enrollments -- a lead
    who unsubscribed and later booked through a colleague's link must not have
    their outreach quietly resurrected by this.

    `until` defaults to one day after `now`; callers that know the meeting's
    end time pass end + MEETING_PAUSE_GRACE, so the resume sweep
    (resume_due_enrollments, already run on every dispatch tick) picks the
    lead back up on its own if nothing else happened.
    """
    now = now or _now()
    until = until or (now + MEETING_PAUSE_GRACE)
    paused = 0
    for enrollment in _enrollments_for_lead(session, lead.id):
        if enrollment.status is not EnrollmentStatus.ACTIVE:
            continue
        pause_enrollment(session, enrollment, until=until)
        enrollment.stop_reason = MEETING_PAUSE_REASON
        paused += 1
    session.commit()
    if paused:
        logger.info("paused %d enrollment(s) for lead %s until %s "
                    "(meeting pending)", paused, lead.id, until.isoformat())
    return paused


def resume_after_meeting_cancelled(session: Session, lead: Lead,
                                   now: datetime | None = None) -> int:
    """Undo pause_for_meeting when the meeting is cancelled.

    Only resumes enrollments THIS feature paused -- the stop_reason check is
    what keeps a cancelled meeting from also un-pausing an out-of-office pause
    that has nothing to do with it, which would send into an inbox the engine
    has been told is unattended.
    """
    now = now or _now()
    resumed = 0
    for enrollment in _enrollments_for_lead(session, lead.id):
        if enrollment.status is not EnrollmentStatus.PAUSED:
            continue
        if enrollment.stop_reason != MEETING_PAUSE_REASON:
            continue
        enrollment.status = EnrollmentStatus.ACTIVE
        enrollment.paused_until = None
        enrollment.stop_reason = None
        # The pause pushed every scheduled message out to `paused_until`.
        # Pulling them back to the next send window is what makes "resume"
        # mean resume rather than "resume, tomorrow".
        pending = session.execute(
            select(Message).where(
                Message.sequence_id == enrollment.sequence_id,
                Message.lead_id == enrollment.lead_id,
                Message.status == MessageStatus.SCHEDULED,
            )
        ).scalars().all()
        for msg in pending:
            msg.scheduled_at = next_window_slot(now, lead_timezone(lead))
        _clear_pause_reason(session, enrollment)
        resumed += 1
    session.commit()
    return resumed
