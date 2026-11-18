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

Ownership is the caller's job: the route and the connector tool both resolve
the sequence against the signed-in user first (R-C4).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import (
    AutopilotLaunch,
    Message,
    Sequence,
    SequenceEnrollment,
    SequenceReview,
    SequenceStep,
)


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
