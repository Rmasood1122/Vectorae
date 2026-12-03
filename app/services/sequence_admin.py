"""Deleting a sequence, with the two things that make it safe.

WHY THIS EXISTS
    GAP-LV-06 left three `active` email sequences named "Outreach" on one
    strategy, all enrolling the same lead. Nothing in the product could remove
    one: `app/api/sequences.py` had no DELETE route, the connector had no
    tool, and no script did it either. The only lever was `pause_campaign`,
    which stops the whole strategy.

    Deleting a sequence takes its outreach history with it. The four child
    tables -- `sequence_steps`, `sequence_enrollments`, `messages` and
    `sequence_reviews` -- all declare
    `ForeignKey("sequences.id", ondelete="CASCADE")`, but that DB-level rule
    is NOT what runs for a plain `db.delete(sequence)`: SQLAlchemy sees the
    ORM relationships first and tries to NULL the children's `sequence_id`,
    which those NOT NULL columns refuse. (Found by
    `tests/test_sequence_delete.py` on its first run:
    `NOT NULL constraint failed: messages.sequence_id`.) Adding
    `passive_deletes=True` to the relationships would hand the job back to the
    database, but that changes the model for every other caller, so the
    children are deleted explicitly here instead -- scoped to this operation,
    and visible in the code rather than resting on a rule the ORM bypasses.

    Two guards make the deletion acceptable:

    1. A sequence that has SENT anything is refused. Those message rows are
       the record of what was mailed, to whom and when -- what an unsubscribe
       or a CAN-SPAM question is answered from. Losing them to a tidy-up is
       not a trade worth offering, so the caller is told to pause it instead.
       `sent_at` is the test, not `status`: a message that was SENT and later
       bounced is still mail that left the building.

    2. The id is cleared from every `AutopilotLaunch.sequences_json` that
       names it. Autopilot reads that id back with `db.get(Sequence, ...)`
       and uses the result without a None check
       (`app/services/autopilot.py`), so deleting a sequence it tracks would
       crash the sweep for that strategy on its next run. Clearing the entry
       makes Autopilot build a fresh sequence for the channel instead.

APPENDING STEPS (append_steps, docs/features/sequence-append-steps.md)
    The way out of a cadence frozen by guard 1. Adding to the END is the one
    shape change that is safe on a live sequence: no existing step moves, and
    `sequence_engine.schedule_next_step` reads the steps live. An enrollment
    already COMPLETED is NOT re-activated.

Ownership is the caller's job: the route and the connector tool both resolve
the sequence against the signed-in user first (R-C4).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import ClassVar, Literal

from pydantic import ConfigDict, Field
from pydantic.dataclasses import dataclass
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.plans import SEQUENCE_STEP_CAP, check_plan_quantity, check_send_channel
from app.db.models import (
    AutopilotLaunch,
    ChannelType,
    EnrollmentStatus,
    Message,
    Sequence,
    SequenceEnrollment,
    SequenceReview,
    SequenceStatus,
    SequenceStep,
    Strategy,
    User,
    WhatsAppStepKind,
    WhatsAppTemplate,
    WhatsAppTemplateStatus,
)
from app.services.whatsapp_templates import TemplateError, _validate_variable_descriptions

logger = logging.getLogger(__name__)


class SequenceHasSentMail(ValueError):
    """Refused: the sequence holds the record of mail that was actually sent."""

    def __init__(self, sent: int) -> None:
        self.sent = sent
        super().__init__(
            f"this sequence has already sent {sent} message(s); deleting it would "
            f"destroy the record of what was sent. Pause it instead.")


def sent_count(db: Session, sequence_id: uuid.UUID) -> int:
    """How many of the sequence's messages actually left."""
    return len(db.execute(
        select(Message.id).where(Message.sequence_id == sequence_id,
                                 Message.sent_at.is_not(None))
    ).scalars().all())


def _detach_from_autopilot(db: Session, sequence_id: uuid.UUID) -> list[str]:
    """Remove `sequence_id` from every AutopilotLaunch that tracks it.

    Returns the channels cleared, so the caller can say so. Without this,
    Autopilot's next sweep resolves a dead id and fails on the None.
    """
    wanted = str(sequence_id)
    cleared: list[str] = []
    rows = db.execute(select(AutopilotLaunch)).scalars().all()
    for row in rows:
        mapping = dict(row.sequences_json or {})
        channels = [ch for ch, sid in mapping.items() if str(sid) == wanted]
        if not channels:
            continue
        for channel in channels:
            mapping.pop(channel, None)
            cleared.append(channel)
        row.sequences_json = mapping
        flag_modified(row, "sequences_json")
    return cleared


#: Child tables deleted with the sequence, children first. Each declares
#: ondelete="CASCADE", but the ORM would nullify instead -- see the module
#: docstring. A new table with a FK to sequences belongs in this tuple.
_CHILD_TABLES = (Message, SequenceEnrollment, SequenceReview, SequenceStep)


def delete_sequence(db: Session, sequence: Sequence, *, commit: bool = True) -> dict:
    """Delete `sequence` and its steps, enrollments, messages and reviews.

    Refuses a sequence that has sent mail (SequenceHasSentMail). Returns what
    went with it, so the caller can report rather than guess.
    """
    sent = sent_count(db, sequence.id)
    if sent:
        raise SequenceHasSentMail(sent)

    counts = {}
    for model in _CHILD_TABLES:
        counts[model.__tablename__] = len(db.execute(
            select(model.id).where(model.sequence_id == sequence.id)).scalars().all())

    detached = _detach_from_autopilot(db, sequence.id)
    summary = {
        "sequence_id": str(sequence.id),
        "name": sequence.name,
        "channel": sequence.channel.value,
        "status": sequence.status.value,
        "steps_deleted": counts["sequence_steps"],
        "enrollments_deleted": counts["sequence_enrollments"],
        "messages_deleted": counts["messages"],
        "reviews_deleted": counts["sequence_reviews"],
        "autopilot_channels_cleared": detached,
    }
    for model in _CHILD_TABLES:
        db.query(model).filter(model.sequence_id == sequence.id).delete(
            synchronize_session=False)
    db.delete(sequence)
    db.flush()
    if commit:
        db.commit()
    return summary


# --- Step rules shared by sequence creation and append_steps ---------------


class StepInvalid(ValueError):
    """A step breaks a shape rule. The message is written for the user (422)."""


def validate_step_channels(db: Session, steps, *, sequence_channel: ChannelType,
                           owner_id: uuid.UUID) -> None:
    """LinkedIn and AI-call rules. `steps` carry StepIn's fields; a LinkedIn
    step's `linkedin_action` is defaulted to `auto` in place."""
    from app.services import voice_twin  # noqa: PLC0415

    for s in steps:
        if (s.channel or sequence_channel) is ChannelType.LINKEDIN:
            s.linkedin_action = s.linkedin_action or "auto"
        elif s.linkedin_action is not None:
            raise StepInvalid(f"step {s.step_no}: linkedin_action is only valid on "
                              "LinkedIn steps")
    # Voice twin guard 2: an AI-call brief may not tell the assistant to hide
    # that it is an AI. This is voice_twin.refuse_concealment's own refusal,
    # built from its parts so the step number can lead the sentence.
    for s in steps:
        if (s.channel or sequence_channel) is ChannelType.PHONE:
            problems = voice_twin.concealment_problems(
                s.template, voice_twin.owner_names(db, owner_id))
            if problems:
                raise StepInvalid(f"step {s.step_no}: " + voice_twin.CONCEALMENT_REFUSAL.format(
                    labels=", ".join(problems)))


def validate_whatsapp_steps(db: Session, steps, *, sequence_channel: ChannelType) -> None:
    """M4 Chunk 3: every WhatsApp step is validated when it is saved. Its
    `whatsapp_kind` is defaulted to TEMPLATE in place."""
    for s in steps:
        if (s.channel or sequence_channel) is not ChannelType.WHATSAPP:
            if s.whatsapp_kind or s.whatsapp_template_id or s.variable_mapping:
                raise StepInvalid(f"step {s.step_no}: whatsapp_* fields are only "
                                  "valid on WhatsApp steps")
            continue
        s.whatsapp_kind = s.whatsapp_kind or WhatsAppStepKind.TEMPLATE
        if s.whatsapp_kind is WhatsAppStepKind.TEXT:
            if s.step_no == 1:
                raise StepInvalid(
                    f"step {s.step_no}: a free-form WhatsApp step cannot open a sequence — "
                    "free-form only sends inside a 24h customer-service window the LEAD "
                    "opens by messaging first. Use an approved template for the first "
                    "WhatsApp touch.")
            continue
        # TEMPLATE: a known, non-rejected template with a complete variable
        # mapping. Approval is re-verified at send time, so one still under
        # review may be referenced; it just won't send until approved.
        if s.whatsapp_template_id is None:
            raise StepInvalid(f"step {s.step_no}: cold WhatsApp steps must "
                              "reference a whatsapp_template_id")
        tmpl = db.get(WhatsAppTemplate, s.whatsapp_template_id)
        if tmpl is None:
            raise StepInvalid(f"step {s.step_no}: template not found")
        if tmpl.status is WhatsAppTemplateStatus.REJECTED:
            reason = tmpl.rejection_reason or "no reason given"
            raise StepInvalid(f"step {s.step_no}: template '{tmpl.name}' was REJECTED by "
                              f"Meta ({reason}) — edit and resubmit it first")
        expected = tmpl.variable_descriptions_json or {}
        must = (f"step {s.step_no}: variable_mapping must cover exactly the template's "
                f"variables {sorted(expected)}")
        try:
            slots = {int(n): "" for n in expected}
            _validate_variable_descriptions(slots, s.variable_mapping or expected)
        except TemplateError as exc:
            # The validator's own sentence, written by this codebase for the
            # user -- the only exception text echoed here, and allow-listed
            # by name in tests/test_gaps_sweep_2.py for that reason.
            raise StepInvalid(f"{must} — {exc}") from exc
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            # int() / shape errors: Python's own text is logged, never echoed
            # (gaps-sweep-2 review L7).
            logger.warning("sequence step %s: variable mapping check failed: %r",
                           s.step_no, exc)
            raise StepInvalid(must) from exc


# --- Appending steps to an existing sequence -------------------------------


#: Longest brief an appended step may carry. The connector's StepBrief and
#: update_step_brief read this too, so route and tool cannot drift apart.
STEP_BRIEF_MAX_CHARS = 4000


@dataclass(config=ConfigDict(extra="forbid"))
class NewStep:
    """One step to append (the route's body item; the connector builds it).
    Not StepIn: `step_no` cannot be passed, which makes this append-only."""

    template: str = Field(min_length=1, max_length=STEP_BRIEF_MAX_CHARS)
    variant: str = Field(default="A", max_length=20)
    delay_days: int = Field(default=3, ge=0, le=60)
    channel: ChannelType | None = None
    whatsapp_kind: WhatsAppStepKind | None = None
    whatsapp_template_id: uuid.UUID | None = None
    variable_mapping: dict[str, str] | None = None
    followup_enabled: bool = True
    followup_delay_hours: int = Field(default=72, ge=1, le=2160)
    linkedin_action: Literal["auto", "connect", "message", "inmail"] | None = None
    step_no: ClassVar[int] = 0  # not a field: set per instance by append_steps


class StepCapExceeded(ValueError):
    """Refused: the sequence would pass SEQUENCE_STEP_CAP, whatever the plan."""


class StepConflict(ValueError):
    """Refused: another append took the same step number first (409). The
    unique constraint on (sequence_id, step_no) is what decides the race."""

    def __init__(self) -> None:
        super().__init__("Another change added a step to this sequence at the same moment, "
                         "so nothing was added. Read the sequence again and retry.")


class StepReviewBlocked(ValueError):
    """Refused: the launch review's blocking rules fire on a new step."""

    def __init__(self, findings: list[dict]) -> None:
        self.findings = findings
        super().__init__("The pre-send review blocks the new step(s): " + "; ".join(
            f"step {f['step_no']}: {f['message']}" for f in findings))


#: Enrollments that have not finished: schedule_next_step advances an ACTIVE
#: one, and a PAUSED one (out-of-office hold) returns to ACTIVE by itself.
_RUNNING = (EnrollmentStatus.ACTIVE, EnrollmentStatus.PAUSED)


def _blocking_findings(db: Session, sequence: Sequence, new_nos: set[int]) -> list[dict]:
    """What the launch review would BLOCK on the new steps. It runs when
    leads are enrolled, so a step added later would reach in-flight
    enrollments unreviewed. Only its deterministic rules can block; they run
    here, with no model call. Existing steps stay the launch gate's business."""
    from app.services import adversarial_review, system_settings  # noqa: PLC0415

    if not system_settings.get(db, "sequence_review_enabled"):
        return []
    return [f for f in adversarial_review.rule_findings(db, sequence)
            if f["severity"] == adversarial_review.BLOCK and f.get("step_no") in new_nos]


def append_steps(db: Session, sequence: Sequence, steps: list[NewStep], *, owner: User,
                 commit: bool = True) -> dict:
    """Add `steps` after the sequence's last step, at any status. All or nothing.

    Raises StepInvalid, StepCapExceeded, plans.PlanLimitExceeded (steps or a
    channel), or StepConflict / StepReviewBlocked, which roll the session back. The limit is
    the PLAN's, not autopilot.MAX_STEPS: that bounds what Autopilot writes,
    and clamping a person's own edit to it undoes what the plan sells (M-73).

    No enrollment changes status and no message is scheduled; `enrollments`
    in the result counts who will receive the new steps and who will not.
    """
    if sequence.audience == "customers":
        # Creation applies a legal guard to a win-back sequence (owner-written
        # copy, no automatic follow-up); refused here rather than half-applied.
        raise StepInvalid("steps cannot be appended to a customer (win-back) sequence")
    last, existing = db.execute(
        select(func.max(SequenceStep.step_no), func.count(SequenceStep.id))
        .where(SequenceStep.sequence_id == sequence.id)).one()
    last = last or 0
    for offset, step in enumerate(steps, start=1):
        step.step_no = last + offset

    validate_step_channels(db, steps, sequence_channel=sequence.channel, owner_id=owner.id)
    validate_whatsapp_steps(db, steps, sequence_channel=sequence.channel)
    if last + len(steps) > SEQUENCE_STEP_CAP:
        raise StepCapExceeded(f"A sequence holds at most {SEQUENCE_STEP_CAP} steps. This one "
                              f"ends at step {last}, so {len(steps)} more would pass that.")
    total = existing + len(steps)
    check_plan_quantity(owner, "max_sequence_steps", total,
                        f"This sequence would have {total} steps.")
    for channel in sorted({(s.channel or sequence.channel).value for s in steps}):
        check_send_channel(owner, channel)

    for s in steps:
        db.add(SequenceStep(
            sequence_id=sequence.id, step_no=s.step_no, template=s.template,
            variant=s.variant, delay_days=s.delay_days, channel=s.channel,
            whatsapp_kind=s.whatsapp_kind, whatsapp_template_id=s.whatsapp_template_id,
            variable_mapping_json=s.variable_mapping, followup_enabled=s.followup_enabled,
            followup_delay_hours=s.followup_delay_hours, linkedin_action=s.linkedin_action))
    try:
        db.flush()
    except IntegrityError:
        # Two appends read the same last step; the constraint let one in.
        db.rollback()
        raise StepConflict() from None
    db.refresh(sequence)
    added = [s.step_no for s in steps]
    blocked = _blocking_findings(db, sequence, set(added))
    if blocked:
        db.rollback()
        raise StepReviewBlocked(blocked)

    # The ONE write to an enrollment: a running one is now enrolled into the
    # longer cadence. Left stale, sequence_completion would report one that
    # stopped between the old last step and the new one as having received
    # every step. A finished enrollment keeps its snapshot; NULL stays NULL.
    db.execute(update(SequenceEnrollment).where(
        SequenceEnrollment.sequence_id == sequence.id,
        SequenceEnrollment.status.in_(_RUNNING),
        SequenceEnrollment.planned_steps.is_not(None),
    ).values(planned_steps=total), execution_options={"synchronize_session": False})

    by_status = dict(db.execute(
        select(SequenceEnrollment.status, func.count(SequenceEnrollment.id))
        .where(SequenceEnrollment.sequence_id == sequence.id)
        .group_by(SequenceEnrollment.status)).all())
    summary = {
        "sequence_id": str(sequence.id), "name": sequence.name,
        "status": sequence.status.value, "added_step_nos": added, "step_count": total,
        "enrollments": {
            "continuing": sum(by_status.get(status, 0) for status in _RUNNING),
            "completed_not_resumed": by_status.get(EnrollmentStatus.COMPLETED, 0),
            "stopped": by_status.get(EnrollmentStatus.STOPPED, 0),
        },
    }
    if commit:
        db.commit()
    return summary


# --------------------------------------------------------------------------
# Campaign duration (sequence-campaign-duration)
# --------------------------------------------------------------------------


def end_expired_campaigns(db: Session, *, now: datetime | None = None) -> dict:
    """Beat sweep: every ACTIVE sequence whose `campaign_ends_at` has passed
    is marked COMPLETED.

    This is the first automatic writer of a stopped `Sequence.status`
    (GAP-LV-15 noted that nothing in app/, scripts/ or frontend/src ever set
    one). It deliberately reuses the existing GAP-LV-08 gate rather than
    inventing a new one: STOPPED_SEQUENCE_STATUSES already makes
    `sequence_engine.enroll_leads` raise SequenceStopped and makes
    outreach_tasks leave a still-queued message unsent (`sequence_completed`).
    `COMPLETED`, not `PAUSED`, because it is final (the deadline already
    passed; nothing resumes it) and two other call sites
    (app/api/email_network.py, app/services/doctor_pipeline_health.py) already
    test `!= SequenceStatus.COMPLETED` to mean "still live" -- PAUSED would
    need auditing both.

    A sequence with no `campaign_ends_at` (the default, NULL = no limit) is
    never touched, and this does not give a sequence a manual pause/resume
    control -- that is GAP-LV-15's own still-open question.
    """
    now = now or datetime.now(timezone.utc)
    ended = db.execute(
        select(Sequence).where(
            Sequence.status == SequenceStatus.ACTIVE,
            Sequence.campaign_ends_at.is_not(None),
            Sequence.campaign_ends_at <= now,
        )
    ).scalars().all()
    for sequence in ended:
        sequence.status = SequenceStatus.COMPLETED
    db.commit()

    if ended:
        from app.services import notifications  # noqa: PLC0415
        from app.workers import notification_tasks  # noqa: PLC0415

        for sequence in ended:
            strategy = db.get(Strategy, sequence.strategy_id)
            owner = notifications.owner_of_strategy(db, strategy)
            if owner is not None:
                notification_tasks.enqueue_event(
                    owner, "campaign_ended", title="Campaign ended",
                    body=f"“{sequence.name}” reached its campaign end "
                        "date and has stopped sending.",
                    deep_link=f"/campaigns?strategy={sequence.strategy_id}&tab=sequences",
                    data={"sequenceId": str(sequence.id),
                         "strategyId": str(sequence.strategy_id)},
                )
    return {"ended": len(ended), "sequence_ids": [str(s.id) for s in ended]}
