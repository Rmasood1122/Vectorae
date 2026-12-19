"""Turn an incomplete observation into a verified statement, or refuse.

"200 mails sent with no reply" is not a finding. It is missing a window, a
scope and a comparison, and both of its numbers are unverified. This fills
the slots from observed state, re-derives every number with a derivation
that shares no source with the first, and returns
``insufficient_evidence`` rather than a finding when they disagree.

The distinction it exists for: zero replies supports exactly one of two
statements. "Nobody replied" is assertable only when every mailbox that
carried the window's sends was being READ for replies across it. Otherwise
the true statement is "we cannot see replies", which is a different finding
with a different fix -- and on an account whose mailboxes are custom SMTP,
mail sent before reply reading existed produces an empty inbox trace BY
CONSTRUCTION.
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: "Mails sent" is transmitted mail. A bounced message WAS transmitted;
#: counting only SENT undercounts the owner's number by exactly the bounces.
TRANSMITTED = ("sent", "bounced", "rejected_downstream")

SLOTS = ("subject", "metric", "count", "window", "scope", "comparison")


@dataclass(frozen=True)
class Mailbox:
    id: str
    address: str
    polled: bool
    error: str | None


@dataclass(frozen=True)
class Cause:
    code: str
    count: int
    detail: str
    recoverable: bool = True


@dataclass(frozen=True)
class Facts:
    """Everything the engine is allowed to reason from. Measured, not guessed."""

    sent: int
    sent_verification: int          # a derivation sharing no source with `sent`
    window_days: int
    scope_label: str
    bounced: int = 0
    rejected_downstream: int = 0
    awaiting_review: int = 0
    inbound_replies: int = 0
    attributed_replies: int = 0
    mailboxes: list[Mailbox] = field(default_factory=list)
    sends_by_mailbox: dict[str, int] = field(default_factory=dict)
    #: False when the SOURCE cannot report whether a mailbox is being read
    #: at all -- which is the read-only connector's situation, because
    #: list_smtp_accounts returns no last_poll_at and no imap_last_error.
    #: Deliberately distinct from "no mailbox was being read": conflating
    #: the two is how a tool asserts something it merely could not see.
    poll_state_readable: bool = True


@dataclass
class Completed:
    statement: str
    verdict: str                    # asserted | insufficient_evidence
    why: str
    reply_observability: str        # observed | partial | blind | n/a
    causes: list[Cause]
    unmeasured: list[str]
    floor: str
    rule: int | None = None


def slots_from(observation: dict) -> dict:
    """Map the owner's words to slots, leaving every unknown as None."""
    return {
        "subject": "email messages" if observation.get("metric") else None,
        "metric": observation.get("metric"),
        "count": observation.get("count"),
        "window": None,
        "scope": None,
        "comparison": None,
    }


def _observability(facts: Facts) -> tuple[str, int]:
    """Could a reply have been RECORDED at all? Returns the verdict and the
    number of sends that left a mailbox nothing was reading."""
    if not facts.poll_state_readable:
        return "unknown", facts.sent
    if not facts.mailboxes:
        return "blind", facts.sent
    blind_sends = 0
    blind_boxes = 0
    for box in facts.mailboxes:
        readable = box.polled and not box.error
        if not readable:
            blind_boxes += 1
            blind_sends += facts.sends_by_mailbox.get(box.id, 0)
    if blind_boxes == 0:
        return "observed", 0
    if blind_boxes == len(facts.mailboxes):
        return "blind", blind_sends
    return "partial", blind_sends


def _causes(facts: Facts, observability: str, blind_sends: int) -> list[Cause]:
    out: list[Cause] = []
    if observability != "observed":
        out.append(Cause(
            "no_inbox_polling", blind_sends or len(facts.mailboxes),
            "Mail left a mailbox nothing was reading, so no reply from those "
            "recipients could have been recorded."))
    if facts.bounced:
        out.append(Cause("bounced", facts.bounced,
                         "The recipient address did not accept it."))
    if facts.rejected_downstream:
        out.append(Cause(
            "sender_reputation_rejection", facts.rejected_downstream,
            "Accepted at the API and refused downstream. An RFC 3463 policy "
            "class is about OUR standing as a sender, never the recipient's "
            "address, so this is not a bad-address bounce."))
    if facts.awaiting_review:
        out.append(Cause(
            "held_in_review_queue", facts.awaiting_review,
            "Waiting on a human approval. These were never sent, so they are "
            "a cause of the shortfall, not of the silence.", True))
    if facts.inbound_replies > facts.attributed_replies:
        out.append(Cause(
            "reply_not_attributed", facts.inbound_replies - facts.attributed_replies,
            "A reply arrived and carries no REPLIED outcome. Normal for an "
            "auto-responder, an out-of-office, an unsubscribe or a bounce -- "
            "the inbound row is stored and the outcome deliberately is not. "
            "The cause most likely to be mistaken for no reply."))
    return out


def complete(facts: Facts) -> Completed:
    """Fill, verify, and refuse where the evidence does not reach."""
    unmeasured = ["spam_placement", "delivery"]
    floor = ("A reply answered outside this product -- from the owner's own "
             "phone, or to a mailbox never read -- leaves no row anywhere, "
             "so the no-reply claim has a floor nothing can close.")

    # Rule 2: an empty window is not a statement about replies.
    if facts.sent == 0 and facts.sent_verification == 0:
        return Completed(
            statement="", verdict="insufficient_evidence",
            why="No mail left this scope in the window, so there is nothing to "
                "say about replies. That is a statement about SENDING.",
            reply_observability="n/a", causes=[], unmeasured=unmeasured,
            floor=floor, rule=2)

    # Rule 1: a number derived once is a number this never returns.
    if facts.sent != facts.sent_verification:
        return Completed(
            statement="", verdict="insufficient_evidence",
            why=f"Two derivations of the same count disagree: {facts.sent} from "
                f"the message rows, {facts.sent_verification} from the outcome "
                f"rows. Reconciling that is a defect to report, not a number to "
                f"publish.",
            reply_observability="n/a", causes=[], unmeasured=unmeasured,
            floor=floor, rule=1)

    observability, blind_sends = _observability(facts)
    causes = _causes(facts, observability, blind_sends)

    head = (f"{facts.sent} emails left the {facts.scope_label} strategy in the "
            f"last {facts.window_days} days")
    if facts.rejected_downstream:
        head += (f" -- {facts.rejected_downstream} of them refused downstream, "
                 f"so fewer than {facts.sent} were delivered")

    if observability == "observed":
        tail = (f", and nobody replied"
                if not facts.inbound_replies
                else f", and {facts.inbound_replies} replied")
    elif observability == "unknown":
        tail = (", and we cannot tell whether any reply would have been seen: "
                "this surface does not report whether a mailbox is being read "
                "for replies, so neither silence nor a reply can be claimed")
    elif observability == "blind":
        tail = (", and we cannot see replies: no mailbox that carried them was "
                "being read, so a reply would have left no trace")
    else:
        tail = (f", and we can only partly see replies: {blind_sends} of them "
                f"left a mailbox nothing was reading")
    if facts.inbound_replies > facts.attributed_replies and observability == "observed":
        tail += (f" ({facts.inbound_replies} inbound message(s) arrived, "
                 f"{facts.attributed_replies} recorded as a reply)")

    return Completed(
        statement=head + tail + ".", verdict="asserted",
        why="Both derivations of the count agree.",
        reply_observability=observability, causes=causes,
        unmeasured=unmeasured, floor=floor)
