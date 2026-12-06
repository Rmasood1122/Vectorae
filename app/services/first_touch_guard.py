"""One cold opener per person per channel — the cross-sequence first-touch guard.

WHY THIS MODULE EXISTS
Nothing in the send path asked "has this person already been cold-opened?".
`outreach_tasks.send_message_impl`'s idempotency guards are per MESSAGE ROW
(`already_sent`, the SENDING claim), and `recipient_guards.person_block` asks
only whether the person may be contacted AT ALL: removed, suppressed,
excluded, departed, opted out. A lead enrolled in six sequences on one
strategy therefore held six independently-eligible step-1 rows, and every one
of them was allowed to send.

It is not hypothetical. On 2026-12-01 one lead received step 1 of
"Autopilot — Email" at 15:11:11Z and step 1 of "First Contact - Lead
Generation" at 15:13:18Z: two different cold openers, from two different
briefs, two minutes apart, from the same sending domain. A later audit found
142 leads on that strategy holding 2-5 pending first touches at an identical
timestamp, because `send_time` spreads leads by `spread_key=lead.id`, so every
sequence placed the same lead in the same minute.

WHAT IT DECIDES
Given a step-1 message about to send, has THIS LEAD already had a step-1
message on the SAME CHANNEL go out (or get claimed for sending)? If so this
one is redundant and is cancelled.

WHY SCOPED PER CHANNEL
An email opener and a LinkedIn assisted task are not the same approach and a
prospect receiving both is deliberate multi-channel, not a duplicate. Blocking
the email because a LinkedIn task exists would silently break every
multi-channel cadence.

WHY step_no == 1 ONLY
A follow-up is supposed to arrive after an earlier message; that is what makes
it a follow-up. Only the OPENER is the thing a person must not receive twice.

WHY origin IS NULL ONLY
A Reply Copilot answer and a re-engagement touch (`Message.origin`) are
replies to something the person did, not cold openers, and they legitimately
reach someone already contacted. Same test the lead-closed gate uses.

WHY IT CANCELS AND STOPS THE ENROLLMENT
Leaving the enrollment running would schedule step 2 -- written as a follow-up
("just following up", "one more thing") -- to a person who never received this
sequence's opener. That is precisely the defect fixed for rejected first
touches, where rejecting a sequence's first message STOPS the enrollment
rather than advancing it. The same reasoning applies here, so the same
disposition applies.

STOP_REASON carries the `suppressed_` prefix deliberately:
`sequence_completion.categorize` maps that prefix to SUPPRESSED, which is in
AUTHORISED. A stop reason outside that vocabulary is reported as an
*unauthorised* drop -- "the system decided" rather than a decision -- and this
stop is a decision.

THE RACE, NOW CLOSED STRUCTURALLY (migration 0124_first_touch_race)
`send_message_impl` claims a message by moving it to SENDING late (just before
transmission), ~400 lines after this guard runs. Two step-1 rows for one lead
dispatched CONCURRENTLY could therefore both pass this guard before either
claimed, and both send -- and concurrent dispatch is the NORMAL case here, not
a rare one, because `send_time` spreads by `spread_key=lead.id`, so every
sequence picks the same minute for the same lead. Counting SENDING as well as
SENT narrowed the window to one worker's own check-to-claim span but did not
close it; `CELERY_CONCURRENCY` being 1 closed it by CONFIGURATION, which
raising concurrency would silently undo.

Two halves now close it, and neither replaces this module -- it stays the
DECIDER, they only move the decision to the last possible instant:

1. `INDEX_NAME`, a partial UNIQUE index over (lead_id, channel, step_no)
   restricted to LIVE first touches, lets the DATABASE arbitrate the claim:
   at most one message per (lead, channel) may sit in SENDING as a cold
   opener, so of two simultaneous claims exactly one can win and the loser's
   claim raises `IntegrityError`.
2. A tight re-check of `earlier_first_touch` immediately before the claim
   catches the sibling that reached SENT between this guard and the claim,
   where no row is in SENDING for the index to collide with.

WHY THE INDEX PREDICATE IS `status = 'sending'` AND NOT `IN ('sent','sending')`
Measured, not assumed. Including SENT would make the index forbid two live
step-1 rows for one lead on one channel in the SAME sequence -- a shape
`earlier_first_touch` deliberately PERMITS (see its docstring) and that
existing fixtures build. Probed before choosing: it turned 9 cases red across
3 files, 6 of them inside `tests/test_compliance.py` and
`tests/test_deliverability_autopilot.py`, both SEALED by
`evals/compliance_testset.yaml` -- a feature task may neither edit (R-G1) nor
weaken (R-G2) them. It would also make the migration undeployable against any
account that already holds two SENT openers for one lead (the 142-lead
account may), failing `alembic upgrade head` in the API entrypoint and
crash-looping it (M-35, M-67). SENDING-only is exactly what the race needs,
because the race is two workers CLAIMING at once; the already-completed case
is half 2's job. Pinned in both directions by
`tests/test_first_touch_race.py`.

This module DECIDES. It never transmits, and it never writes.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    LIVE_FIRST_TOUCH_INDEX,
    LIVE_FIRST_TOUCH_PREDICATE,
    Lead,
    Message,
    MessageStatus,
)

#: Send-path vocabulary (outreach_tasks.send_message_impl).
AUDIT_BLOCKED = "blocked_duplicate_first_touch"
STOP_REASON = "suppressed_duplicate_first_touch"   # sequence_completion: SUPPRESSED
SEND_RESULT = "cancelled_duplicate_first_touch"
#: The lookup could not be run. Fails CLOSED: the send path defers rather than
#: send an opener it could not check.
SEND_RESULT_DEFERRED = "deferred_first_touch_check"
ERROR_PREFIX = "duplicate first touch: "

#: The sibling opener won the race -- it went out, or the database refused this
#: worker's claim because the sibling already held the one SENDING slot. A
#: distinct result and audit decision from the ordinary gate, so a run can be
#: told apart in the logs from one the gate caught 400 lines earlier, and so
#: `lost_claim_race` (which leaves the enrollment RUNNING, correctly, for
#: another worker holding the SAME row) is never reported for this.
AUDIT_RACE = "blocked_first_touch_race"       # <= 30 chars (M-100)
SEND_RESULT_RACE = "cancelled_first_touch_race"

#: The partial unique index that arbitrates the claim. Declared on
#: `Message.__table_args__` and created by migration 0124_first_touch_race.
INDEX_NAME = LIVE_FIRST_TOUCH_INDEX
#: Its predicate, one string for both dialects so the model, the migration and
#: the pre-deploy violation query cannot drift apart.
INDEX_PREDICATE = LIVE_FIRST_TOUCH_PREDICATE

#: A message already gone, or claimed by a worker that may have transmitted
#: it. Both count: treating a claimed message as "not yet sent" is what would
#: let a concurrent sibling through.
_COUNTS_AS_OPENED = (MessageStatus.SENT, MessageStatus.SENDING)

FIRST_STEP = 1


def is_first_touch(message: Message) -> bool:
    """A cold opener: step 1 of a sequence, not a reply or re-engagement touch."""
    return message.step_no == FIRST_STEP and message.origin is None


def earlier_first_touch(db: Session, lead: Lead, message: Message) -> uuid.UUID | None:
    """The id of a first-touch message this lead had from ANOTHER sequence on
    this channel, or None.

    CROSS-SEQUENCE ONLY, and the bound is deliberate. An earlier step-1 row in
    the SAME sequence is not treated as a duplicate: a campaign's own history
    legitimately holds step-1 rows for a lead (a resend, a re-enrolment, a
    repaired send), and several of this repo's send-path tests build exactly
    that shape. Matching within a sequence turned six of them red -- the first
    scope I wrote did, and narrowing it here is the correction. A duplicate
    enrolment inside ONE sequence is a real but different defect and is
    reported, not fixed here (R-C1).

    Raises nothing it can help: a lookup failure propagates, and the caller
    refuses the send rather than sending unchecked.
    """
    if not is_first_touch(message):
        return None
    return db.execute(
        select(Message.id)
        .where(Message.lead_id == lead.id,
               Message.sequence_id != message.sequence_id,
               Message.channel == message.channel,
               Message.step_no == FIRST_STEP,
               Message.origin.is_(None),
               Message.status.in_(_COUNTS_AS_OPENED))
        .order_by(Message.sent_at.asc())
        .limit(1)
    ).scalar_one_or_none()


def error_text(earlier_id: uuid.UUID) -> str:
    """What goes on the cancelled row, for the account owner to read."""
    return f"{ERROR_PREFIX}this lead already received a first touch (message {earlier_id})"


def race_error_text(earlier_id: uuid.UUID | None) -> str:
    """What goes on a row cancelled AT THE CLAIM rather than at the gate.

    `earlier_id` is None when the database refused the claim and the sibling
    could not then be named -- the refusal itself is the evidence, and saying
    so is better than naming a row this worker did not actually read.
    """
    if earlier_id is None:
        return (f"{ERROR_PREFIX}another cadence opened this lead at the same "
                f"moment and was sending first")
    return (f"{ERROR_PREFIX}another cadence opened this lead while this "
            f"message was being prepared (message {earlier_id})")
