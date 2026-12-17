"""Resend a REJECTED email from a different mailbox (GAP-OUT-29).

The distinction the whole feature rests on:

* `MessageStatus.BOUNCED` -- the RECIPIENT's address was rejected.
  `sequence_engine.record_bounce` drops the lead, stops every enrollment and
  feeds the bounce-rate pause, because the address is bad. Resending that to
  the same address from another mailbox achieves nothing and is how a sending
  domain gets burnt. **Refused here.**
* `MessageStatus.REJECTED_DOWNSTREAM` -- OUR sender reputation or policy
  standing (RFC 3463 class X.7.y, e.g. Microsoft's `550 5.7.708`).
  `record_policy_rejection` deliberately leaves the lead, the enrollment and
  the bounce rate alone: the recipient was never the problem. **Resending from
  a different mailbox is the remedy**, and nothing could do it.

This module does not send. It puts the message back to SCHEDULED with its
ALREADY-RENDERED body and records the refused mailbox in
`Message.avoid_sender_ref`; the ordinary dispatch path carries it, so every
compliance check still runs (R-L1). The body is reused rather than
re-rendered: a fresh render is a different email, and the copy that went out
is the copy a human approved (M-71's reasoning about resends).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    ChannelType,
    CustomSmtpAccount,
    Lead,
    Message,
    MessageStatus,
    Product,
    Sequence,
    Strategy,
    User,
)

logger = logging.getLogger(__name__)

__all__ = ["ResendError", "RESENDABLE", "resend", "resend_offer"]

# Only a rejection of OUR standing. A bounce is a bad address.
RESENDABLE = (MessageStatus.REJECTED_DOWNSTREAM,)


class ResendError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


_WHY_NOT = {
    MessageStatus.BOUNCED: (
        "This email bounced: the recipient's own address was rejected, so "
        "sending it again from another mailbox would be refused again and "
        "would damage the new mailbox's reputation too. Only a rejection of "
        "OUR sending reputation can be resent."
    ),
    MessageStatus.SENT: "This email was delivered; there is nothing to resend.",
    MessageStatus.SCHEDULED: "This email has not been sent yet.",
    MessageStatus.SENDING: "This email is being sent right now.",
}


def _owned_message(db: Session, user: User, message_id) -> Message:
    """R-C4: reached through Sequence -> Strategy -> Product.user_id.

    `Message` has no `strategy_id` column (M-88), so the owner is resolved by
    joining, never by a bare `db.get` (M-60).
    """
    row = db.execute(
        select(Message)
        .join(Sequence, Sequence.id == Message.sequence_id)
        .join(Strategy, Strategy.id == Sequence.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Message.id == message_id, Product.user_id == user.id)
    ).scalar_one_or_none()
    if row is None:
        raise ResendError(404, "Message not found.")
    return row


def _other_mailboxes(db: Session, user_id: uuid.UUID,
                     avoid: str | None) -> list[CustomSmtpAccount]:
    rows = db.execute(
        select(CustomSmtpAccount).where(
            CustomSmtpAccount.user_id == user_id,
            CustomSmtpAccount.is_active.is_(True),
        )
    ).scalars().all()
    rows = [a for a in rows if getattr(a, "removed_at", None) is None]
    return [a for a in rows if not avoid or f"smtp:{a.id}" != avoid]


def resend_offer(db: Session, user: User, message_id) -> dict:
    """Whether this message may be resent, and from how many other mailboxes.

    Reports; changes nothing.
    """
    message = _owned_message(db, user, message_id)
    others = _other_mailboxes(db, user.id, message.sender_ref)
    if message.channel is not ChannelType.EMAIL:
        return {"can_resend": False, "status": message.status.value,
                "reason": "Only an email can be resent from another mailbox.",
                "other_mailboxes": len(others)}
    if message.status not in RESENDABLE:
        return {"can_resend": False, "status": message.status.value,
                "reason": _WHY_NOT.get(
                    message.status,
                    "Only an email refused for OUR sending reputation can be "
                    "resent."),
                "other_mailboxes": len(others)}
    if not others:
        return {"can_resend": False, "status": message.status.value,
                "reason": _NO_OTHER, "other_mailboxes": 0}
    return {"can_resend": True, "status": message.status.value,
            "reason": "Refused for this mailbox's sending reputation, not the "
                      "recipient's address.",
            "other_mailboxes": len(others)}


_NO_OTHER = (
    "There is no other active mailbox to send from. Connect or re-enable a "
    "second mailbox first: requeueing now would pick the same one and be "
    "refused again."
)


def resend(db: Session, user: User, message_id, *,
           now: datetime | None = None) -> dict:
    """Put a policy-rejected email back in the queue, barred from its mailbox."""
    now = now or datetime.now(timezone.utc)
    message = _owned_message(db, user, message_id)

    if message.channel is not ChannelType.EMAIL:
        raise ResendError(409, "Only an email can be resent from another mailbox.")
    if message.status not in RESENDABLE:
        raise ResendError(409, _WHY_NOT.get(
            message.status,
            "Only an email refused for OUR sending reputation can be resent."))
    if not (message.body or "").strip():
        # Nothing rendered means a resend would have to generate new copy,
        # which is a different email and not what was approved.
        raise ResendError(409, "This email has no stored body to resend.")

    refused = message.sender_ref
    if not _other_mailboxes(db, user.id, refused):
        raise ResendError(409, _NO_OTHER)

    message.avoid_sender_ref = refused
    message.status = MessageStatus.SCHEDULED
    message.scheduled_at = now
    message.error = None
    message.sent_at = None
    message.sender_ref = None
    db.commit()

    lead = db.get(Lead, message.lead_id)
    logger.info("resend_requeued message=%s lead=%s avoided=%s",
                message.id, lead.id if lead else None, refused)
    return {
        "resent": True,
        "message_id": str(message.id),
        "avoided_mailbox": refused,
        "note": (
            "Requeued with the body that was already approved and sent -- not "
            "a fresh draft. It goes out through the normal send path, so "
            "suppression, unsubscribe, the sending window and daily send "
            "approval all still apply."
        ),
    }
