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

KNOWN RESIDUAL RACE, stated rather than hidden
`send_message_impl` claims a message by moving it to SENDING late (just before
transmission), long after this guard runs. Two step-1 rows for one lead
dispatched CONCURRENTLY can therefore both pass this guard before either
claims. Counting SENDING as well as SENT closes the window to the span
between one worker's guard check and its own claim. In the current deployment
`CELERY_CONCURRENCY` is 1, so sends serialise and the window does not open.
Closing it structurally needs a per-(lead, channel, step) uniqueness
constraint or an advisory lock around the claim, which is a schema change and
deliberately out of scope here.

This module DECIDES. It never transmits, and it never writes.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Lead, Message, MessageStatus

#: Send-path vocabulary (outreach_tasks.send_message_impl).
AUDIT_BLOCKED = "blocked_duplicate_first_touch"
STOP_REASON = "suppressed_duplicate_first_touch"   # sequence_completion: SUPPRESSED
SEND_RESULT = "cancelled_duplicate_first_touch"
#: The lookup could not be run. Fails CLOSED: the send path defers rather than
#: send an opener it could not check.
SEND_RESULT_DEFERRED = "deferred_first_touch_check"
ERROR_PREFIX = "duplicate first touch: "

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
