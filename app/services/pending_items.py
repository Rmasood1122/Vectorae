"""The "Needs approval" tab: everything on ONE account that waits for a person.

Spec: docs/features/needs-approval-tab.md. Read-only -- this module decides
nothing and changes nothing. Each item says where it is handled
(`action_url`) and, only where an EXISTING approve route can take it as it
stands, how to call that route (`approve`: method, path, body). Approving
always goes through that route, with every check it already makes.

    category            built from                      approve inline?
    send_approval       daily_send_approval.state()     yes, per channel
                        + messages the gate has parked  (LinkedIn: link only --
                                                        it needs the risk
                                                        acknowledgement)
    send_review         send_reviews (pending)          yes; the item carries
                                                        the subject and an
                                                        excerpt of the body
    copy_guard_hold     messages (SCHEDULED + a copy    never: the fix is an
                        guard's error prefix)           edit to the step brief
                                                        (or, for a placeholder
                                                        sign-off, the sender
                                                        name)
    held_message        messages a guard holds, that    never: one item per
                        failed for good (HELD_* below;  (strategy, reason),
                        the terminal ones are bounded   with a count
                        -- see TERMINAL_KINDS), or that
                        wait because the account has
                        no sender at all (NO_SENDER_*)
    flagged_lead        leads (status flagged)          never: one item per
                                                        strategy, with a count
    reply_draft         reply_drafts (pending)          no: read it first
    sequence_approval   sequences (pending_approval)    no: may need a lawful-
                                                        basis confirmation
    autopilot_hold      autopilot_launches (paused) +   no: Autopilot is
                        messages waiting for channel    confirmed on the
                        confirmation                    strategy page
    mailbox_inactive    custom_smtp_accounts: rows      no: at most ONE item;
                        exist and NONE is active --     switched back on in
                        unless mail is already waiting  Settings ("Not
                        for a sender (then the          sending")
                        held_message item says so)
    inbox_reply         inbound_replies (unhandled)     no: needs an answer
    linkedin_task       linkedin_tasks (pending)        no: reviewed per task

WHO MAY APPROVE INLINE. A descriptor is offered only to a caller the route it
names would accept (approve_refusal below): otherwise the item keeps its link
and says who can approve. The route still decides -- this only stops the page
offering a button that answers 403.

TENANCY (R-C4). `user_id` is the account owner. Every query below filters on
it: directly where the table carries the owner (send_reviews, reply_drafts,
linkedin_tasks, daily_send_approvals, custom_smtp_accounts), otherwise through
lead -> strategy -> product.user_id or strategy -> product.user_id. There is
no lookup by a bare id.

COUNTS ARE TOTALS. `summary.by_category` is counted in SQL (a window count
over the unlimited result, read with the page), not `len()` of a capped list,
so the page can say "showing 50 of 73" instead of presenting a page as the
whole queue (MEMORY.md M-97).

SEND REVIEWS ARRIVE ONE AT A TIME. A send review is created when a message is
RENDERED, which happens at send time (send_review.gate). They appear as each
message comes due -- not all at once after a pipeline run.

QUERIES ARE BOUNDED. Every list and every grouped query carries a SQL LIMIT
(MAX_ITEMS_PER_CATEGORY, or INBOX_SCAN_LIMIT for replies); a category reads
its page and its total in ONE statement (`count(*) OVER ()`, after the GROUP
BY for a grouped one), and no item costs a query of its own.
tests/test_pending_items.py pins the statement count (MAX_STATEMENTS).

Nothing here is logged: titles and details carry lead names, and a send
review item carries the held copy.
"""

from __future__ import annotations

import uuid as uuid_module
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import String, and_, case, cast, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.db.models import (
    AutopilotLaunch,
    CustomSmtpAccount,
    EnrollmentStatus,
    InboundReply,
    Lead,
    LeadStatus,
    LinkedInTask,
    Message,
    MessageStatus,
    Product,
    ReplyDraft,
    SendReview,
    Sequence,
    SequenceEnrollment,
    SequenceStatus,
    Strategy,
)
from app.services import (
    autopilot,
    generated_copy_guard,
    rbac,
    reply_copilot,
    send_holds,
    send_review,
)
from app.services import daily_send_approval as dsa
from app.services import inbox as inbox_svc
from app.services import sequence_engine as engine

SEND_APPROVAL = "send_approval"
SEND_REVIEW = "send_review"
COPY_GUARD_HOLD = "copy_guard_hold"
HELD_MESSAGE = "held_message"
FLAGGED_LEAD = "flagged_lead"
REPLY_DRAFT = "reply_draft"
SEQUENCE_APPROVAL = "sequence_approval"
AUTOPILOT_HOLD = "autopilot_hold"
MAILBOX_INACTIVE = "mailbox_inactive"
INBOX_REPLY = "inbox_reply"
LINKEDIN_TASK = "linkedin_task"

#: The ONE fixed set, in display order. frontend/src/lib/api/pending.ts
#: PENDING_CATEGORIES mirrors it key for key (frontend/src/tests/pendingApi.test.ts).
CATEGORIES: tuple[str, ...] = (SEND_APPROVAL, SEND_REVIEW, COPY_GUARD_HOLD, HELD_MESSAGE,
                               FLAGGED_LEAD, REPLY_DRAFT, SEQUENCE_APPROVAL, AUTOPILOT_HOLD,
                               MAILBOX_INACTIVE, INBOX_REPLY, LINKEDIN_TASK)

#: Rows returned per category. The count beside it is always the total.
MAX_ITEMS_PER_CATEGORY = 50

#: Unhandled replies read to find distinct people waiting (machine replies and
#: a second reply from the same lead are dropped in Python, so this category's
#: count is exact only up to this many rows -- see the spec, "Limits").
INBOX_SCAN_LIMIT = 500
#: Characters of a reply's body read for its one-line excerpt. The row is
#: never loaded whole: a body can be a long quoted thread.
INBOX_BODY_PREFIX_CHARS = 600

#: error prefix -> the reason shown for a message a copy guard is holding.
COPY_GUARD_REASONS: dict[str, str] = {
    generated_copy_guard.ATTACHMENT_ERROR_PREFIX:
        "The copy says a file is attached, and an email from here cannot carry one",
    generated_copy_guard.RESEARCH_ERROR_PREFIX:
        "The copy claims research on this prospect that was not done",
    generated_copy_guard.SIGNOFF_ERROR_PREFIX:
        "The email was written with a placeholder where a name or company should be",
    generated_copy_guard.PLACEHOLDER_ERROR_PREFIX:
        "The copy carries a template placeholder, such as [prospect_company], that "
        "nothing fills",
}

#: What to do about a copy-guard hold, where it is NOT "edit the brief" alone.
#: `{step_no}` is the held message's step. A prefix with no entry gets
#: _COPY_GUARD_DEFAULT_ADVICE.
_COPY_GUARD_DEFAULT_ADVICE = ("Edit the step {step_no} brief; the message is written again "
                              "from the new brief and sends if it is clean.")
_COPY_GUARD_ADVICE: dict[str, str] = {
    generated_copy_guard.SIGNOFF_ERROR_PREFIX:
        ("Check the sender name on the sending mailbox or your account, and the text of "
         "step {step_no}; the message is written again at its next attempt and sends if "
         "it is signed with a real name."),
}

SEND_APPROVAL_URL = dsa.APPROVAL_PATH
SEND_APPROVAL_APPROVE_PATH = "/send-approval/approve"
SEND_REVIEW_URL = "/campaigns?tab=review"
#: /team opens on Members; `?tab=approvals` selects the tab that lists launches.
SEQUENCE_APPROVAL_URL = "/team?tab=approvals"
LINKEDIN_TASK_URL = "/network"
MAILBOX_URL = "/settings?tab=integrations"
PLAN_URL = "/usage"

#: Characters of a held message's body shown on a send-review card.
BODY_EXCERPT_CHARS = 320

# --- held_message: what is stored, read from the code that writes it --------
# FAILED + one of send_holds.HOLD_PREFIXES (the three guard holds), or FAILED
# with the text app/workers/outreach_tasks.py writes for copy the model or the
# guardrails refused, or status NEEDS_TEMPLATE (a WhatsApp step that failed
# closed). In tests/test_pending_items.py the guard holds, the refusal and the
# forbidden phrase are produced by their real writers; NEEDS_TEMPLATE is a
# hand-written row (that file's docstring lists which is which).
NOT_AN_EMAIL_PREFIX = "generated copy is not an email"   # blocked_copy_not_an_email
FORBIDDEN_PHRASE_PREFIX = "forbidden phrase: "           # blocked_forbidden_phrase
NOT_AN_EMAIL_KIND = "not_an_email"
FORBIDDEN_PHRASE_KIND = "forbidden_phrase"
NEEDS_TEMPLATE_KIND = "needs_template"

#: TERMINAL kinds: nothing retries, releases or cancels such a message (the
#: send path writes the status and returns; there is no release path like
#: send_holds.release), so without a bound the item would never clear. Two
#: rules bound them (_terminal_still_open). The guard holds are NOT terminal:
#: each has a releaser (bounce_shield / champion_tracker release on a new
#: verdict, plan_holds.release_sweep on the beat) and stays listed until then.
TERMINAL_KINDS: tuple[str, ...] = (NOT_AN_EMAIL_KIND, FORBIDDEN_PHRASE_KIND,
                                   NEEDS_TEMPLATE_KIND)
#: A terminal failure is listed for this many days after the row was last
#: written (messages.updated_at -- the failure itself, since nothing touches
#: the row afterwards).
HELD_FAILURE_MAX_AGE_DAYS = 14
#: A later message in one of these states means the conversation moved on.
SUPERSEDING_STATUSES = (MessageStatus.SCHEDULED, MessageStatus.SENT)

_TERMINAL_NOTE = (f"This message is not retried. It leaves this list after "
                  f"{HELD_FAILURE_MAX_AGE_DAYS} days, or when a later message to the same "
                  "lead in this sequence is scheduled or sent.")

_HELD_ADVICE: dict[str, str] = {
    send_holds.BOUNCE_SHIELD_PREFIX:
        "The address is not verified as safe to send to. Re-verify it, or override "
        "the block on the lead.",
    send_holds.CHAMPION_TRACKER_PREFIX:
        "The role on file is too old to trust. It is released when re-verification "
        "confirms the role; check the lead if it stays held.",
    send_holds.PLAN_LIMIT_PREFIX:
        "The current plan does not cover this channel or step. It is released when "
        "the plan covers it again.",
    send_holds.SEND_RETRIES_PREFIX:
        "It failed every time it was tried and did not go out. Check the mailbox, then "
        "send it again.",
}

# --- held_message: mail waiting because the account has NO sender -----------
# SCHEDULED + send_holds.NO_SENDER_PREFIX, written by the send path
# (outreach_tasks._defer_no_sender) and cleared by it the next time a sender
# is found. Not terminal and not a guard hold: the row is retried hourly and
# goes out by itself once a person connects a mailbox -- which is the part
# that needs a person, so it is listed. The OTHER sender deferrals are not:
# the daily limit (send_holds.DAILY_CAP_PREFIX) and a pool at its cap clear
# with no one doing anything.
NO_SENDER_KIND = "no_sender"
_NO_SENDER_LABEL = "No sending account"
_NO_SENDER_ADVICE = ("No active custom SMTP mailbox and no Gmail account was connected when "
                     "these were last tried. Add a mailbox or connect Gmail in Settings > "
                     "Integrations; a switched-off SMTP mailbox is listed there under "
                     "\"Not sending\", where it can be tested and switched back on. The "
                     "messages are kept, tried again every hour, and go out once a sender "
                     "is connected.")

#: How the detail describes the messages of a kind (default: _HELD_STATE_DEFAULT).
_HELD_STATE_DEFAULT = "will not send"
_HELD_STATE: dict[str, str] = {NO_SENDER_KIND: "cannot be sent yet"}

#: (error prefix, kind, label, what to do) for every FAILED-status hold. The
#: guard holds take their kind and label from send_holds.hold_of -- the "On
#: hold" badge -- so the two cannot disagree, and a prefix added to
#: HOLD_PREFIXES is listed here without an edit.
HELD_FAILED_PREFIXES: tuple[tuple[str, str, str, str], ...] = tuple(
    (prefix,
     send_holds.hold_of(MessageStatus.FAILED, prefix)["kind"],
     send_holds.hold_of(MessageStatus.FAILED, prefix)["label"],
     _HELD_ADVICE.get(prefix, "Held by a send guard; open the lead to see why."))
    for prefix in send_holds.HOLD_PREFIXES
) + (
    (NOT_AN_EMAIL_PREFIX, NOT_AN_EMAIL_KIND, "Not an email",
     ("The model wrote a refusal or a note instead of an email. Editing the step brief "
      f"changes the messages written after the edit, not this one. {_TERMINAL_NOTE}")),
    (FORBIDDEN_PHRASE_PREFIX, FORBIDDEN_PHRASE_KIND, "Forbidden phrase",
     ("The copy used a phrase your guardrails forbid. Editing the step brief or the "
      f"phrase list changes the messages written after the edit, not this one. "
      f"{_TERMINAL_NOTE}")),
)
_NEEDS_TEMPLATE_LABEL = "WhatsApp template needed"
_NEEDS_TEMPLATE_ADVICE = ("A WhatsApp step could not be sent as free text. It needs an "
                          "approved template, or the 24-hour window to be open, for the "
                          f"steps that follow. {_TERMINAL_NOTE}")

#: messages.error of a message Autopilot holds because its channel is outside
#: the confirmed channel mode (autopilot.send_hold). The "waiting" and "check
#: could not run" variants clear without a person and are not listed.
AUTOPILOT_CHANNEL_HOLD = f"{autopilot.HOLD_PREFIX}held -- "

APPROVE_NEEDS_MANAGER = ("Approving automatic sending needs an owner or manager in this "
                         "workspace.")
APPROVE_NEEDS_PERSON = ("Approving automatic sending needs a person signed in; a personal "
                        "API key cannot make this decision.")


def _uuid(value) -> uuid_module.UUID:
    return value if isinstance(value, uuid_module.UUID) else uuid_module.UUID(str(value))


def _iso(value: datetime | None) -> str | None:
    """ISO 8601 UTC. SQLite hands back naive datetimes; they are UTC."""
    if value is None:
        return None
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _squash(text: str | None, limit: int = 160) -> str:
    return " ".join((text or "").split())[:limit]


def _who(lead: Lead | None) -> str:
    return (lead.full_name or lead.email or "a prospect") if lead is not None else "a prospect"


def _window_total(rows) -> int:
    """The `count(*) OVER ()` column (last in each row) of a limited query:
    the number of rows BEFORE the LIMIT. No rows means none."""
    return int(rows[0][-1]) if rows else 0


def _item(category: str, key, *, title: str, detail: str, created_at: datetime | None,
          action_url: str, approve: dict | None = None, **extra) -> dict:
    return {
        "id": f"{category}:{key}",
        "category": category,
        "title": title,
        "detail": detail,
        # The name this field had before the tab was rebuilt; same text.
        "description": detail,
        "created_at": _iso(created_at),
        "action_url": action_url,
        "approve": approve,
        **extra,
    }


def _approve(path: str, body: dict | None = None) -> dict:
    return {"method": "POST", "path": path, "body": body or {}}


def _owned_leads(user_id: uuid_module.UUID):
    """SQL: the ids of this account's leads (lead -> strategy -> product)."""
    return (select(Lead.id)
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id))


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def approve_refusal(approve: dict, role: str, is_person: bool) -> str | None:
    """Why the route `approve` names would refuse this caller, or None.

    Mirrors, and does not replace, the route's own checks: the daily approval
    needs a person who is an owner or manager (app/api/send_approval.py
    _require_person / _require_manager); every other descriptor is a POST the
    workspace gate decides (rbac.enforce, called for every member request)."""
    path = approve["path"]
    if path == SEND_APPROVAL_APPROVE_PATH:
        if not is_person:
            return APPROVE_NEEDS_PERSON
        if not rbac.at_least(role, "manager"):
            return APPROVE_NEEDS_MANAGER
        return None
    try:
        rbac.enforce(role, approve["method"], path)
    except HTTPException as exc:
        return str(exc.detail)
    return None


# --------------------------------------------------------------------------
# Daily send approval -- one item per channel that still needs a decision
# --------------------------------------------------------------------------


def parked_outside_queue(db: Session, user_id: uuid_module.UUID) -> dict[str, int]:
    """Messages the daily-approval gate has ALREADY parked that
    `daily_send_approval.queued_counts` does not count but an approval would
    still SEND, per channel.

    queued_counts is a forecast of what would send (active campaign, an
    enrollment that is neither paused nor stopped). A message parked before
    its enrollment was PAUSED or its campaign stopped is still parked, an
    approval releases it (`_release` filters on owner, SCHEDULED, the prefix
    and the channel only), and the send path then LEAVES it scheduled
    (`campaign_paused` / `enrollment_paused`) -- so the channel must still be
    listed.

    Not counted: a message whose enrollment is STOPPED or missing. Once
    released, the send path CANCELS it (`cancelled_stopped`,
    app/workers/outreach_tasks.py send_message_impl), so approving the channel
    would send nothing for it. (A Reply Copilot answer to the stop is already
    in queued_counts when its campaign is active.)"""
    enrollment = and_(SequenceEnrollment.sequence_id == Message.sequence_id,
                      SequenceEnrollment.lead_id == Message.lead_id)
    rows = db.execute(
        select(Message.channel, func.count(Message.id))
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        # Inner join: no enrollment, no count.
        .join(SequenceEnrollment, enrollment)
        .where(Product.user_id == user_id,
               Message.status == MessageStatus.SCHEDULED,
               Message.error.like(f"{dsa.ERROR_PREFIX}%"),
               SequenceEnrollment.status != EnrollmentStatus.STOPPED,
               or_(Strategy.campaign_state != engine.CAMPAIGN_ACTIVE,
                   SequenceEnrollment.status == EnrollmentStatus.PAUSED))
        .group_by(Message.channel)
    ).all()
    return {getattr(channel, "value", channel): int(n) for channel, n in rows}


def send_approval_items(db: Session, user_id: uuid_module.UUID,
                        now: datetime | None = None) -> tuple[list[dict], int]:
    """A gated channel is listed when today's approval does not cover it and
    automatic messages are waiting on it: due today (queued_counts) or already
    parked by the gate (parked_outside_queue). A DECLINED day is a decision,
    not a pending one. A channel with nothing waiting is not listed: approving
    it would release nothing."""
    state = dsa.state(db, user_id, now)
    if not state["enabled"] or state["status"] == dsa.DECLINED:
        return [], 0
    row = dsa.approval_for(db, user_id, datetime.fromisoformat(state["date"]).date())
    created_at = row.created_at if row is not None and row.created_at else (
        now or datetime.now(timezone.utc))
    approved = set(state["approved_channels"])
    parked = parked_outside_queue(db, user_id)
    items = []
    for channel in state["gated_channels"]:
        queued = int(state["queued"].get(channel, 0)) + parked.get(channel, 0)
        if channel in approved or queued <= 0:
            continue
        label = dsa.CHANNEL_LABELS[channel]
        noun = "message is" if queued == 1 else "messages are"
        linkedin = channel == "linkedin"
        items.append(_item(
            SEND_APPROVAL, f"{state['date']}:{channel}",
            title=f"Approve today's automatic {label} sending",
            detail=(f"{queued} automatic {label} {noun} waiting for today's approval "
                    f"({state['date']}, {state['timezone']})."
                    + (" LinkedIn needs its risk notice read first." if linkedin else "")),
            created_at=created_at,
            action_url=SEND_APPROVAL_URL,
            # LinkedIn needs linkedin_risk_acknowledged + the warning version
            # the person was SHOWN, so it is decided on its own page.
            approve=None if linkedin else _approve(SEND_APPROVAL_APPROVE_PATH,
                                                   {"channels": [channel]}),
            channel=channel, queued=queued,
        ))
    return items, len(items)


# --------------------------------------------------------------------------
# Send reviews -- one rendered message held for a person
# --------------------------------------------------------------------------


def send_review_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """The same rows GET /send-reviews lists: owned by the row's own user_id,
    which is what POST /send-reviews/{id}/approve checks too.

    Each item carries the copy the approval would send -- the reviewer's edit
    if there is one, else the snapshot taken when the message was held
    (send_reviews.subject_snapshot / body_snapshot, the words
    send_review.review_out reports) -- so nobody approves a message unread.
    The body is an excerpt; `body_truncated` says when there is more."""
    rows = db.execute(
        select(SendReview, Lead, Message, func.count().over())
        .outerjoin(Lead, Lead.id == SendReview.lead_id)
        .outerjoin(Message, Message.id == SendReview.message_id)
        .where(SendReview.user_id == user_id, SendReview.status == send_review.PENDING)
        .order_by(SendReview.created_at.asc(), SendReview.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = []
    for review, lead, message, _total in rows:
        why = ", ".join(str(t.get("label") or t.get("code") or "")
                        for t in (review.triggers_json or []) if isinstance(t, dict))
        where = (f"{message.channel.value} step {message.step_no}"
                 if message is not None else "message")
        company = f" at {lead.company}" if lead is not None and lead.company else ""
        body = " ".join((review.edited_body or review.body_snapshot or "").split())
        items.append(_item(
            SEND_REVIEW, review.id,
            title=f"Approve the message to {_who(lead)}{company}",
            detail=f"{where.capitalize()} is held for review"
                   + (f": {why}." if why else "."),
            created_at=review.created_at,
            action_url=SEND_REVIEW_URL,
            approve=_approve(f"/send-reviews/{review.id}/approve"),
            review_id=str(review.id),
            lead_id=str(review.lead_id) if review.lead_id else None,
            subject=review.edited_subject or review.subject_snapshot,
            body_excerpt=body[:BODY_EXCERPT_CHARS],
            body_truncated=len(body) > BODY_EXCERPT_CHARS,
        ))
    return items, _window_total(rows)


# --------------------------------------------------------------------------
# Copy-guard holds -- shown, never approvable
# --------------------------------------------------------------------------


def copy_guard_reason(error: str | None) -> tuple[str, str] | None:
    """(reason label, the guard's own text without its prefix), or None when
    the error is not a copy-guard hold."""
    text = error or ""
    for prefix, label in COPY_GUARD_REASONS.items():
        if text.startswith(prefix):
            return label, text[len(prefix):].strip()
    return None


def _copy_guard_advice(error: str | None, step_no) -> str:
    """What a person does about this hold (_COPY_GUARD_ADVICE, else the brief edit)."""
    text = error or ""
    for prefix, advice in _COPY_GUARD_ADVICE.items():
        if text.startswith(prefix):
            return advice.format(step_no=step_no)
    return _COPY_GUARD_DEFAULT_ADVICE.format(step_no=step_no)


def copy_guard_hold_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """Messages a copy guard parked: still SCHEDULED, a day out, with the
    guard's prefix on `error` (app/workers/outreach_tasks.py). The next render
    repeats the defect until its cause changes -- the step brief, or for a
    placeholder sign-off the sender name -- so there is nothing to approve:
    the item links to the sequence whose brief needs the edit.
    The message body is never read here."""
    held = or_(*[Message.error.like(f"{prefix}%") for prefix in COPY_GUARD_REASONS])
    where = (Message.lead_id.in_(_owned_leads(user_id)),
             Message.status == MessageStatus.SCHEDULED, held)
    rows = db.execute(
        select(Message.id, Message.error, Message.step_no, Message.created_at,
               Message.scheduled_at, Lead, Sequence, func.count().over())
        .join(Lead, Lead.id == Message.lead_id)
        .join(Sequence, Sequence.id == Message.sequence_id)
        .where(*where)
        .order_by(Message.created_at.asc(), Message.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = []
    for message_id, error, step_no, created_at, scheduled_at, lead, sequence, _total in rows:
        label, reason = copy_guard_reason(error) or ("Held by a copy check", "")
        items.append(_item(
            COPY_GUARD_HOLD, message_id,
            title=f"Step {step_no} of “{sequence.name}” is held for {_who(lead)}",
            detail=f"{label}. {_copy_guard_advice(error, step_no)}"
                   + (f" Detail: {_squash(reason, 300)}" if reason else ""),
            created_at=created_at,
            action_url=f"/campaigns?strategy={sequence.strategy_id}&tab=sequences",
            approve=None,
            reason_label=label,
            sequence_id=str(sequence.id), step_no=step_no,
            lead_id=str(lead.id), retry_at=_iso(scheduled_at),
        ))
    return items, _window_total(rows)


# --------------------------------------------------------------------------
# Held and failed messages a person must clear -- one item per (strategy, reason)
# --------------------------------------------------------------------------


def _no_sender_clause():
    """SQL: this message is deferred because its account has no sender."""
    return and_(Message.status == MessageStatus.SCHEDULED,
                Message.error.like(f"{send_holds.NO_SENDER_PREFIX}%"))


def _held_kinds() -> list[tuple[str, str, str, object]]:
    """(kind, label, what to do, SQL clause) for every listed hold. None of
    them overlaps copy_guard_hold: these are FAILED or NEEDS_TEMPLATE, except
    the no-sender deferral, which is SCHEDULED like a copy-guard hold but
    under a prefix of its own (a message carries one `error`)."""
    kinds = [(kind, label, advice,
              and_(Message.status == MessageStatus.FAILED, Message.error.like(f"{prefix}%")))
             for prefix, kind, label, advice in HELD_FAILED_PREFIXES]
    kinds.append((NEEDS_TEMPLATE_KIND, _NEEDS_TEMPLATE_LABEL, _NEEDS_TEMPLATE_ADVICE,
                  Message.status == MessageStatus.NEEDS_TEMPLATE))
    kinds.append((NO_SENDER_KIND, _NO_SENDER_LABEL, _NO_SENDER_ADVICE, _no_sender_clause()))
    return kinds


def _terminal_still_open(now: datetime):
    """SQL: a TERMINAL failure that is still worth a person's attention --
    written inside the last HELD_FAILURE_MAX_AGE_DAYS days, and not followed,
    for the same enrollment (sequence + lead), by a message for a LATER step,
    or a NEWER message for the same step, that is scheduled or sent."""
    later = aliased(Message)
    superseded = exists().where(
        later.sequence_id == Message.sequence_id,
        later.lead_id == Message.lead_id,
        later.id != Message.id,
        later.status.in_(SUPERSEDING_STATUSES),
        or_(later.step_no > Message.step_no,
            and_(later.step_no == Message.step_no, later.created_at > Message.created_at)))
    cutoff = now.astimezone(timezone.utc) - timedelta(days=HELD_FAILURE_MAX_AGE_DAYS)
    return and_(Message.updated_at >= cutoff, ~superseded)


def _held_url(kind: str, strategy_id, lead_id) -> str:
    if kind == NO_SENDER_KIND:
        return MAILBOX_URL          # the fix is a mailbox, not anything on the lead
    if kind == send_holds.hold_of(MessageStatus.FAILED,
                                  send_holds.PLAN_LIMIT_PREFIX)["kind"]:
        return PLAN_URL
    if kind == NEEDS_TEMPLATE_KIND:
        return f"/campaigns?strategy={strategy_id}&tab=templates"
    if lead_id is not None:
        # One lead: its page shows the held message, the reason and (for a
        # Bounce Shield block) the verdict and the override.
        return f"/leads/detail?id={lead_id}"
    return f"/campaigns?strategy={strategy_id}&tab=sequences"


def held_message_items(db: Session, user_id: uuid_module.UUID,
                       now: datetime | None = None) -> tuple[list[dict], int]:
    """Messages a send guard holds, that failed for good, or that wait because
    the account has no sender, grouped: one item per (strategy, reason) with a
    count. A terminal failure is listed only while _terminal_still_open says
    so. Neither the body nor the stored error text is read into an item.

    ONE statement: the kind is computed per message, the groups are counted,
    ordered and limited in SQL, the total number of groups rides along as a
    window count, and the lead of a one-lead group is read as min(lead id) --
    there is no query per item."""
    now = now or datetime.now(timezone.utc)
    kinds = _held_kinds()
    still_open = _terminal_still_open(now)
    kind = case(*[(clause, name) for name, _label, _advice, clause in kinds])
    releasable = [clause for name, _l, _a, clause in kinds if name not in TERMINAL_KINDS]
    terminal = [clause for name, _l, _a, clause in kinds if name in TERMINAL_KINDS]
    listed = or_(*releasable, and_(or_(*terminal), still_open))
    held = (select(Lead.strategy_id.label("strategy_id"), Product.name.label("name"),
                   kind.label("kind"), Message.id.label("message_id"),
                   Message.lead_id.label("lead_id"),
                   # As text: PostgreSQL 16 has no min(uuid).
                   cast(Message.lead_id, String(36)).label("lead_text"),
                   Message.created_at.label("created_at"))
            .join(Lead, Lead.id == Message.lead_id)
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id,
                   Message.status.in_((MessageStatus.FAILED, MessageStatus.NEEDS_TEMPLATE,
                                       MessageStatus.SCHEDULED)),
                   listed)
            .subquery())
    oldest = func.min(held.c.created_at)
    rows = db.execute(
        select(held.c.strategy_id, held.c.name, held.c.kind, func.count(held.c.message_id),
               func.count(func.distinct(held.c.lead_id)), oldest,
               func.min(held.c.lead_text), func.count().over())
        .group_by(held.c.strategy_id, held.c.name, held.c.kind)
        .order_by(oldest.asc(), held.c.strategy_id, held.c.kind)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    described = {name: (label, advice) for name, label, advice, _clause in kinds}
    items = []
    for strategy_id, name, kind_name, n, leads, first, lead_text, _total in rows:
        label, advice = described[kind_name]
        lead_id = uuid_module.UUID(str(lead_text)) if leads == 1 and lead_text else None
        items.append(_item(
            HELD_MESSAGE, f"{strategy_id}:{kind_name}",
            title=f"{label}: {_plural(n, 'message', 'messages')} held in “{name}”",
            detail=f"{_plural(n, 'message', 'messages')} to "
                   f"{_plural(leads, 'lead', 'leads')} "
                   f"{_HELD_STATE.get(kind_name, _HELD_STATE_DEFAULT)}. {advice}",
            created_at=first,
            action_url=_held_url(kind_name, strategy_id, lead_id),
            approve=None,
            kind=kind_name, reason_label=label, count=int(n), leads=int(leads),
            strategy_id=str(strategy_id), lead_id=str(lead_id) if lead_id else None,
        ))
    return items, _window_total(rows)


# --------------------------------------------------------------------------
# Flagged leads -- one item per strategy
# --------------------------------------------------------------------------


def flagged_lead_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """Leads at FLAGGED. Only VERIFIED is enrollable, and nothing promotes a
    flagged lead automatically: the manual flagged -> verified (or dropped)
    move in lead_status.ALLOWED_TRANSITIONS is the way out. One summary item
    per strategy, never one per lead; limited and counted in one statement."""
    oldest = func.min(Lead.created_at)
    rows = db.execute(
        select(Lead.strategy_id, Product.name, func.count(Lead.id), oldest,
               func.count().over())
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == user_id, Lead.status == LeadStatus.FLAGGED)
        .group_by(Lead.strategy_id, Product.name)
        .order_by(oldest.asc(), Lead.strategy_id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = [_item(
        FLAGGED_LEAD, strategy_id,
        title=f"{_plural(n, 'flagged lead', 'flagged leads')} in “{name}” "
              f"{'needs' if n == 1 else 'need'} a decision",
        detail="A flagged lead is not contacted: its email is risky or unconfirmed, or "
               "it has no named role. Move each one to verified to allow outreach, or "
               "drop it.",
        created_at=first,
        action_url=f"/leads?strategy={strategy_id}&status={LeadStatus.FLAGGED.value}",
        approve=None,
        count=int(n), strategy_id=str(strategy_id),
    ) for strategy_id, name, n, first, _total in rows]
    return items, _window_total(rows)


# --------------------------------------------------------------------------
# Reply Copilot drafts
# --------------------------------------------------------------------------


def reply_draft_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """Pending drafts, oldest first. Hidden while the feature flag is off:
    every /reply-copilot route answers 404 then, so the link would too."""
    if not reply_copilot.enabled(db):
        return [], 0
    rows = db.execute(
        select(ReplyDraft, Lead, func.count().over())
        .outerjoin(Lead, Lead.id == ReplyDraft.lead_id)
        .where(ReplyDraft.user_id == user_id, ReplyDraft.status == reply_copilot.PENDING)
        .order_by(ReplyDraft.created_at.asc(), ReplyDraft.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = []
    for draft, lead, _total in rows:
        company = f" at {lead.company}" if lead is not None and lead.company else ""
        how = ("Read it, then approve, edit or discard it." if draft.channel == "email"
               else "Read it, then copy it to LinkedIn or discard it.")
        items.append(_item(
            REPLY_DRAFT, draft.id,
            title=f"Review the drafted reply to {_who(lead)}{company}",
            detail=f"A {draft.channel} answer to their {draft.intent} is drafted. {how}",
            created_at=draft.created_at,
            action_url=f"/inbox?lead={draft.lead_id}",
            approve=None,
            draft_id=str(draft.id), lead_id=str(draft.lead_id), channel=draft.channel,
        ))
    return items, _window_total(rows)


# --------------------------------------------------------------------------
# Sequences awaiting a manager
# --------------------------------------------------------------------------


def sequence_approval_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    where = (Product.user_id == user_id,
             Sequence.status == SequenceStatus.PENDING_APPROVAL)
    rows = db.execute(
        select(Sequence, func.count().over())
        .join(Strategy, Strategy.id == Sequence.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*where)
        .order_by(Sequence.approval_requested_at.asc(), Sequence.created_at.asc(), Sequence.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = [_item(
        SEQUENCE_APPROVAL, sequence.id,
        title=f"Approve the launch of “{sequence.name}”",
        detail=f"A {sequence.channel.value} sequence is waiting for an owner or manager "
               "to approve its launch. Nothing in it sends until then.",
        created_at=sequence.approval_requested_at or sequence.created_at,
        action_url=SEQUENCE_APPROVAL_URL,
        approve=None,
        sequence_id=str(sequence.id), strategy_id=str(sequence.strategy_id),
    ) for sequence, _total in rows]
    return items, _window_total(rows)


# --------------------------------------------------------------------------
# Autopilot paused, or holding messages until channels are confirmed
# --------------------------------------------------------------------------


def autopilot_hold_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """One item per strategy whose Autopilot waits for a person: the row is
    switched on and PAUSED (the confirmation text changed, or daily approval
    no longer covers it -- autopilot._advance), or its messages on a channel
    outside the confirmed mode are held (autopilot.send_hold). Confirming is
    done on the strategy page, with the lawful-basis text in front of the
    person; nothing here can do it.

    ONE statement over this account's strategies (strategy -> product.user_id,
    and the held-message subquery carries the same owner filter): a strategy
    qualifies by its paused launch row (one per strategy,
    uq_autopilot_launches_strategy_id), by its held messages, or both."""
    held = (select(Lead.strategy_id.label("strategy_id"),
                   func.count(Message.id).label("n"),
                   func.min(Message.created_at).label("oldest"))
            .join(Lead, Lead.id == Message.lead_id)
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id, Message.status == MessageStatus.SCHEDULED,
                   Message.error.like(f"{AUTOPILOT_CHANNEL_HOLD}%"))
            .group_by(Lead.strategy_id)
            .subquery())
    paused = and_(AutopilotLaunch.strategy_id == Strategy.id,
                  AutopilotLaunch.enabled.is_(True),
                  AutopilotLaunch.state == autopilot.PAUSED)
    since = func.coalesce(AutopilotLaunch.updated_at, AutopilotLaunch.created_at,
                          held.c.oldest)
    rows = db.execute(
        select(Strategy.id, Product.name, AutopilotLaunch.id, AutopilotLaunch.state_reason,
               held.c.n, since, func.count().over())
        .join(Product, Product.id == Strategy.product_id)
        .outerjoin(AutopilotLaunch, paused)
        .outerjoin(held, held.c.strategy_id == Strategy.id)
        .where(Product.user_id == user_id,
               or_(AutopilotLaunch.id.is_not(None), held.c.n.is_not(None)))
        .order_by(since.asc(), Strategy.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = []
    for strategy_id, name, launch_id, state_reason, n, waiting_since, _total in rows:
        reason = ""
        if launch_id is not None:
            reason = _squash(state_reason, 400) or "Autopilot is paused."
        if n:
            waiting = (f"{_plural(n, 'message waits', 'messages wait')} on a channel this "
                       "strategy's Autopilot is not confirmed for. Confirm all channels on "
                       "the strategy page to release them.")
            reason = f"{reason} {waiting}".strip()
        items.append(_item(
            AUTOPILOT_HOLD, strategy_id,
            title=f"Autopilot for “{name}” is waiting for you",
            detail=reason,
            created_at=waiting_since,
            action_url=f"/strategies/detail?id={strategy_id}",
            approve=None,
            count=int(n or 0), strategy_id=str(strategy_id),
        ))
    return items, _window_total(rows)


# --------------------------------------------------------------------------
# No custom SMTP mailbox can send
# --------------------------------------------------------------------------

#: Stable key of the one mailbox item (there is no row it stands for).
MAILBOX_NONE_ACTIVE_KEY = "none_active"


def mailbox_inactive_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """At most ONE item: this account has custom SMTP mailbox rows and NOT ONE
    of them is active.

    Not one item per inactive mailbox, because the row cannot say why it is
    off: a pause sets is_active False, exactly what a rejected login does
    (MEMORY.md M-71), and no column tells them apart. A mailbox the owner
    REMOVED is different and is not counted at all: its password is erased,
    it carries `removed_at`, and its owner can neither see it nor switch it on
    (custom_smtp_service.remove_account). Rows that were removed BEFORE that
    change have no `removed_at` and still count. The settings card lists
    switched-off mailboxes (GET /smtp-accounts?include_inactive=true, the
    "Not sending" group of SmtpAccountsCard.tsx) and can test one and switch
    it back on, so the text points there
    (docs/features/inactive-mailboxes.md).

    With no active SMTP mailbox the send path uses Gmail when one is connected
    (outreach_tasks._account_for_strategy, MEMORY.md M-70), so the item says
    "no custom SMTP mailbox", not "nothing can send". Only a count is shown:
    never an address, a host, a username or anything about the credentials.

    NOT listed while this account has a message deferred for want of ANY
    sender (send_holds.NO_SENDER_PREFIX): that is the same cause, and the
    held_message item for it is the accurate one -- the send path found no
    active SMTP mailbox AND no Gmail account, so "from Gmail if there is one"
    and "nothing needs doing if you removed them on purpose" would both be
    wrong. One cause, one item. Read in the SAME statement (an EXISTS), with
    the owner filter of every other message query here."""
    waiting_for_a_sender = (select(Message.id)
                            .join(Lead, Lead.id == Message.lead_id)
                            .join(Strategy, Strategy.id == Lead.strategy_id)
                            .join(Product, Product.id == Strategy.product_id)
                            .where(Product.user_id == user_id, _no_sender_clause())
                            .exists())
    total, active, last_change, no_sender = db.execute(
        select(func.count(CustomSmtpAccount.id),
               func.coalesce(func.sum(case((CustomSmtpAccount.is_active.is_(True), 1),
                                           else_=0)), 0),
               func.max(CustomSmtpAccount.updated_at),
               waiting_for_a_sender)
        # A REMOVED mailbox is not "switched off": its owner cannot see it or
        # switch it on, so it is not counted (custom_smtp_service.remove_account).
        .where(CustomSmtpAccount.user_id == user_id,
               CustomSmtpAccount.removed_at.is_(None))
    ).one()
    total, active = int(total or 0), int(active or 0)
    if total == 0 or active > 0 or no_sender:
        return [], 0
    are = "is" if total == 1 else "are"
    item = _item(
        MAILBOX_INACTIVE, MAILBOX_NONE_ACTIVE_KEY,
        title="No custom SMTP mailbox can send",
        detail=(f"{_plural(total, 'custom SMTP mailbox', 'custom SMTP mailboxes')} {are} "
                "inactive and none is active: paused, or switched off after a "
                "rejected login. Email is sent from your connected Gmail account if there "
                "is one, and otherwise is not sent. Switched-off mailboxes are listed "
                "under \"Not sending\" in Settings > Integrations, where one can be "
                "tested and switched back on. If you switched them off on purpose, "
                "nothing needs doing."),
        created_at=last_change,
        action_url=MAILBOX_URL,
        approve=None,
        count=total,
    )
    return [item], 1


# --------------------------------------------------------------------------
# The two categories the tab already had
# --------------------------------------------------------------------------


def inbox_reply_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """People waiting for an answer: one item per lead, their oldest unhandled
    reply from a person. Only the columns an item needs are read -- the body
    as a prefix, never whole -- for at most INBOX_SCAN_LIMIT replies."""
    rows = db.execute(
        select(InboundReply.id, InboundReply.channel, InboundReply.received_at,
               InboundReply.created_at, InboundReply.classification,
               InboundReply.authenticity_kind,
               func.substr(InboundReply.body, 1, INBOX_BODY_PREFIX_CHARS).label("body_prefix"),
               Lead.id.label("lead_id"), Lead.full_name, Lead.email, Lead.company)
        .join(Lead, Lead.id == InboundReply.lead_id)
        .where(InboundReply.lead_id.in_(_owned_leads(user_id)),
               InboundReply.handled_at.is_(None))
        .order_by(InboundReply.received_at.asc(), InboundReply.id)
        .limit(INBOX_SCAN_LIMIT)
    ).all()
    seen: set = set()
    items = []
    for reply in rows:
        # is_from_a_person reads `classification` and `authenticity_kind` only.
        if reply.lead_id in seen or not inbox_svc.is_from_a_person(reply):
            continue
        seen.add(reply.lead_id)
        items.append(_item(
            INBOX_REPLY, reply.id,
            title=f"Reply to {reply.full_name or reply.email or 'a prospect'}",
            detail=f"{reply.company or ''} · {_squash(reply.body_prefix, 120)}".strip(" ·"),
            created_at=reply.received_at or reply.created_at,
            action_url=f"/inbox?lead={reply.lead_id}",
            approve=None,
            lead_id=str(reply.lead_id), reply_id=str(reply.id), channel=reply.channel,
        ))
    return items[:MAX_ITEMS_PER_CATEGORY], len(items)


def linkedin_task_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """LinkedIn tasks the user has not approved yet. Vectorae sends nothing on
    LinkedIn (R-L3): each task is approved, opened and sent by the user, on
    the page that shows its text and profile."""
    rows = db.execute(
        select(LinkedInTask, func.count().over())
        .where(LinkedInTask.user_id == user_id, LinkedInTask.status == "pending")
        .order_by(LinkedInTask.created_at.asc(), LinkedInTask.id)
        .limit(MAX_ITEMS_PER_CATEGORY)).all()
    items = [_item(
        LINKEDIN_TASK, task.id,
        title=f"LinkedIn {task.kind.replace('_', ' ')} to send yourself",
        detail=_squash(task.text, 120),
        created_at=task.created_at,
        action_url=LINKEDIN_TASK_URL,
        approve=None,
        task_id=str(task.id), lead_id=str(task.lead_id) if task.lead_id else None,
    ) for task, _total in rows]
    return items, _window_total(rows)


# --------------------------------------------------------------------------
# The tab
# --------------------------------------------------------------------------


def collect(db: Session, user_id, now: datetime | None = None, *,
            role: str = "owner", is_person: bool = True) -> dict:
    """Every item waiting for `user_id`, as a flat list in category order
    (oldest first inside a category), with total counts per category.

    `role` is the caller's role in the selected workspace and `is_person` is
    false for a personal API key. They change no item and no count -- only
    whether an item's `approve` descriptor is offered (approve_refusal)."""
    uid = _uuid(user_id)
    built = {
        SEND_APPROVAL: send_approval_items(db, uid, now),
        SEND_REVIEW: send_review_items(db, uid),
        COPY_GUARD_HOLD: copy_guard_hold_items(db, uid),
        HELD_MESSAGE: held_message_items(db, uid, now),
        FLAGGED_LEAD: flagged_lead_items(db, uid),
        REPLY_DRAFT: reply_draft_items(db, uid),
        SEQUENCE_APPROVAL: sequence_approval_items(db, uid),
        AUTOPILOT_HOLD: autopilot_hold_items(db, uid),
        MAILBOX_INACTIVE: mailbox_inactive_items(db, uid),
        INBOX_REPLY: inbox_reply_items(db, uid),
        LINKEDIN_TASK: linkedin_task_items(db, uid),
    }
    by_category = {category: built[category][1] for category in CATEGORIES}
    items = [item for category in CATEGORIES for item in built[category][0]]
    for item in items:
        refusal = approve_refusal(item["approve"], role, is_person) if item["approve"] else None
        if refusal:
            item["approve"] = None
        #: Why there is no inline approve for THIS caller (null otherwise).
        item["approve_blocked"] = refusal
    return {
        "categories": list(CATEGORIES),
        "summary": {"total": sum(by_category.values()), "by_category": by_category},
        "items": items,
    }
