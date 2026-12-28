"""Emails whose sending broke off, and what may happen to them next.

Spec: docs/features/contact-gap-and-queue.md.

Three things leave an email neither sent nor waiting:

* the work stopped while it was in SENDING (a restart, a lost database, the
  worker killed for memory);
* the mail service stopped answering after it had been handed the email;
* it failed RETRY_DELAYS + 1 times and is held.

THE RULE. An email that may have gone out is never sent again by itself: a
second copy to a prospect cannot be taken back, and a new one would be written
with other words. The only one that is put back automatically is an email that
has no text yet (`requeue_never_sent`), because there was nothing to hand over.
Everything else is listed for the account owner, who can look in the mailbox's
Sent folder and says which it was: `mark_went_out` or `send_again`.

`send_again` only puts the email back in the queue. It goes through every check
of the send path again -- unsubscribes, bounces, the sending hours, the daily
approval, the review queue, the contact gap -- and carries the text that was
stored, not a new one (`stored_words`).

Every function takes the account id and answers "not found" for another
account's email (R-C4).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.db.models import (
    ChannelType,
    ComplianceAuditLog,
    CustomSmtpAccount,
    GmailAccount,
    Lead,
    LeadStatus,
    Message,
    MessageStatus,
    Microsoft365Account,
    Outcome,
    OutcomeEvent,
    Product,
    Sequence,
    SequenceEnrollment,
    Strategy,
)
from app.services import contact_gap, send_holds

logger = logging.getLogger(__name__)

__all__ = ["InterruptedSendError", "list_interrupted", "mark_went_out", "send_again"]

#: An email in SENDING longer than this was left behind. The worker's own hard
#: time limit is far below it, and a slow worker re-asserts its claim right
#: before it transmits (account_erasure.confirm_send_claim).
STOPPED_AFTER = contact_gap.IN_FLIGHT

#: How long a failed email waits before the 2nd, 3rd and 4th try. After the 4th
#: failure it is held.
RETRY_DELAYS: tuple[timedelta, ...] = (timedelta(hours=1), timedelta(hours=4), timedelta(days=1))
TRIES = len(RETRY_DELAYS) + 1
HOLD_PREFIX = send_holds.SEND_RETRIES_PREFIX
#: What a waiting email says after a failure; behind what the service answered.
RETRY_TEXT = "it is tried again later"
NEVER_WRITTEN_ERROR = "send interrupted: the work stopped before this email was written"

#: compliance_audit_log.decision, at most 30 characters (M-100).
AUDIT_FAILED = "send_failed"
AUDIT_SEND_AGAIN = "send_again_requested"
AUDIT_WENT_OUT = "owner_confirmed_sent"
WENT_OUT_SOURCE = "owner_confirmed"         # outcomes.meta_json["source"]

#: The `state` of a listed email.
INTERRUPTED = "interrupted"         # broke off while sending; it may have gone out
UNCONFIRMED = "unconfirmed"         # the mail service never confirmed it; same
RETRIES_USED_UP = "retries_used_up"  # it certainly did not go out

LIST_LIMIT = 200


class InterruptedSendError(Exception):
    """`status` is the HTTP status a route should answer with."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


# --------------------------------------------------------------------------
# Failures: back off, then hold (called by the send path and the sweep below)
# --------------------------------------------------------------------------


def _audit_rows(db: Session, message: Message, decision: str) -> list[dict]:
    return [checks or {} for checks in db.execute(
        select(ComplianceAuditLog.checks_json).where(
            ComplianceAuditLog.lead_id == message.lead_id,
            ComplianceAuditLog.message_id == message.id,
            ComplianceAuditLog.decision == decision)).scalars()]


def failures(db: Session, message: Message) -> int:
    """Failed tries since the owner last asked for it to be sent again. Kept in
    the audit log, because `messages.error` is overwritten by the next check
    that moves the email."""
    before = max((int(row.get("failures_before") or 0)
                  for row in _audit_rows(db, message, AUDIT_SEND_AGAIN)), default=0)
    return max(len(_audit_rows(db, message, AUDIT_FAILED)) - before, 0)


def back_off(db: Session, message: Message, error: str, now: datetime, *,
             fit: Callable[[datetime], datetime] = lambda moment: moment) -> bool:
    """A try failed and nothing was transmitted: wait longer each time, then
    hold. True when the email is now held.

    `fit` moves the next try into the sending hours. The audit row carries no
    user_id: it is delivery bookkeeping, and the audit panel counts an
    account's rows as sends refused by a rule.

    A try made before the email was due (an approved answer's own task repeats
    every minute) keeps its time and is not counted: it must not use the tries
    up in a few minutes."""
    error = error[:1500]
    if message.scheduled_at is not None and _aware(message.scheduled_at) > now:
        message.status = MessageStatus.SCHEDULED
        message.error = f"{error} -- {RETRY_TEXT}"
        db.commit()
        return False
    tried = failures(db, message) + 1
    db.add(ComplianceAuditLog(
        user_id=None, lead_id=message.lead_id, message_id=message.id,
        channel=message.channel.value, decision=AUDIT_FAILED, checks_json={"try": tried}))
    held = tried >= TRIES
    if held:
        message.status = MessageStatus.FAILED
        message.error = f"{HOLD_PREFIX}{error} (tried {tried} times)"
    else:
        message.status = MessageStatus.SCHEDULED
        message.scheduled_at = fit(now + RETRY_DELAYS[tried - 1])
        message.error = f"{error} -- try {tried} of {TRIES} failed; {RETRY_TEXT}"
    db.commit()
    logger.warning("send_failed message=%s try=%d held=%s", message.id, tried, held)
    return held


def requeue_never_sent(db: Session, now: datetime | None = None) -> int:
    """Put back the emails that were left in SENDING before their text was
    written. Run by the dispatch task. Returns how many.

    No text means nothing was handed to a mail service: the send path commits
    the text before it transmits. An email that already had text -- from an
    earlier try, an approval, or written by a person -- is not certain, so it is
    left for the owner. The conditional UPDATE is what decides, so a worker
    that is still going, or a second sweep, cannot be crossed. It counts as a
    failed try: an email that kills its worker each time ends up held."""
    now = now or datetime.now(timezone.utc)
    unwritten = and_(Message.status == MessageStatus.SENDING,
                     Message.channel == ChannelType.EMAIL, Message.body.is_(None),
                     Message.updated_at < now - STOPPED_AFTER)
    moved = 0
    for message_id in db.execute(select(Message.id).where(unwritten)).scalars().all():
        claimed = db.execute(update(Message).where(Message.id == message_id, unwritten)
                             .values(status=MessageStatus.SCHEDULED)
                             .execution_options(synchronize_session=False))
        if claimed.rowcount != 1:
            db.rollback()
            continue
        message = db.get(Message, message_id, populate_existing=True)
        back_off(db, message, NEVER_WRITTEN_ERROR, now)
        moved += 1
    return moved


# --------------------------------------------------------------------------
# The owner's list and choices
# --------------------------------------------------------------------------


def _state_clause(now: datetime):
    return or_(
        and_(Message.status == MessageStatus.SENDING, Message.updated_at < now - STOPPED_AFTER),
        and_(Message.status == MessageStatus.FAILED,
             or_(Message.error.contains(contact_gap.UNCONFIRMED_TEXT),
                 Message.error.startswith(HOLD_PREFIX, autoescape=True))))


def _state(message: Message, now: datetime) -> str | None:
    """Python twin of `_state_clause`: which of the three it is, or None."""
    text = message.error or ""
    if message.status is MessageStatus.SENDING:
        return INTERRUPTED if _aware(message.updated_at) < now - STOPPED_AFTER else None
    if message.status is not MessageStatus.FAILED:
        return None
    if text.startswith(HOLD_PREFIX):
        return RETRIES_USED_UP
    return UNCONFIRMED if contact_gap.UNCONFIRMED_TEXT in text else None


def _owned(user_id: uuid.UUID, *columns):
    return (select(*columns)
            .join(Lead, Lead.id == Message.lead_id)
            .join(Sequence, Sequence.id == Message.sequence_id)
            .join(Strategy, Strategy.id == Sequence.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id,
                   # A message of another channel gets here only when it is held.
                   or_(Message.channel == ChannelType.EMAIL,
                       Message.error.startswith(HOLD_PREFIX, autoescape=True))))


_EXPLAIN = {
    INTERRUPTED: ("Sending stopped part-way, so it may or may not have gone out. Look in the "
                  "mailbox's Sent folder."),
    UNCONFIRMED: ("The mail service stopped answering during the send, so it may or may not "
                  "have gone out. Look in the mailbox's Sent folder."),
    RETRIES_USED_UP: (f"It failed {TRIES} times and did not go out. Check the mailbox, then "
                      "send it again."),
}


def list_interrupted(db: Session, user_id: uuid.UUID, *,
                     now: datetime | None = None) -> list[dict]:
    """This account's emails that need a decision, newest first (at most
    LIST_LIMIT). An email whose step has since gone out another way is left
    out: there is nothing to decide."""
    now = now or datetime.now(timezone.utc)
    rows = db.execute(
        _owned(user_id, Message, Lead.full_name, Lead.email, Lead.company, Sequence.name,
               Strategy.id)
        .where(_state_clause(now)).order_by(Message.updated_at.desc(), Message.id)
        .limit(LIST_LIMIT)).all()
    out = []
    for message, name, email, company, sequence_name, strategy_id in rows:
        state = _state(message, now)
        if state is None or _another_copy(db, message) is not None:
            continue
        out.append({
            "message_id": str(message.id), "state": state, "explanation": _EXPLAIN[state],
            "may_have_gone_out": state != RETRIES_USED_UP,
            "can_mark_went_out": state != RETRIES_USED_UP, "can_send_again": True,
            "lead_id": str(message.lead_id), "lead_name": name, "lead_email": email,
            "company": company, "strategy_id": str(strategy_id),
            "sequence_id": str(message.sequence_id), "sequence_name": sequence_name,
            "channel": message.channel.value,
            "step_no": message.step_no, "subject": message.subject,
            "mailbox": _mailbox_address(db, user_id, message.sender_ref),
            "stopped_at": _aware(message.updated_at).isoformat(),
            "detail": (message.error or "").removeprefix(HOLD_PREFIX)[:300] or None,
        })
    return out


def mark_went_out(db: Session, user_id: uuid.UUID, message_id, *,
                  now: datetime | None = None) -> dict:
    """The owner found it in the Sent folder: record it as sent, at the time it
    was being sent, and go on to the next step."""
    from app.services import sequence_engine  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    message, state = _decidable(db, user_id, message_id, now)
    if state == RETRIES_USED_UP:
        raise InterruptedSendError(409, "This email did not go out: the mail service refused it "
                                        "each time. Send it again instead.")
    sent_at = min(_aware(message.updated_at), now)
    _move(db, message, now, status=MessageStatus.SENT, sent_at=sent_at, error=None)
    account = _smtp_account(db, user_id, message.sender_ref)
    if account is not None and not message.rfc_message_id:
        # The id SmtpChannel gave it, so a reply is still matched to it.
        message.rfc_message_id = f"<{message.id}@{account.smtp_host}>"
    lead = db.get(Lead, message.lead_id)
    db.add(Outcome(lead_id=lead.id, message_id=message.id, event=OutcomeEvent.SENT,
                   channel=message.channel.value,
                   meta_json={"step_no": message.step_no, "variant": message.variant,
                              "source": WENT_OUT_SOURCE}))
    if lead.status in (LeadStatus.VERIFIED, LeadStatus.FLAGGED):
        lead.status = LeadStatus.CONTACTED
    _record(db, user_id, message, AUDIT_WENT_OUT, {"was": state})
    db.commit()
    if message.origin is None and _sequence_waits_on(db, message):
        sequence_engine.schedule_next_step(db, message, now=now)
    logger.info("interrupted_send_confirmed message=%s was=%s", message.id, state)
    return {"message_id": str(message.id), "status": message.status.value,
            "sent_at": sent_at.isoformat()}


def send_again(db: Session, user_id: uuid.UUID, message_id, *,
               now: datetime | None = None) -> dict:
    """The owner wants it sent (again): back in the queue, with the text it
    already has. Sends nothing itself."""
    now = now or datetime.now(timezone.utc)
    message, state = _decidable(db, user_id, message_id, now)
    failed_before = len(_audit_rows(db, message, AUDIT_FAILED))
    _move(db, message, now, status=MessageStatus.SCHEDULED, scheduled_at=now, sent_at=None,
          error=None)
    _record(db, user_id, message, AUDIT_SEND_AGAIN,
            {"was": state, "failures_before": failed_before})
    db.commit()
    logger.info("interrupted_send_requeued message=%s was=%s", message.id, state)
    return {"message_id": str(message.id), "status": message.status.value,
            "scheduled_at": now.isoformat(),
            "note": "It is back in the queue with the text it already had. Every check runs "
                    "again, so it can still wait for the sending hours or for your approval."}


def stored_words(db: Session, message: Message) -> tuple[str | None, str] | None:
    """(subject, body) an email the owner asked to send again must carry, or
    None to write it as usual. None too when it never got any text."""
    if not (message.body or "").strip() or not _audit_rows(db, message, AUDIT_SEND_AGAIN):
        return None
    return message.subject, message.body


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _decidable(db: Session, user_id: uuid.UUID, message_id, now: datetime) -> tuple[Message, str]:
    try:
        wanted = message_id if isinstance(message_id, uuid.UUID) else uuid.UUID(str(message_id))
    except ValueError:
        raise InterruptedSendError(404, "Message not found.") from None
    message = db.execute(_owned(user_id, Message).where(Message.id == wanted)
                         .execution_options(populate_existing=True)).scalar_one_or_none()
    if message is None:
        raise InterruptedSendError(404, "Message not found.")
    state = _state(message, now)
    if state is None:
        raise InterruptedSendError(
            409, "This email is being sent right now. Try again in half an hour."
            if message.status is MessageStatus.SENDING
            else "There is nothing to decide about this email any more.")
    if _another_copy(db, message) is not None:
        raise InterruptedSendError(409, "This step has already gone out, or is waiting to go "
                                        "out, as another email.")
    return message, state


def _move(db: Session, message: Message, now: datetime, **values) -> None:
    """Change the row only while the database still says it needs a decision: a
    second click, or a worker that came back, then changes nothing. Does not
    commit."""
    changed = db.execute(
        update(Message).where(Message.id == message.id, Message.status == message.status,
                              _state_clause(now))
        .values(**values).execution_options(synchronize_session=False))
    if changed.rowcount != 1:
        db.rollback()
        raise InterruptedSendError(409, "This email has just changed. Reload and look again.")
    db.refresh(message)


def _another_copy(db: Session, message: Message) -> uuid.UUID | None:
    """Another live email for the same step of the same person."""
    return db.execute(
        select(Message.id).where(
            Message.sequence_id == message.sequence_id, Message.lead_id == message.lead_id,
            Message.step_no == message.step_no, Message.id != message.id,
            Message.origin.is_(None) if message.origin is None
            else Message.origin == message.origin,
            Message.status.in_((*send_holds.PENDING_STATUSES, MessageStatus.SENT)))
        .limit(1)).scalar_one_or_none()


def _sequence_waits_on(db: Session, message: Message) -> bool:
    """Is this the step the sequence stopped at? Not when a later step exists
    already, or the person is no longer enrolled."""
    enrolled = db.execute(select(SequenceEnrollment.id).where(
        SequenceEnrollment.sequence_id == message.sequence_id,
        SequenceEnrollment.lead_id == message.lead_id)).scalar_one_or_none()
    later = db.execute(select(func.count(Message.id)).where(
        Message.sequence_id == message.sequence_id, Message.lead_id == message.lead_id,
        Message.step_no > message.step_no)).scalar_one()
    return enrolled is not None and not later


def _record(db: Session, user_id: uuid.UUID, message: Message, decision: str,
            extra: dict) -> None:
    db.add(ComplianceAuditLog(user_id=user_id, lead_id=message.lead_id, message_id=message.id,
                              channel=message.channel.value, decision=decision, checks_json=extra))


def _smtp_account(db: Session, user_id: uuid.UUID, ref: str | None) -> CustomSmtpAccount | None:
    return _account(db, user_id, CustomSmtpAccount, (ref or "").removeprefix("smtp:")) \
        if (ref or "").startswith("smtp:") else None


def _mailbox_address(db: Session, user_id: uuid.UUID, ref: str | None) -> str | None:
    from app.integrations.microsoft365 import SENDER_REF_PREFIX  # noqa: PLC0415

    if not ref:
        return None
    account = _smtp_account(db, user_id, ref)
    if account is None and ref.startswith(SENDER_REF_PREFIX):
        account = _account(db, user_id, Microsoft365Account, ref.removeprefix(SENDER_REF_PREFIX))
    if account is None:
        account = _account(db, user_id, GmailAccount, ref)
    return account.email_address if account is not None else None


def _account(db: Session, user_id: uuid.UUID, model, account_id: str):
    try:
        wanted = uuid.UUID(account_id)
    except ValueError:
        return None
    return db.execute(select(model).where(model.id == wanted, model.user_id == user_id)
                      ).scalar_one_or_none()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
