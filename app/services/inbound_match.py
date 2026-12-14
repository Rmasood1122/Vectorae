"""Which strategy does an inbound mail belong to? (run-pipeline-v2 P13.4)

The owner's words: "detect every mail related to that Strategy". Before this
module an inbound mail was matched to a LEAD (`outreach_tasks._route_inbound`)
and never to a strategy, so "related to that Strategy" had no query behind
it. This module is that query, and only that: it DECIDES and REPORTS. It
stores nothing, changes no lead, stops no sequence and sends nothing -- the
routing rules (suppression, stop-on-reply, bounce recording) stay where they
are, in `route_inbound_impl`.

THE ORDER, AND WHY IT IS FIXED
  1. `message_id`  One of OUR OWN Message-IDs is in the mail's References /
     In-Reply-To chain. We recorded that id when we sent
     (`Message.rfc_message_id`), so this is evidence about the conversation
     itself: it holds when a colleague answers from another address, and it
     settles which strategy when two of them wrote to the same person.
  2. `sender`      The From address is a lead THIS OWNER has emailed (a
     `messages` row with a `sent_at`). Weaker -- an address identifies a
     person, not a conversation -- so it is used only when step 1 found
     nothing, and only when it names exactly one lead.
  3. `unmatched`   Everything else, with a reason. An unmatched mail is
     never attached to a lead by a guess: no name matching, no company-domain
     matching, no "most recent lead". One address emailed from two of the
     owner's strategies is `ambiguous_sender`, with both strategies listed as
     candidates and neither chosen.

TENANCY (R-C4)
Every lookup is filtered to the leads of one owner through the same join the
inbox readers use (Lead -> Strategy -> Product.user_id). Another account's
Message-ID, or another account's lead with the same address, can never match;
with no owner nothing matches.

LOGGING (M-108)
One debug event per decision, carrying the basis, the reason and row ids --
never an address, a subject, a body or a Message-ID.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from email.utils import parseaddr

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.db.models import (
    ChannelType,
    InboundReply,
    Lead,
    Message,
    Product,
    Sequence,
    Strategy,
)
from app.services import email_threading

logger = get_logger(__name__)

BASIS_MESSAGE_ID = "message_id"
BASIS_SENDER = "sender"
BASIS_UNMATCHED = "unmatched"
#: Closed on purpose: there is no fuzzy basis to add to.
BASES = (BASIS_MESSAGE_ID, BASIS_SENDER, BASIS_UNMATCHED)

REASON_NO_OWNER = "no_owner"
REASON_NOTHING_TO_MATCH_ON = "nothing_to_match_on"
REASON_SENDER_NOT_EMAILED = "sender_not_emailed"
REASON_AMBIGUOUS_SENDER = "ambiguous_sender"
REASONS = (REASON_NO_OWNER, REASON_NOTHING_TO_MATCH_ON, REASON_SENDER_NOT_EMAILED,
           REASON_AMBIGUOUS_SENDER)

#: `mail_for_strategy` page ceiling.
MAX_LISTED = 200


@dataclass(frozen=True)
class Match:
    """The decision for one mail. `lead_id` / `strategy_id` are set only when
    `basis` is not `unmatched`; `reason` only when it is."""

    basis: str = BASIS_UNMATCHED
    lead_id: uuid.UUID | None = None
    strategy_id: uuid.UUID | None = None
    #: The message of ours the mail answers (`message_id` basis only).
    message_id: uuid.UUID | None = None
    sequence_id: uuid.UUID | None = None
    reason: str | None = None
    #: `ambiguous_sender` only: the strategies that emailed this address.
    #: Candidates for a person to choose between -- never chosen here.
    candidate_strategy_ids: tuple = field(default_factory=tuple)

    @property
    def matched(self) -> bool:
        return self.basis != BASIS_UNMATCHED


def _owned_lead_ids(owner_user_id):
    """The owner's leads -- the join `smtp_inbox._owned_lead_ids` and
    `outreach_tasks._route_inbound` use (R-C4)."""
    return (
        select(Lead.id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == owner_user_id)
    )


def _address(raw: str | None) -> str | None:
    """The bare lowercased address of a From value, or None."""
    address = parseaddr(raw or "")[1].strip().lower()
    return address if "@" in address else None


def _decided(found: Match) -> Match:
    """Log one decision -- ids and codes only (M-108) -- and return it."""
    logger.debug("inbound_match_decided", basis=found.basis, reason=found.reason,
                 lead_id=str(found.lead_id) if found.lead_id else None,
                 strategy_id=str(found.strategy_id) if found.strategy_id else None,
                 candidates=len(found.candidate_strategy_ids))
    return found


def _unmatched(reason: str, candidates=()) -> Match:
    return _decided(Match(reason=reason, candidate_strategy_ids=tuple(candidates)))


def _by_message_id(session: Session, owner_user_id, chain: list[str]) -> Match | None:
    rows = session.execute(
        select(Message.id, Message.rfc_message_id, Message.lead_id, Message.sequence_id,
               Sequence.strategy_id)
        .join(Sequence, Sequence.id == Message.sequence_id)
        .where(Message.rfc_message_id.in_(chain),
               Message.lead_id.in_(_owned_lead_ids(owner_user_id)))
    ).all()
    if not rows:
        return None
    # The LAST of our ids in the chain is the direct parent (RFC 5322 3.6.4:
    # References runs oldest to newest, In-Reply-To is appended after it).
    row = max(rows, key=lambda r: (chain.index(r.rfc_message_id), str(r.id)))
    return _decided(Match(basis=BASIS_MESSAGE_ID, lead_id=row.lead_id,
                          strategy_id=row.strategy_id, message_id=row.id,
                          sequence_id=row.sequence_id))


def _by_sender(session: Session, owner_user_id, address: str) -> Match:
    rows = session.execute(
        select(Lead.id, Lead.strategy_id, Lead.email)
        .join(Message, Message.lead_id == Lead.id)
        .where(Lead.id.in_(_owned_lead_ids(owner_user_id)),
               func.lower(func.trim(Lead.email)) == address,
               Message.channel == ChannelType.EMAIL, Message.sent_at.isnot(None))
        .distinct()
    ).all()
    leads = {r.id: r.strategy_id for r in rows}
    if not leads:
        return _unmatched(REASON_SENDER_NOT_EMAILED)
    if len(leads) > 1:
        return _unmatched(REASON_AMBIGUOUS_SENDER,
                          sorted(set(leads.values()), key=str))
    (lead_id, strategy_id), = leads.items()
    return _decided(Match(basis=BASIS_SENDER, lead_id=lead_id, strategy_id=strategy_id))


def match(session: Session, owner_user_id, *, references: str | None,
          from_address: str | None, in_reply_to: str | None = None) -> Match:
    """Decide which of `owner_user_id`'s strategies an inbound mail belongs to.

    `references` / `in_reply_to` are the raw header values (or the sanitised
    chain stored on `InboundReply.rfc_references`); only well-formed msg-ids
    survive (`email_threading.message_ids`), so a hostile header cannot name
    anything. Read-only: nothing is added, changed or committed."""
    if owner_user_id is None:
        return _unmatched(REASON_NO_OWNER)
    chain = email_threading.message_ids(" ".join(filter(None, (references, in_reply_to))))
    if chain:
        found = _by_message_id(session, owner_user_id, chain)
        if found is not None:
            return found
    address = _address(from_address)
    if address is None:
        return _unmatched(REASON_NOTHING_TO_MATCH_ON if not chain
                          else REASON_SENDER_NOT_EMAILED)
    return _by_sender(session, owner_user_id, address)


def match_reply(session: Session, owner_user_id, reply: InboundReply) -> Match:
    """`match` for a stored `inbound_replies` row. The row's own `lead_id` is
    NOT read: the point is to re-derive the link from evidence."""
    return match(session, owner_user_id, references=reply.rfc_references,
                 from_address=reply.from_address)


def mail_for_strategy(session: Session, owner_user_id, strategy_id, *,
                      limit: int = 50) -> list[dict]:
    """The stored inbound mail of one strategy, newest first, each with the
    basis it can be matched by today.

    Owner-filtered (R-C4): a strategy that is not `owner_user_id`'s returns
    [] -- the caller answers 404. `agrees_with_stored_lead` is False when the
    row's stored lead cannot be re-derived by this module's two bases (it was
    linked by a provider thread id, a bounce notice's named recipient, or an
    address we never emailed); such a row is listed and flagged, not hidden."""
    if owner_user_id is None or strategy_id is None:
        return []
    limit = max(1, min(int(limit), MAX_LISTED))
    replies = session.execute(
        select(InboundReply)
        .join(Lead, Lead.id == InboundReply.lead_id)
        .where(Lead.strategy_id == strategy_id,
               Lead.id.in_(_owned_lead_ids(owner_user_id)))
        .order_by(InboundReply.received_at.desc(), InboundReply.id)
        .limit(limit)
    ).scalars().all()
    out = []
    for reply in replies:
        found = match_reply(session, owner_user_id, reply)
        out.append({
            "reply_id": reply.id,
            "lead_id": reply.lead_id,
            "strategy_id": strategy_id,
            "basis": found.basis,
            "reason": found.reason,
            "message_id": found.message_id,
            "classification": reply.classification,
            "received_at": reply.received_at,
            "agrees_with_stored_lead": found.matched and found.lead_id == reply.lead_id,
        })
    return out
