"""Human review queue for high-risk sends (Part 1, Feature 5).

WHY THIS EXISTS BESIDE adversarial_review.py. That feature reviews a
sequence's CONTENT once, before launch. This one reviews a MESSAGE, at send
time, because every trigger here is a fact about the prospect *at that moment*
that no pre-launch review of a template could know:

  PRIOR_OBJECTION  they pushed back on the last message. Sending the next
                   scheduled step into an objection is how a recoverable "not
                   convinced" becomes "stop emailing me".
  DEAL_STALLED     there is money on this relationship and it has gone quiet.
                   A templated nudge is the wrong instrument.
  VIP_TITLE        a founder, C-level or VP. One badly judged line costs the
                   whole account, and there are few enough of them that a
                   person can read every message.
  TONE_FLAG        the rendered copy tripped the shared tone/spam rules
                   (adversarial_review._text_findings, reused verbatim so the
                   pre-launch gate and this one cannot disagree about what
                   reads badly).

WHAT HOLDING MEANS. The message is rendered, persisted, and moved to
MessageStatus.AWAITING_REVIEW. It is QUEUED, NOT LOST: approving returns it to
SCHEDULED and the next dispatch tick sends it. Nothing is deleted and no step
is skipped, so Feature 3's completion guarantee is unaffected.

WHAT THE REVIEWER APPROVES IS WHAT SENDS -- LITERALLY. The exact subject and
body are snapshotted when the message is held, and an approved review sends
THAT TEXT, discarding whatever the next render produced.

That rule is not a convenience, it is the only correct one here. Rendering is a
model call: the same step, the same lead and the same brief produce different
words on every pass. If the send path re-rendered after approval and compared,
the copy would differ every time and the message would loop in the queue
forever, never sending. Snapshot-is-authoritative also means a person can point
at the sent message and at the approval and see the same words.

A reviewer may EDIT the copy, and the edit is what transmits -- the point of a
human gate is that the human can improve the message, not only veto it.
`content_hash` is kept as the record of what was signed off.
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid as uuid_module
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    ChannelType,
    CustomSmtpAccount,
    Deal,
    DealStage,
    InboundReply,
    Lead,
    Message,
    MessageStatus,
    Product,
    SendReview,
    Sequence,
    Strategy,
    User,
)

logger = logging.getLogger(__name__)

PENDING, APPROVED, REJECTED = "pending", "approved", "rejected"

PRIOR_OBJECTION = "prior_objection"
DEAL_STALLED = "deal_stalled"
VIP_TITLE = "vip_title"
TONE_FLAG = "tone_flag"
#: Written by hold_for_spam, never by evaluate(): the spam gate has already
#: decided, so this one has no switch among the triggers below.
SPAM_GATE = "spam_gate"
SPAM_GATE_LABEL = "Tagged as spam: edit before it can send"

TRIGGERS = (PRIOR_OBJECTION, DEAL_STALLED, VIP_TITLE, TONE_FLAG)

LABELS = {
    PRIOR_OBJECTION: "Prospect objected before",
    DEAL_STALLED: "Deal has stalled",
    VIP_TITLE: "Executive / VIP contact",
    TONE_FLAG: "Tone or spam check flagged the copy",
}

#: Titles that make one badly judged line expensive. Deliberately narrow:
#: widening this to every "manager" would put the whole campaign in the queue
#: and the queue would stop being read.
_VIP_TITLE = re.compile(
    r"\b(founder|co-?founder|owner|ceo|coo|cfo|cto|cmo|cro|chief\s+\w+|"
    r"president|managing\s+director|partner|vp|vice\s+president|"
    r"head\s+of|board\s+member|chair(man|woman|person)?)\b", re.I)

#: An OPEN deal whose expected close date has passed is "stalled". The schema
#: has no stalled stage (DealStage is open/won/lost), and inventing one would
#: mean migrating a column every consumer already reads. A close date in the
#: past on an open deal is the same fact, already recorded.
STALLED_GRACE_DAYS = 0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def content_hash(subject: str | None, body: str | None) -> str:
    payload = f"{(subject or '').strip()}\n\n{(body or '').strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# The triggers
# --------------------------------------------------------------------------


def _trigger(code: str, detail: str) -> dict:
    return {"code": code, "label": LABELS[code], "detail": detail[:300]}


def prior_objection(db: Session, lead: Lead) -> dict | None:
    """Did this prospect push back on an earlier message?

    Reads BOTH classifiers, because they were built for different questions
    and either one alone would miss cases: `reply_category == "OBJECTION"`
    (FG1) and `intent_label == "objection"` (Part 1 Feature 1).
    """
    reply = db.execute(
        select(InboundReply)
        .where(InboundReply.lead_id == lead.id)
        .order_by(InboundReply.created_at.desc())
    ).scalars().first()
    if reply is None:
        return None
    if (reply.reply_category or "").upper() == "OBJECTION" or reply.intent_label == "objection":
        excerpt = " ".join((reply.body or "").split())[:160]
        return _trigger(PRIOR_OBJECTION,
                        f'Their last reply was an objection: "{excerpt}"' if excerpt
                        else "Their last reply was classified as an objection.")
    return None


def deal_stalled(db: Session, lead: Lead, now: datetime) -> dict | None:
    """An open deal whose expected close date has passed."""
    deals = db.execute(
        select(Deal).where(Deal.lead_id == lead.id, Deal.stage == DealStage.OPEN)
    ).scalars().all()
    today = now.astimezone(timezone.utc).date()
    for deal in deals:
        if deal.close_date and deal.close_date < today:
            return _trigger(DEAL_STALLED,
                            f'"{deal.name}" was due to close on '
                            f"{deal.close_date.isoformat()} and is still open.")
    # A lead the conversion sweep has cooled is the same signal from the other
    # direction: something was live here and has gone quiet.
    if lead.engagement_state == "cooling":
        return _trigger(DEAL_STALLED,
                        "The conversion sweep marked this prospect as cooling.")
    return None


def vip_title(lead: Lead) -> dict | None:
    match = _VIP_TITLE.search(lead.title or "")
    if not match:
        return None
    return _trigger(VIP_TITLE,
                    f"{lead.full_name or 'This contact'} is {lead.title} at "
                    f"{lead.company or 'their company'}.")


def tone_flags(subject: str | None, body: str | None, channel: str) -> dict | None:
    """The shared tone/spam rules, over the RENDERED copy.

    `adversarial_review._text_findings` is reused verbatim rather than
    reimplemented, so the pre-launch gate and this one can never disagree
    about what reads badly. Only block/warn findings in the tone and spam
    categories hold a message -- a compliance finding is already handled by
    the compliance layer, and a claim finding is stripped by the claim engine.
    """
    from app.services import adversarial_review  # noqa: PLC0415

    text = f"{subject or ''}\n{body or ''}"
    findings = [f for f in adversarial_review._text_findings(text, None, channel=channel)
                if f["category"] in ("tone", "spam")]
    if not findings:
        return None
    worst = sorted(findings, key=lambda f: 0 if f["severity"] == "block" else 1)
    return _trigger(TONE_FLAG, "; ".join(f["message"] for f in worst[:3]))


#: Which admin setting switches each trigger. Separately switchable because
#: which triggers are useful depends entirely on the ICP -- see the note in
#: system_settings.DEFAULTS about selling TO founders.
SETTING_FOR = {
    PRIOR_OBJECTION: "send_review_prior_objection",
    DEAL_STALLED: "send_review_stalled_deal",
    VIP_TITLE: "send_review_vip_titles",
    TONE_FLAG: "send_review_tone",
}


def enabled(db: Session, code: str | None = None) -> bool:
    """Is the queue on, and is this particular trigger on?

    Defaults to True on any failure reading the settings: the safe direction
    for a REVIEW gate is to review.
    """
    from app.services import system_settings  # noqa: PLC0415

    try:
        if not system_settings.get(db, "send_review_enabled"):
            return False
        return True if code is None else bool(system_settings.get(db, SETTING_FOR[code]))
    except Exception:  # noqa: BLE001
        logger.exception("could not read send-review settings — assuming enabled")
        return True


#: The longest an account may switch its executive hold off in one go.
VIP_PAUSE_MAX_DAYS = 7


def vip_paused_until(db: Session, user_id, now: datetime | None = None) -> datetime | None:
    """When this account's executive hold comes back on, or None when it is on.

    The end is a stored time that is compared on every read, so nothing has to
    run for the hold to come back: a job that never fires cannot leave it off.
    """
    until = db.execute(select(User.vip_review_paused_until)
                       .where(User.id == user_id)).scalar_one_or_none() if user_id else None
    if until is None:
        return None
    if until.tzinfo is None:            # SQLite returns it naive
        until = until.replace(tzinfo=timezone.utc)
    return until if until > (now or _now()) else None


def pause_vip_hold(db: Session, user: User, days: int,
                   now: datetime | None = None) -> datetime | None:
    """Switch the executive hold off for `days` days, or back on now with 0.

    The caller commits. Messages already in the queue stay there: a person
    still decides those."""
    if not 0 <= days <= VIP_PAUSE_MAX_DAYS:
        raise ValueError(f"days must be between 0 and {VIP_PAUSE_MAX_DAYS}")
    user.vip_review_paused_until = (now or _now()) + timedelta(days=days) if days else None
    return user.vip_review_paused_until


def _vip_hold(db: Session, lead: Lead, now: datetime) -> dict | None:
    """`vip_title`, unless the account paused it. A pause that cannot be read
    is no pause: the safe direction for a review rule is to review."""
    found = vip_title(lead)
    if not found:
        return None
    try:
        if vip_paused_until(db, _owner_id(db, lead), now):
            return None
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.exception("could not read the executive-hold pause for lead %s", lead.id)
    return found


def evaluate(db: Session, lead: Lead, subject: str | None, body: str | None,
             channel: str, now: datetime | None = None) -> list[dict]:
    """Every reason this message needs a person, in the order they are shown.

    Never raises: an evaluation failure must not block a send that would
    otherwise be fine. It logs and returns what it managed to compute, which
    fails OPEN on purpose -- holding every message because a query broke would
    stop the product dead.
    """
    now = now or _now()
    if not enabled(db):
        return []
    out: list[dict] = []
    for code, check in (
        (PRIOR_OBJECTION, lambda: prior_objection(db, lead)),
        (DEAL_STALLED, lambda: deal_stalled(db, lead, now)),
        (VIP_TITLE, lambda: _vip_hold(db, lead, now)),
        (TONE_FLAG, lambda: tone_flags(subject, body, channel)),
    ):
        if not enabled(db, code):
            continue
        try:
            found = check()
        except Exception:  # noqa: BLE001 -- see the docstring
            logger.exception("send-review trigger check failed for lead %s", lead.id)
            continue
        if found:
            out.append(found)
    return out


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------


def _owner_id(db: Session, lead: Lead):
    strategy = db.get(Strategy, lead.strategy_id)
    product = db.get(Product, strategy.product_id) if strategy else None
    return product.user_id if product else None


def review_for(db: Session, message_id) -> SendReview | None:
    return db.execute(
        select(SendReview).where(SendReview.message_id == message_id)).scalar_one_or_none()


def approved_sender_ref(db: Session, message: Message) -> str | None:
    """The mailbox an APPROVED email was written and signed as, else None.

    The approved words send as they stand, signature included, so they must
    leave from the mailbox they name (docs/features/sender-match-guard.md)."""
    review = review_for(db, message.id)
    if review is None or review.status != APPROVED:
        return None
    return message.sender_ref


def gate(db: Session, lead: Lead, message: Message, subject: str | None,
         body: str | None, now: datetime | None = None) -> dict:
    """The decision the send path acts on, called AFTER the copy is rendered.

    RETURNS one of
      {"action": "send",  "subject": ..., "body": ...}   proceed. For an
          approved review these are the APPROVED words (or the reviewer's
          edit), not the freshly rendered ones -- see the module docstring.
      {"action": "hold",  "review": SendReview}          held for approval
      {"action": "cancel","reason": str}                 a reviewer rejected it

    Never raises. On any internal failure it returns "send": a broken review
    system must not silently stop outreach, and the triggers are a safety net
    over an already-compliant pipeline, not the compliance layer itself.
    """
    now = now or _now()
    try:
        existing = review_for(db, message.id)
        current = content_hash(subject, body)

        if existing is not None and existing.status == APPROVED:
            # The APPROVED words send, not the ones this pass just rendered.
            # Rendering is a model call and never repeats itself, so comparing
            # the two would re-queue the message on every attempt and it would
            # never go out. See the module docstring.
            return {"action": "send",
                    "subject": existing.edited_subject or existing.subject_snapshot,
                    "body": existing.edited_body or existing.body_snapshot}

        if existing is not None and existing.status == REJECTED:
            return {"action": "cancel",
                    "reason": existing.decision_note or "rejected in the review queue"}

        if existing is not None and existing.status == PENDING:
            return {"action": "hold", "review": existing}

        triggers = evaluate(db, lead, subject, body, message.channel.value, now)
        if not triggers:
            return {"action": "send", "subject": subject, "body": body}

        review = SendReview(message_id=message.id, lead_id=lead.id,
                            user_id=_owner_id(db, lead), status=PENDING,
                            triggers_json=triggers)
        _snapshot(review, subject, body, current)
        db.add(review)
        db.commit()
        _notify(db, review, lead)
        return {"action": "hold", "review": review}
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.exception("send review gate failed for message %s — sending",
                         getattr(message, "id", None))
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {"action": "send", "subject": subject, "body": body}


def hold_for_spam(db: Session, lead: Lead, message: Message, subject: str | None,
                  body: str | None, reasons: list[str]) -> SendReview:
    """Put an email the spam gate still tags in front of a person, with what
    to change, and every other reason it needs one. Reopens an approved review: approving words does not make a
    filter accept them, and only an edit can. The caller has decided to hold;
    this sets the message's status and commits."""
    review = review_for(db, message.id)
    others = {t["code"]: t for t in (review.triggers_json or [])} if review else {}
    others |= {t["code"]: t for t in evaluate(db, lead, subject, body, message.channel.value)}
    # The gate already says what the older wording check would.
    triggers = [t for code, t in others.items() if code not in (SPAM_GATE, TONE_FLAG)]
    if review is None:
        review = SendReview(message_id=message.id, lead_id=lead.id,
                            user_id=_owner_id(db, lead))
        db.add(review)
    review.status = PENDING
    review.decided_at = review.decided_by_user_id = None
    review.edited_subject = review.edited_body = None
    spam = {"code": SPAM_GATE, "label": SPAM_GATE_LABEL, "detail": " ".join(reasons)[:2000]}
    review.triggers_json = [spam, *triggers]
    _snapshot(review, subject, body, content_hash(subject, body))
    message.status = MessageStatus.AWAITING_REVIEW
    message.error = None
    db.commit()
    _notify(db, review, lead)
    return review


def _snapshot(review: SendReview, subject: str | None, body: str | None, digest: str) -> None:
    review.subject_snapshot = (subject or "")[:500] or None
    review.body_snapshot = body
    review.content_hash = digest


def _notify(db: Session, review: SendReview, lead: Lead) -> None:
    """Never raises: a notification failure must not undo a hold."""
    try:
        from app.workers import notification_tasks  # noqa: PLC0415

        if review.user_id is None:
            return
        labels = ", ".join(t["label"] for t in (review.triggers_json or []))
        notification_tasks.enqueue_event(
            review.user_id, "send_needs_review",
            title=f"A message to {lead.full_name or lead.email or 'a prospect'} needs approval",
            body=labels or "This send matched a high-risk rule.",
            deep_link="/campaigns?tab=review",
            data={"review_id": str(review.id), "lead_id": str(lead.id)},
            webhook_payload={"review_id": str(review.id), "lead_id": str(lead.id),
                             "triggers": [t["code"] for t in (review.triggers_json or [])]})
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.exception("could not notify send review %s", review.id)


# --------------------------------------------------------------------------
# Decisions
# --------------------------------------------------------------------------


def _require_pending(review: SendReview) -> None:
    """A review is decided once. Refused HERE: the routes checked and the
    connector tools did not, so a tool could reject an approved review."""
    if review.status != PENDING:
        raise HTTPException(status_code=409, detail={
            "error": "review_already_decided",
            "message": f"this review was already {review.status}"})


#: Most reviews one `POST /send-reviews/bulk-approve` will decide. A cap so
#: one call cannot do unbounded work; the queue pages at 200 too, so a caller
#: can clear any backlog a page at a time.
BULK_APPROVE_MAX = 200


def _strategy_of(db: Session, message: Message) -> Strategy | None:
    sequence = db.get(Sequence, message.sequence_id)
    return db.get(Strategy, sequence.strategy_id) if sequence is not None else None


def _chosen_mailbox(db: Session, review: SendReview, message: Message, account_id):
    """The mailbox a reviewer chose, or 422: it must be this user's, switched
    on, and allowed to mail for the campaign's client. One answer for every
    reason, so another account's mailbox cannot be probed (R-C4)."""
    from app.services import client_workspaces, custom_smtp_service  # noqa: PLC0415

    strategy = _strategy_of(db, message)
    for box in custom_smtp_service.list_accounts(db, review.user_id):
        if (box.id == account_id and message.channel is ChannelType.EMAIL
                and strategy is not None and client_workspaces.domain_allowed(
                    db, strategy, box.email_address) is None):
            return box
    raise HTTPException(status_code=422, detail={
        "error": "sender_mailbox_unavailable",
        "message": "that mailbox cannot send this email; choose an active one"})


def _still_spam(db: Session, message: Message | None, subject: str | None,
                body: str | None) -> list[str]:
    """What the spam gate would hold these words for at send time. Asked when
    a person approves, so they learn it now and not from a returned email."""
    from app.services import spam_gate  # noqa: PLC0415

    if message is None or message.channel is not ChannelType.EMAIL or not spam_gate.enabled(db):
        return []
    report = spam_gate.check_final(db, message, subject, body)
    return spam_gate.explain(report) if report.tagged else []


def _apply_approval(db: Session, review: SendReview, *, actor_user_id=None,
                    note: str | None = None, subject: str | None = None,
                    body: str | None = None, sender_account_id=None,
                    now: datetime | None = None) -> None:
    """The ONE writer of the approved transition. Does NOT commit.

    Both `approve` (one review) and `approve_many` (the queue) go through
    here. A rule enforced in one caller only is enforced for one caller only
    -- that is exactly how the connector tools came to decide reviews the
    routes refused (MEMORY.md M-93), and re-implementing this transition for
    bulk would reopen it. 409 unless pending.
    """
    _require_pending(review)
    now = now or _now()
    message = db.get(Message, review.message_id)
    spam = _still_spam(db, message,
                       subject if subject is not None else review.subject_snapshot,
                       body if body is not None else review.body_snapshot)
    if spam:
        raise HTTPException(status_code=422, detail={
            "error": "still_tagged_as_spam", "message": "still tagged as spam: " + " ".join(spam)})
    if sender_account_id is not None and message is not None:
        # Before anything is written, so a refusal changes nothing. The send
        # path honours it: approved_sender_ref.
        message.sender_ref = f"smtp:{_chosen_mailbox(db, review, message, sender_account_id).id}"
    review.status = APPROVED
    review.decided_at = now
    review.decided_by_user_id = (actor_user_id
                                 if isinstance(actor_user_id, uuid_module.UUID)
                                 else uuid_module.UUID(str(actor_user_id))) if actor_user_id else None
    review.decision_note = (note or "")[:500] or None
    if subject is not None or body is not None:
        review.edited_subject = (subject if subject is not None
                                 else review.subject_snapshot)
        review.edited_body = body if body is not None else review.body_snapshot
        review.content_hash = content_hash(review.subject_snapshot, review.body_snapshot)

    if message is not None and message.status is MessageStatus.AWAITING_REVIEW:
        # Back into the ordinary queue. The next dispatch tick sends it, and
        # the gate above will let it through because the hash matches.
        message.status = MessageStatus.SCHEDULED
        message.scheduled_at = now
        message.error = None


def approve(db: Session, review: SendReview, *, actor_user_id=None, note: str | None = None,
            subject: str | None = None, body: str | None = None,
            sender_account_id=None, now: datetime | None = None) -> SendReview:
    """Approve one review, optionally with an edit, and return its message to
    the queue.

    Editing re-hashes: what the reviewer read and changed is what the send
    path will check against before transmitting. 409 unless pending.
    `sender_account_id` moves the email to another of the user's mailboxes.
    """
    _apply_approval(db, review, actor_user_id=actor_user_id, note=note, subject=subject,
                    body=body, sender_account_id=sender_account_id, now=now)
    db.commit()
    return review


def approve_many(db: Session, user_id, review_ids, *, actor_user_id=None,
                 now: datetime | None = None) -> dict:
    """Approve many of ONE user's pending reviews, in one transaction.

    Takes no edit: editing is a per-message act, so this approves the copy as
    the reviewer read it in the queue. Every message still goes back to
    SCHEDULED and leaves through the ordinary dispatch path, so suppression,
    consent, unsubscribe, the daily send approval and every copy guard still
    run before anything transmits -- approving in bulk decides WHO waits for a
    human, never what the send path checks (R-L1).

    One bad id never aborts the rest: a review that is not this user's, or
    does not exist, is reported `not_found` (never distinguished, so another
    account's review cannot be probed), and one already decided is reported
    `already_decided` rather than silently re-approved. One the spam gate
    still tags is reported `tagged_as_spam` and stays pending: it needs an edit.
    """
    now = now or _now()
    seen: set = set()
    ordered = []
    for rid in review_ids:
        if rid not in seen:
            seen.add(rid)
            ordered.append(rid)

    owned = {
        row.id: row for row in db.execute(
            select(SendReview)
            .where(SendReview.user_id == user_id)
            .where(SendReview.id.in_(ordered))
        ).scalars().all()
    }

    items: list[dict] = []
    counts = {"approved": 0, "already_decided": 0, "not_found": 0, "tagged_as_spam": 0}
    for rid in ordered:
        review = owned.get(rid)
        if review is None:
            counts["not_found"] += 1
            items.append({"review_id": str(rid), "outcome": "not_found"})
            continue
        if review.status != PENDING:
            counts["already_decided"] += 1
            items.append({"review_id": str(rid), "outcome": "already_decided",
                          "status": review.status})
            continue
        if _still_spam(db, db.get(Message, review.message_id), review.subject_snapshot,
                       review.body_snapshot):
            counts["tagged_as_spam"] += 1
            items.append({"review_id": str(rid), "outcome": "tagged_as_spam"})
            continue
        _apply_approval(db, review, actor_user_id=actor_user_id, now=now)
        counts["approved"] += 1
        items.append({"review_id": str(rid), "outcome": "approved"})

    db.commit()
    return {"requested": len(ordered), **counts, "items": items}


def reject(db: Session, review: SendReview, *, actor_user_id=None, note: str | None = None,
           now: datetime | None = None) -> str:
    """Reject: this message is never sent. 409 unless the review is pending.
    Returns what this call did, one of the OUTCOME_* codes.

    The message is CANCELLED, not skipped. For a sequence step,
    advance_after_reject then decides the enrollment: after a first touch was
    sent it is left running -- rejecting one badly-timed email should not end
    the relationship -- and the sequence ADVANCES exactly as a skipped step
    does (schedule_next_step with counts_as_sent=False), or completes on the
    last step, so the follow-up sweep cannot re-create the rejected step. When
    the rejected step WAS the first touch the enrollment is STOPPED: every
    later step is written as a follow-up to the one before it. Messages that
    are not sequence steps (Reply Copilot answers, re-engagement touches)
    advance nothing, and a message no longer waiting or scheduled is left as
    it is (OUTCOME_NOT_CANCELLED).
    """
    _require_pending(review)
    now = now or _now()
    review.status = REJECTED
    review.decided_at = now
    review.decided_by_user_id = (actor_user_id
                                 if isinstance(actor_user_id, uuid_module.UUID)
                                 else uuid_module.UUID(str(actor_user_id))) if actor_user_id else None
    review.decision_note = (note or "")[:500] or None

    message = db.get(Message, review.message_id)
    cancelled = message is not None and message.status in (MessageStatus.AWAITING_REVIEW,
                                                           MessageStatus.SCHEDULED)
    if cancelled:
        message.status = MessageStatus.CANCELLED
        message.error = f"{REJECTED_ERROR_PREFIX}{review.decision_note or 'no reason given'}"
    db.commit()
    if not cancelled:
        return OUTCOME_NOT_CANCELLED
    if message.origin is not None:
        return OUTCOME_MESSAGE_ONLY
    return advance_after_reject(db, message, now)


#: message.error prefix of a step a reviewer rejected. The follow-up sweep
#: reads it (outreach_tasks._rejected_steps) so it never re-creates the step.
REJECTED_ERROR_PREFIX = "rejected in review: "


#: decision_note prefix of a review the SYSTEM closed (no reviewer). The
#: marker is what tells history apart from a person's rejection: review_out
#: exposes it as `closed_by_system` and the queue labels it (gaps-sweep-2
#: review L6). Kept in the note rather than a new status value so no stored
#: status vocabulary, filter or frontend type changes.
SYSTEM_CLOSED_PREFIX = "closed by system: "


def closed_by_system(review: SendReview) -> bool:
    return (review.status == REJECTED and review.decided_by_user_id is None
            and (review.decision_note or "").startswith(SYSTEM_CLOSED_PREFIX))


def close_for_cancelled(db: Session, message_ids, *, note: str,
                        now: datetime | None = None) -> int:
    """Close the PENDING reviews of messages the system just cancelled (a
    stopped enrollment). Closed as REJECTED -- "this message is never sent",
    which is what happened -- with no reviewer (decided_by_user_id NULL) and
    a note "closed by system: <stop reason>" (SYSTEM_CLOSED_PREFIX), so the
    queue no longer asks a person to decide something already decided and
    history never shows it as a person's rejection. Unlike reject() it does
    NOT advance the sequence: the enrollment is stopped. Does not commit.
    Returns the count."""
    ids = [mid for mid in message_ids if mid is not None]
    if not ids:
        return 0
    now = now or _now()
    rows = db.execute(select(SendReview).where(SendReview.message_id.in_(ids),
                                               SendReview.status == PENDING)).scalars().all()
    for review in rows:
        review.status = REJECTED
        review.decided_at = now
        review.decided_by_user_id = None
        review.decision_note = f"{SYSTEM_CLOSED_PREFIX}{note or 'message cancelled'}"[:500]
    return len(rows)


def advance_after_reject(db: Session, message: Message, now: datetime) -> str:
    """Move an ACTIVE enrollment past a rejected step (see reject()). Returns
    the OUTCOME_* code of what it did, decided here and not re-derived later.

    When the rejected step was the FIRST touch -- nothing in this sequence
    was ever SENT to the lead (_first_touch_sent) -- the enrollment is stopped
    instead, PAUSED ones included: an out-of-office hold resumes to ACTIVE
    with nothing scheduled, the stranded state the stop exists to prevent. A
    paused enrollment that HAS been written to stays paused; the follow-up
    sweep walks past the rejected step when it resumes.

    NOT when the sequence is already past this step -- advancing again would
    schedule the next step a second time (a double send) and rewind
    current_step. "Already past" = the enrollment's current_step is at or
    beyond the rejected step, or a LATER step of this enrollment already has
    a message that is sent or will still go out (scheduled, sending, waiting
    in review, or held by a guard). That happens when a sweep copy of the held
    step was sent before the review was decided (the pre-fix duplicate), or
    when a second decision path ran first. Shared by reject() and the send
    chokepoint's rejected-in-review branch."""
    from sqlalchemy import or_  # noqa: PLC0415

    from app.db.models import EnrollmentStatus, SequenceEnrollment  # noqa: PLC0415
    from app.services import send_holds, sequence_engine  # noqa: PLC0415

    enrollment = db.execute(select(SequenceEnrollment).where(
        SequenceEnrollment.sequence_id == message.sequence_id,
        SequenceEnrollment.lead_id == message.lead_id)).scalar_one_or_none()
    if enrollment is None:
        return OUTCOME_MESSAGE_ONLY
    if enrollment.status not in (EnrollmentStatus.ACTIVE, EnrollmentStatus.PAUSED):
        return OUTCOME_UNCHANGED
    if (enrollment.current_step or 0) >= message.step_no:
        return OUTCOME_UNCHANGED
    later = db.execute(select(Message.id).where(
        Message.sequence_id == message.sequence_id,
        Message.lead_id == message.lead_id,
        Message.step_no > message.step_no,
        or_(Message.status.in_((*send_holds.PENDING_STATUSES, MessageStatus.SENT)),
            send_holds.held_clause()),
    ).limit(1)).scalars().first()
    if later is not None:
        return OUTCOME_UNCHANGED
    if not (enrollment.steps_sent or 0) and not _first_touch_sent(db, message):
        # Not "leave it ACTIVE with nothing scheduled": that strands the
        # enrollment where no screen reports it and the completion metric
        # counts it as running for ever. A stop is visible and categorised.
        sequence_engine.stop_enrollment(db, enrollment, FIRST_TOUCH_REJECTED_REASON, now=now)
        logger.info("enrollment %s stopped: first touch (step %s) rejected in review",
                    enrollment.id, message.step_no)
        return OUTCOME_STOPPED_NO_FIRST_TOUCH
    if enrollment.status is EnrollmentStatus.PAUSED:
        return OUTCOME_PAUSED
    sequence_engine.schedule_next_step(db, message, now=now, counts_as_sent=False)
    return (OUTCOME_COMPLETED if enrollment.status is EnrollmentStatus.COMPLETED
            else OUTCOME_ADVANCING)


#: stop_reason of an enrollment whose first touch a reviewer rejected.
#: sequence_completion categorises it as REVIEW_REJECTED (authorised: a person
#: decided). 27 characters; the column is VARCHAR(100) and Postgres enforces it.
FIRST_TOUCH_REJECTED_REASON = "review_rejected_first_touch"


def _first_touch_sent(db: Session, message: Message) -> bool:
    """Has this lead received ANY step of this message's sequence?

    Per SEQUENCE, not per lead: contact through another sequence does not
    make a later step a follow-up. SENT only -- a skipped, failed or cancelled
    step was never received. The caller also accepts the enrollment's own
    steps_sent, which survives a message row that was later erased."""
    return db.execute(select(Message.id).where(
        Message.sequence_id == message.sequence_id,
        Message.lead_id == message.lead_id,
        Message.origin.is_(None),
        Message.status == MessageStatus.SENT,
    ).limit(1)).scalars().first() is not None


# --- What a rejection did: returned by reject(), never re-derived on a read
OUTCOME_STOPPED_NO_FIRST_TOUCH = "enrollment_stopped_no_first_touch"
OUTCOME_ADVANCING = "sequence_advancing"
OUTCOME_COMPLETED = "sequence_completed"
OUTCOME_UNCHANGED = "enrollment_unchanged"
OUTCOME_PAUSED = "enrollment_paused"
OUTCOME_MESSAGE_ONLY = "message_cancelled"
OUTCOME_NOT_CANCELLED = "message_not_cancelled"

OUTCOME_TEXT = {
    OUTCOME_STOPPED_NO_FIRST_TOUCH: ("message cancelled; enrollment stopped: no first touch "
                                     "was sent, so no follow-up will go out"),
    OUTCOME_ADVANCING: "message cancelled; sequence advancing to its next step",
    OUTCOME_COMPLETED: "message cancelled; it was the last step, sequence completed",
    OUTCOME_UNCHANGED: ("message cancelled; the enrollment had already ended or moved past "
                        "this step and was not changed"),
    OUTCOME_PAUSED: "message cancelled; the enrollment is paused and was not advanced",
    OUTCOME_MESSAGE_ONLY: "message cancelled; no sequence enrollment was changed",
    OUTCOME_NOT_CANCELLED: ("the message was no longer waiting to send (already sending, sent or "
                            "cancelled), so this call cancelled nothing and changed no enrollment"),
}


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


def _sender_and_body(db: Session, review: SendReview, message: Message | None,
                     body: str | None, pool=None) -> tuple[dict | None, str | None]:
    """(the mailbox this email leaves from, the body as it will be sent).

    `state`: ready | off (switched off or removed: another active mailbox
    sends it unless the reviewer picks one). None when no custom mailbox is on
    record. An unsent body is shown with that mailbox's signature, exactly as
    the send path writes it (mailbox_signature.sign)."""
    from app.services import mailbox_signature  # noqa: PLC0415

    ref = (message.sender_ref or "") if message is not None else ""
    if not ref.startswith("smtp:"):
        return None, body
    try:
        box = db.get(CustomSmtpAccount, uuid_module.UUID(ref[len("smtp:"):]))
    except ValueError:
        box = None
    if box is None or box.user_id != review.user_id:
        return None, body
    ready = box.is_active and box.removed_at is None
    if ready and message.status in (MessageStatus.AWAITING_REVIEW, MessageStatus.SCHEDULED):
        body = mailbox_signature.sign(db, _strategy_of(db, message), box, body, pool=pool)
    return {"id": str(box.id), "email_address": box.email_address,
            "display_name": box.display_name, "state": "ready" if ready else "off"}, body


def review_out(db: Session, review: SendReview, *, reject_outcome: str | None = None,
               pool=None) -> dict:
    """`reject_outcome` is what reject() just returned; a GET or a listing has
    none, and nothing is queried to guess one."""
    lead = db.get(Lead, review.lead_id) if review.lead_id else None
    message = db.get(Message, review.message_id)
    sender, body = _sender_and_body(db, review, message,
                                    review.edited_body or review.body_snapshot, pool)
    return {
        "id": str(review.id),
        "message_id": str(review.message_id),
        "status": review.status,
        "triggers": review.triggers_json or [],
        "subject": review.edited_subject or review.subject_snapshot,
        "body": body,
        "sender": sender,
        "edited": bool(review.edited_body or review.edited_subject),
        "channel": message.channel.value if message else None,
        "step_no": message.step_no if message else None,
        "message_status": message.status.value if message else None,
        "lead": ({"id": str(lead.id), "full_name": lead.full_name, "title": lead.title,
                  "company": lead.company, "email": lead.email} if lead else None),
        "decision_note": review.decision_note,
        "decided_at": review.decided_at.isoformat() if review.decided_at else None,
        "decided_by_user_id": (str(review.decided_by_user_id)
                               if review.decided_by_user_id else None),
        # Closed by the system when the sequence stopped -- not a person's
        # rejection (close_for_cancelled).
        "closed_by_system": closed_by_system(review),
        # What the rejection did -- in the reject call's own response only.
        "reject_outcome": reject_outcome,
        "reject_outcome_detail": OUTCOME_TEXT.get(reject_outcome),
        "created_at": review.created_at.isoformat() if review.created_at else None,
    }


def queue(db: Session, user_id, *, status: str = PENDING, limit: int = 50,
          offset: int = 0) -> dict:
    """One user's review queue, oldest first — a queue, not a feed. The
    message that has been waiting longest is the one most at risk of going
    stale."""
    base = select(SendReview).where(SendReview.user_id == user_id)
    if status != "all":
        base = base.where(SendReview.status == status)
    rows = db.execute(
        base.order_by(SendReview.created_at.asc()).offset(offset).limit(limit)
    ).scalars().all()
    total = len(db.execute(
        select(SendReview.id).where(SendReview.user_id == user_id)
        .where(SendReview.status == status) if status != "all"
        else select(SendReview.id).where(SendReview.user_id == user_id)).all())
    from app.services import custom_smtp_service  # noqa: PLC0415

    # Read once for the page, not once per row (held in names on purpose: the
    # session's identity map keeps only what something still refers to).
    boxes = custom_smtp_service.list_accounts(db, user_id, include_inactive=True,
                                              include_removed=True)
    messages = db.execute(select(Message).where(
        Message.id.in_([row.message_id for row in rows]))).scalars().all()
    leads = db.execute(select(Lead).where(
        Lead.id.in_([row.lead_id for row in rows if row.lead_id]))).scalars().all()
    logger.debug("review page: %d messages, %d leads", len(messages), len(leads))

    paused = vip_paused_until(db, user_id)
    return {"total": total, "limit": limit, "offset": offset, "status": status,
            "vip_hold_paused_until": paused.isoformat() if paused else None,
            # The mailboxes a reviewer may choose from.
            "mailboxes": [{"id": str(box.id), "email_address": box.email_address,
                           "display_name": box.display_name}
                          for box in boxes if box.is_active and box.removed_at is None],
            "items": [review_out(db, row, pool=boxes) for row in rows]}


def pending_count(db: Session, user_id) -> int:
    return len(db.execute(
        select(SendReview.id).where(SendReview.user_id == user_id,
                                    SendReview.status == PENDING)).all())
