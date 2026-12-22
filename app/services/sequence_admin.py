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
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.plans import SEQUENCE_STEP_CAP, check_plan_quantity, check_send_channel
from app.db.models import (
    AutopilotLaunch,
    ChannelType,
    EnrollmentStatus,
    Message,
    MessageStatus,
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

    def __init__(self, findings: list[dict], *, what: str = "the new step(s)") -> None:
        self.findings = findings
        # `what` names what was actually refused. remove_step and
        # reorder_steps pass their own wording: a renumbered step is neither
        # new nor edited, and calling it "new" sent the reader looking for a
        # step that does not exist.
        super().__init__(f"The pre-send review blocks {what}: " + "; ".join(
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
# Changing a sequence's SHAPE: removing and reordering steps
# (docs/features/sequence-step-shape-editing.md)
# --------------------------------------------------------------------------
#
# WHY THESE TWO ARE GATED AND append_steps IS NOT
#     `Message.step_no` is a plain int with NO foreign key to
#     `sequence_steps` (`app/db/models.py` (Message)). The body is rendered at
#     SEND time: `outreach_tasks._step_of` re-reads the LIVE `SequenceStep`
#     by (sequence_id, step_no) and only falls back to the message's own
#     `template` snapshot when no such row exists. So RENUMBERING a step
#     while a message is queued against the old number silently rewrites what
#     that prospect receives -- a message queued as step 3 would render from
#     whatever step holds number 3 after the change. That is a wrong email to
#     a real person, not a cosmetic bug.
#
#     The no-reply sweep keys on `Message.step_no` too
#     (`app/workers/outreach_tasks.py`, `_next_followup_step` /
#     `check_followup_due_impl`): with the step row gone it falls back to a
#     hard-coded 72 h with follow-up re-enabled, and `send_followup_impl`
#     INVENTS a model-written auto-DM for a step number that no longer
#     exists. `uq_messages_live_first_touch` (`app/db/models.py`) also
#     arbitrates first touches on (lead_id, channel, step_no).
#
#     Hence the rule: CONTENT may be edited at any status (update_step,
#     which only rewrites words a renderer reads fresh), and SHAPE may be
#     changed only while no mail is at stake. Appending is unaffected --
#     it moves no existing step, so no queued message changes meaning.
#
# WHAT THE GATE IS NOT: A TRANSACTION BOUNDARY
#     `require_editable_shape` is a CHECK, not a lock. It is read at the top
#     of each operation and re-read before the commit (`_recheck_shape`),
#     which narrows the check-then-act window to the commit itself but does
#     NOT close it: a transaction that commits a pending message after the
#     re-read is not seen. `_recheck_shape`'s docstring records the bound on
#     the residual harm and why a lock is not used here (M-99: the enrolment
#     path commits per lead, and production is Neon's pooled endpoint).


class ShapeLocked(ValueError):
    """Remove/reorder refused: mail is at stake. Carries .sent and .pending."""

    def __init__(self, *, sent: int, pending: int) -> None:
        self.sent = sent
        self.pending = pending
        parts = []
        if sent:
            parts.append(f"has already sent {sent} message(s)")
        if pending:
            parts.append(f"has {pending} message(s) still to go out")
        super().__init__(
            "Steps cannot be removed or reordered because this sequence "
            + " and ".join(parts) + ": a queued message records its step by number only, "
            "so renumbering would change what a prospect receives. The brief, variant, "
            "delays and follow-up settings are still editable at any status, and steps "
            "can still be appended to the end.")


class LastStep(ValueError):
    """Refused: that is the only remaining step, and a sequence needs one."""

    def __init__(self) -> None:
        super().__init__("a sequence must keep at least one step; this is the only one "
                         "left. Delete the sequence instead, or edit this step's brief.")


class StepOrderInvalid(ValueError):
    """Refused: `order` is not a permutation of the sequence's step numbers."""

    def __init__(self, *, order: list[int], existing: list[int]) -> None:
        self.order = order
        self.existing = existing
        super().__init__(
            f"order must name every step of this sequence exactly once. This sequence's "
            f"steps are {sorted(existing)}; the order given was {list(order)}.")


def pending_count(db: Session, sequence_id: uuid.UUID) -> int:
    """How many of the sequence's messages are still to go out -- SCHEDULED,
    SENDING, AWAITING_REVIEW, or held by a copy guard. One definition, the
    send path's own (`app/services/send_holds.py` (pending_clause)), so this
    gate and the dispatcher cannot drift apart about what "pending" means."""
    from app.services import send_holds  # noqa: PLC0415

    return len(db.execute(
        select(Message.id).where(Message.sequence_id == sequence_id,
                                 send_holds.pending_clause())
    ).scalars().all())


def require_editable_shape(db: Session, sequence: Sequence) -> tuple[int, int]:
    """Raise ShapeLocked unless the sequence has sent nothing and has nothing
    pending. See the section comment above for why this is not advisory.

    Returns the two counts it read (both 0 when it does not raise), so the
    caller can re-read them before it commits -- see `_recheck_shape`.
    """
    sent = sent_count(db, sequence.id)
    pending = pending_count(db, sequence.id)
    if sent or pending:
        raise ShapeLocked(sent=sent, pending=pending)
    return sent, pending


def _recheck_shape(db: Session, sequence: Sequence, before: tuple[int, int]) -> None:
    """Re-read `sent_count` and `pending_count` after the renumbering has been
    flushed and BEFORE the commit; raise ShapeLocked if either has moved.

    WHY THIS EXISTS. `require_editable_shape` runs at the top of
    `remove_step` / `reorder_steps`; the renumbering, the blocking review and
    the commit all happen after it. Without this re-read that is a
    check-then-act window of milliseconds to tens of milliseconds in which
    another transaction can schedule a message against the OLD numbering,
    which the renumber then silently changes the meaning of (the section
    comment above says why that is a wrong email to a real person). With it,
    an interleaving becomes a REFUSAL that changes nothing instead.

    WHAT IT DOES NOT DO. It NARROWS the window; it does not close it. A
    transaction that commits its own pending row AFTER this re-read and
    before (or during) our commit is still not seen, and nothing here
    serialises the two. The residual harm is bounded rather than excluded:
    the only concurrent creator of a pending row on a sequence with nothing
    sent is `sequence_engine.enroll_leads`, which only ever schedules
    `steps[0]` -- `step_no = 1` -- and a step-1 row caught in the window
    renders from whatever is step 1 afterwards, which is what the user just
    asked for. Second-order effect, also not closed: such an enrollment is
    created with `planned_steps = len(old steps)` while `_bump_planned_steps`
    has already run, so its completion accounting is stale in the opposite
    direction to the removal's (see the spec).

    WHY NOT A LOCK. A row lock taken here does not survive the span:
    `sequence_engine.enroll_leads` commits after every lead (M-99), so a lock
    taken before it is released by the first lead's commit. And a
    session-level advisory lock is unsafe on this deployment -- production's
    `DATABASE_URL` is Neon's POOLED endpoint, so the lock can be taken on one
    backend and released on another (M-99 again, which is also why
    GAP-OUT-21 rejected `pg_try_advisory_xact_lock` on a committing span).
    Holding a transaction-scoped advisory lock on a separate connection for
    the whole operation is the durable fix and is a larger change than this
    one.
    """
    now = (sent_count(db, sequence.id), pending_count(db, sequence.id))
    if now != before:
        db.rollback()
        raise ShapeLocked(sent=now[0], pending=now[1])


def _ordered_steps(db: Session, sequence_id: uuid.UUID) -> list[SequenceStep]:
    return list(db.execute(
        select(SequenceStep).where(SequenceStep.sequence_id == sequence_id)
        .order_by(SequenceStep.step_no)).scalars().all())


def _renumber(db: Session, steps: list[SequenceStep], wanted: dict[uuid.UUID, int]) -> None:
    """Give each step in `steps` its number from `wanted`, in two passes.

    THE TRAP: UniqueConstraint("sequence_id", "step_no", name="sequence_step")
    (`app/db/models.py` (SequenceStep)) is NOT deferrable, so PostgreSQL
    checks it per statement -- a direct swap (3 -> 2 while 2 is still 2)
    raises before the second row moves. So every row that is moving goes to
    the NEGATIVE of its target first (-1 * new_no), which no real step_no can
    collide with because step numbers are 1-based everywhere in this codebase
    (creation refuses anything but 1..n, `app/api/sequences.py`), then to the
    final number. Negatives are used rather than new_no + 1000 because
    SEQUENCE_STEP_CAP could in principle be raised past an offset, while
    nothing will ever make a step number negative.
    """
    moving = [s for s in steps if wanted[s.id] != s.step_no]
    if not moving:
        return
    for step in moving:
        step.step_no = -1 * wanted[step.id]
    db.flush()
    for step in moving:
        step.step_no = wanted[step.id]
    db.flush()


def _bump_planned_steps(db: Session, sequence_id: uuid.UUID, total: int) -> int:
    """Set `planned_steps` to the sequence's new length for every running
    enrollment -- the same ONE write append_steps makes, for the same reason:
    left stale, `sequence_completion` judges an enrollment against a cadence
    that no longer exists. A REMOVAL LOWERS it, so an enrollment that has
    already had `total` steps now reads as having received every step it is
    enrolled into; that is the deliberate reading (see the spec). A finished
    enrollment keeps its snapshot; NULL stays NULL.

    Returns how many rows were updated.
    """
    return db.execute(update(SequenceEnrollment).where(
        SequenceEnrollment.sequence_id == sequence_id,
        SequenceEnrollment.status.in_(_RUNNING),
        SequenceEnrollment.planned_steps.is_not(None),
    ).values(planned_steps=total),
        execution_options={"synchronize_session": False}).rowcount or 0


def _refuse_customer_audience(sequence: Sequence) -> None:
    if sequence.audience == "customers":
        # Creation applies a legal guard to a win-back sequence (owner-written
        # copy, no automatic follow-up); refused here rather than half-applied,
        # exactly as append_steps refuses it.
        raise StepInvalid("steps cannot be reshaped on a customer (win-back) sequence")


def _delays(db: Session, sequence_id: uuid.UUID) -> list[dict]:
    """The sequence's per-step `delay_days` as it now STANDS, in step order.

    Reported because `delay_days` travels WITH its step: a reorder moves the
    numbers and leaves every delay on the step that carried it. The default
    cadence is 0/3/4, so `order=[3, 1, 2]` stores [(1, 4), (2, 0), (3, 3)] --
    the old step 3's 4 days lands on step 1, where it is harmlessly IGNORED
    (`app/services/sequence_engine.py` -- `step.delay_days if step.step_no > 1
    else 0`), but the old step 1's **0** lands on step 2, where it IS
    honoured: touch 2 is then scheduled `base_time + 0 days` after touch 1,
    i.e. two cold emails to one prospect in the same send window.

    Renumbering the delays alongside the steps would silently rewrite the
    user's own numbers, which is a PRODUCT DECISION and is not taken here
    (R-C1). So the consequence is made visible instead: the route, the
    connector tool and the UI all get these numbers back, and
    `_warn_about_a_zero_delay` logs the dangerous case.
    """
    return [{"step_no": s.step_no, "delay_days": s.delay_days}
            for s in _ordered_steps(db, sequence_id)]


def _warn_about_a_zero_delay(sequence: Sequence, delays: list[dict]) -> None:
    """WARNING when a step above 1 is left with `delay_days == 0`: that is a
    follow-up due the instant the touch before it sends."""
    zeros = [d["step_no"] for d in delays
             if d["step_no"] > 1 and not d["delay_days"]]
    if zeros:
        logger.warning(
            "sequence_reorder_zero_delay sequence_id=%s steps=%s delay_days=0 "
            "effect=a follow-up is due in the same send window as the touch before it",
            sequence.id, zeros)


def _changed_numbers(renumbered: dict[str, int]) -> set[int]:
    """The step numbers to re-review: ONLY the steps whose NUMBER changed.

    `adversarial_review.content_hash` hashes `step_no` alongside `template`
    (`app/services/adversarial_review.py` (content_hash)), so a step whose
    number moved has a changed hash and must be re-reviewed -- while a step
    that did not move was already reviewed under the number it still has.

    The first version passed EVERY surviving number, so a pre-existing
    blocked brief on a step nobody touched refused the whole operation, with
    a message that called it a "new" step. `append_steps` pins the opposite
    rule for its own path
    (`tests/test_sequence_append_steps.py::
    test_an_existing_steps_finding_does_not_freeze_the_cadence_again`), so the
    two sibling operations disagreed with nothing saying why. Existing steps
    stay the launch gate's business, as `_blocking_findings` says.
    """
    return set(renumbered.values())


def remove_step(db: Session, sequence: Sequence, step_no: int, *,
                commit: bool = True) -> dict:
    """Delete one step and renumber the survivors to a contiguous 1..n.

    Raises ShapeLocked (mail at stake), StepInvalid (no such step, or a
    win-back sequence), LastStep, StepConflict or StepReviewBlocked.
    Contiguity is this repo's own invariant: creation refuses a gap
    (`app/api/sequences.py`, "steps must be numbered 1..n with no gaps") and
    `sequence_engine.schedule_next_step` walks the numbers in order.
    """
    counted = require_editable_shape(db, sequence)
    _refuse_customer_audience(sequence)
    steps = _ordered_steps(db, sequence.id)
    victim = next((s for s in steps if s.step_no == step_no), None)
    if victim is None:
        raise StepInvalid(f"step {step_no}: not found")
    if len(steps) == 1:
        raise LastStep()

    survivors = [s for s in steps if s.id != victim.id]
    wanted = {s.id: i for i, s in enumerate(survivors, start=1)}
    renumbered = {str(s.step_no): wanted[s.id] for s in survivors
                  if wanted[s.id] != s.step_no}
    db.delete(victim)
    db.flush()
    try:
        _renumber(db, survivors, wanted)
    except IntegrityError:
        db.rollback()
        raise StepConflict() from None
    db.refresh(sequence)

    total = len(survivors)
    # Only the renumbered survivors (see _changed_numbers). Removing the LAST
    # step renumbers nobody, so nothing is re-reviewed.
    blocked = _blocking_findings(db, sequence, _changed_numbers(renumbered))
    if blocked:
        db.rollback()
        raise StepReviewBlocked(blocked, what="step(s) whose number changed")
    updated = _bump_planned_steps(db, sequence.id, total)
    delays = _delays(db, sequence.id)
    _warn_about_a_zero_delay(sequence, delays)
    # The gate again, on the renumbered state and before the commit: an
    # interleaved send becomes a refusal rather than a silent renumber.
    _recheck_shape(db, sequence, counted)
    summary = {
        "sequence_id": str(sequence.id), "name": sequence.name,
        "status": sequence.status.value, "removed_step_no": step_no,
        "step_count": total, "renumbered": renumbered, "delays": delays,
        "enrollments_updated": updated,
    }
    if commit:
        db.commit()
    return summary


def reorder_steps(db: Session, sequence: Sequence, order: list[int], *,
                  commit: bool = True) -> dict:
    """Renumber the sequence's steps so that `order[0]` becomes step 1.

    `order` is the EXISTING step numbers in their desired new order, and must
    name every one of them exactly once (StepOrderInvalid otherwise) -- a
    partial order would leave the sequence's numbering ambiguous.

    Raises ShapeLocked (mail at stake), StepInvalid (a win-back sequence),
    StepOrderInvalid, StepConflict or StepReviewBlocked.
    """
    counted = require_editable_shape(db, sequence)
    _refuse_customer_audience(sequence)
    steps = _ordered_steps(db, sequence.id)
    existing = [s.step_no for s in steps]
    if sorted(order) != sorted(existing):
        raise StepOrderInvalid(order=order, existing=existing)

    by_no = {s.step_no: s for s in steps}
    wanted = {by_no[old].id: new for new, old in enumerate(order, start=1)}
    mapping = {str(old): new for new, old in enumerate(order, start=1)}
    try:
        _renumber(db, steps, wanted)
    except IntegrityError:
        db.rollback()
        raise StepConflict() from None
    db.refresh(sequence)

    # Only the steps that MOVED (see _changed_numbers): their
    # adversarial_review.content_hash changed because it hashes step_no
    # alongside template, so a rule that reads step 1 (the opener) now reads
    # different words. A step left on its own number was already reviewed
    # there, and refusing on it froze a cadence over a brief nobody touched.
    moved = _changed_numbers({str(old_no): new_no
                              for old_no, new_no in mapping.items()
                              if int(old_no) != new_no})
    blocked = _blocking_findings(db, sequence, moved)
    if blocked:
        db.rollback()
        raise StepReviewBlocked(blocked, what="step(s) whose number changed")
    total = len(steps)
    updated = _bump_planned_steps(db, sequence.id, total)
    delays = _delays(db, sequence.id)
    _warn_about_a_zero_delay(sequence, delays)
    # The gate again, on the renumbered state and before the commit: see
    # `_recheck_shape`, including why a lock is not used here.
    _recheck_shape(db, sequence, counted)
    summary = {
        "sequence_id": str(sequence.id), "name": sequence.name,
        "status": sequence.status.value, "step_count": total,
        "mapping": mapping, "delays": delays, "enrollments_updated": updated,
    }
    if commit:
        db.commit()
    return summary


# --------------------------------------------------------------------------
# Campaign duration (sequence-campaign-duration)
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Manual pause / resume (GAP-LV-15, docs/features/sequence-pause.md)
# --------------------------------------------------------------------------
#: The statuses a person may pause. COMPLETED is absent on purpose: it is
#: final (`end_expired_campaigns` writes it when a campaign's deadline has
#: passed) and `app/api/email_network.py` and
#: `app/services/doctor_pipeline_health.py` both read `!= COMPLETED` to mean
#: "still live", so making it resumable would need auditing both.
PAUSABLE_STATUSES: frozenset[SequenceStatus] = frozenset({
    SequenceStatus.DRAFT, SequenceStatus.PENDING_APPROVAL, SequenceStatus.ACTIVE})


class PauseRefused(ValueError):
    """Pause/resume refused. Carries .status (the status that refused it),
    .action ("pause" or "resume") and .code (the API error code)."""

    #: ONE code for both directions, not `cannot_pause` / `cannot_resume`.
    #: ERRORS.md section 3 registers only the first backticked code per table
    #: row (`check_agent_config.py` (app_error_codes)), so two codes need two
    #: rows, and ERRORS.md sits exactly on its 200-line budget with no prose
    #: left to rewrap. Raising that budget to fit this change would be
    #: loosening a check to make my own work pass. Nothing is lost: the
    #: endpoint called (`/pause` or `/resume`) and the tool name already say
    #: which direction refused, and `message` names the status and the reason.
    CODE = "sequence_pause_refused"

    def __init__(self, *, status: SequenceStatus, action: str,
                 reason: str | None = None) -> None:
        self.status = status
        self.action = action
        self.code = self.CODE
        super().__init__(reason or f"Status is {status.value}")


def _restored_status(sequence: Sequence) -> SequenceStatus:
    """The status `resume_sequence` puts back, from `paused_from_status`.

    Refuses rather than guesses when the column holds nothing usable (a row
    paused before migration 0139, a hand-edited row, a downgrade/upgrade
    cycle). There is no safe default: ACTIVE would start sending and DRAFT
    sends too -- `draft` is deliberately outside STOPPED_SEQUENCE_STATUSES
    because Autopilot enrolls into a DRAFT sequence and only then marks it
    ACTIVE -- so a guess here mails people. Failing closed makes it the
    operator's explicit decision instead.
    """
    raw = (sequence.paused_from_status or "").strip()
    try:
        status = SequenceStatus(raw)
    except ValueError:
        status = None
    if status not in PAUSABLE_STATUSES:
        raise PauseRefused(
            status=sequence.status, action="resume",
            reason="This sequence does not record the status it was paused "
                   "from, so resuming it would be a guess about whether it "
                   "may send. Set its status deliberately instead.")
    return status


def pause_sequence(db: Session, sequence: Sequence, *, commit: bool = True) -> dict:
    """Stop ONE sequence sending and enrolling, reversibly (GAP-LV-15).

    Writes `SequenceStatus.PAUSED`, which the GAP-LV-08 gate already honours:
    `sequence_engine.enroll_leads` raises SequenceStopped and
    `app/workers/outreach_tasks.py` returns `sequence_paused` for a message
    that is already queued. No send-path code is added or changed (R-L1) --
    this supplies the writer the gate has been waiting for.

    Queued mail is LEFT QUEUED, not cancelled: that is what makes the pause
    reversible, and the send path says so at its own gate. `held` reports how
    much is being held back so the caller can say what the pause is worth.

    The prior status goes to `paused_from_status` so `resume_sequence` can put
    it back verbatim -- see migration 0139 for why resuming to ACTIVE would be
    an approval bypass rather than a restore.
    """
    if sequence.status not in PAUSABLE_STATUSES:
        raise PauseRefused(status=sequence.status, action="pause")
    held = pending_count(db, sequence.id)
    sequence.paused_from_status = sequence.status.value
    sequence.status = SequenceStatus.PAUSED
    if commit:
        db.commit()
    return {"status": SequenceStatus.PAUSED.value,
            "paused_from_status": sequence.paused_from_status,
            "held": held}


def resume_sequence(db: Session, sequence: Sequence, *, commit: bool = True) -> dict:
    """Undo `pause_sequence`: put back the status it was paused from.

    `released` is how many still-pending messages the sequence may now send --
    the same count `pause_sequence` reported as `held`, re-read, because mail
    can have been queued or cancelled while it was paused.
    """
    if sequence.status is not SequenceStatus.PAUSED:
        raise PauseRefused(status=sequence.status, action="resume")
    back = _restored_status(sequence)
    sequence.status = back
    sequence.paused_from_status = None
    released = pending_count(db, sequence.id)
    if commit:
        db.commit()
    return {"status": back.value, "released": released}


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


def release_copy_holds(session: Session, sequence_id: uuid.UUID, step_no: int,
                       *, now: datetime | None = None) -> int:
    """Make due NOW the queued messages of one step that a COPY guard parked;
    returns how many. Called when that step's brief is edited.

    A copy hold (generated_copy_guard) moves the message a day out and says
    "edit the step brief". Without this the edit fixed nothing until the day
    had passed. Only a message still SCHEDULED and carrying one of those
    prefixes moves: a follow-up waiting for its own date carries none, so
    nobody is written to early.

    Not a send and not a bypass (R-L1): the body is rendered again from the new
    brief and every send-time check runs again, the same copy guards included,
    so a brief that is still wrong is simply held again. The caller owns the
    sequence check (R-C4) and the commit."""
    from app.services import generated_copy_guard as guard  # noqa: PLC0415

    prefixes = (guard.ATTACHMENT_ERROR_PREFIX, guard.RESEARCH_ERROR_PREFIX,
                guard.SIGNOFF_ERROR_PREFIX, guard.PLACEHOLDER_ERROR_PREFIX,
                guard.SENDER_MATCH_ERROR_PREFIX)
    now = now or datetime.now(timezone.utc)
    released = session.execute(
        update(Message)
        .where(Message.sequence_id == sequence_id, Message.step_no == step_no,
               Message.status == MessageStatus.SCHEDULED, Message.scheduled_at > now,
               or_(*(Message.error.startswith(p, autoescape=True) for p in prefixes)))
        .values(scheduled_at=now, error=None)
        .execution_options(synchronize_session=False)
    ).rowcount
    if released:
        logger.info("copy holds released sequence=%s step=%s count=%s",
                    sequence_id, step_no, released)
    return released
