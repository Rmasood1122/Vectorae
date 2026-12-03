"""The "Needs approval" tab: everything on ONE account that waits for a person.

Spec: docs/features/needs-approval-tab.md. Read-only -- this module decides
nothing and changes nothing. Each item says where it is handled
(`action_url`) and, only where an EXISTING approve route can take it as it
stands, how to call that route (`approve`: method, path, body). Approving
always goes through that route, with every check it already makes.

    category            built from                      approve inline?
    send_approval       daily_send_approval.state()     yes, per channel
                                                        (LinkedIn: link only --
                                                        it needs the risk
                                                        acknowledgement)
    send_review         send_reviews (pending)          yes
    copy_guard_hold     messages (SCHEDULED + a copy    never: the fix is an
                        guard's error prefix)           edit to the step brief
    reply_draft         reply_drafts (pending)          no: read it first
    sequence_approval   sequences (pending_approval)    no: may need a lawful-
                                                        basis confirmation
    inbox_reply         inbound_replies (unhandled)     no: needs an answer
    linkedin_task       linkedin_tasks (pending)        no: reviewed per task

TENANCY (R-C4). `user_id` is the account owner. Every query below filters on
it: directly where the table carries the owner (send_reviews, reply_drafts,
linkedin_tasks, daily_send_approvals), otherwise through
lead -> strategy -> product.user_id. There is no lookup by a bare id.

COUNTS ARE TOTALS. `summary.by_category` is counted in SQL, not `len()` of a
capped list, so the page can say "showing 50 of 73" instead of presenting a
page as the whole queue (MEMORY.md M-97).

SEND REVIEWS ARRIVE ONE AT A TIME. A send review is created when a message is
RENDERED, which happens at send time (send_review.gate). They appear as each
message comes due -- not all at once after a pipeline run.

Nothing here is logged: titles and details carry lead names.
"""

from __future__ import annotations

import uuid as uuid_module
from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    InboundReply,
    Lead,
    LinkedInTask,
    Message,
    MessageStatus,
    Product,
    ReplyDraft,
    SendReview,
    Sequence,
    SequenceStatus,
    Strategy,
)
from app.services import daily_send_approval as dsa
from app.services import generated_copy_guard, reply_copilot, send_review
from app.services import inbox as inbox_svc

SEND_APPROVAL = "send_approval"
SEND_REVIEW = "send_review"
COPY_GUARD_HOLD = "copy_guard_hold"
REPLY_DRAFT = "reply_draft"
SEQUENCE_APPROVAL = "sequence_approval"
INBOX_REPLY = "inbox_reply"
LINKEDIN_TASK = "linkedin_task"

#: The ONE fixed set, in display order. frontend/src/lib/api/pending.ts
#: PENDING_CATEGORIES mirrors it key for key (frontend/src/tests/pendingApi.test.ts).
CATEGORIES: tuple[str, ...] = (SEND_APPROVAL, SEND_REVIEW, COPY_GUARD_HOLD, REPLY_DRAFT,
                               SEQUENCE_APPROVAL, INBOX_REPLY, LINKEDIN_TASK)

#: Rows returned per category. The count beside it is always the total.
MAX_ITEMS_PER_CATEGORY = 50

#: Unhandled replies read to find distinct people waiting (machine replies and
#: a second reply from the same lead are dropped in Python, so this category's
#: count is exact only up to this many rows -- see the spec, "Limits").
INBOX_SCAN_LIMIT = 500

#: error prefix -> the reason shown for a message a copy guard is holding.
COPY_GUARD_REASONS: dict[str, str] = {
    generated_copy_guard.ATTACHMENT_ERROR_PREFIX:
        "The copy says a file is attached, and an email from here cannot carry one",
    generated_copy_guard.RESEARCH_ERROR_PREFIX:
        "The copy claims research on this prospect that was not done",
}

SEND_APPROVAL_URL = dsa.APPROVAL_PATH
SEND_REVIEW_URL = "/campaigns?tab=review"
SEQUENCE_APPROVAL_URL = "/team"
LINKEDIN_TASK_URL = "/network"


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


def _count(db: Session, query) -> int:
    return int(db.execute(select(func.count()).select_from(query.subquery())).scalar_one())


# --------------------------------------------------------------------------
# Daily send approval -- one item per channel that still needs a decision
# --------------------------------------------------------------------------


def send_approval_items(db: Session, user_id: uuid_module.UUID,
                        now: datetime | None = None) -> tuple[list[dict], int]:
    """A gated channel is listed when automatic messages are due on it today
    and today's approval does not cover it. A DECLINED day is a decision, not
    a pending one. A channel with nothing due is not listed: approving it
    would release nothing."""
    state = dsa.state(db, user_id, now)
    if not state["enabled"] or state["status"] == dsa.DECLINED:
        return [], 0
    row = dsa.approval_for(db, user_id, datetime.fromisoformat(state["date"]).date())
    created_at = row.created_at if row is not None and row.created_at else (
        now or datetime.now(timezone.utc))
    approved = set(state["approved_channels"])
    items = []
    for channel in state["gated_channels"]:
        queued = int(state["queued"].get(channel, 0))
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
            approve=None if linkedin else _approve("/send-approval/approve",
                                                   {"channels": [channel]}),
            channel=channel, queued=queued,
        ))
    return items, len(items)


# --------------------------------------------------------------------------
# Send reviews -- one rendered message held for a person
# --------------------------------------------------------------------------


def send_review_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """The same rows GET /send-reviews lists: owned by the row's own user_id,
    which is what POST /send-reviews/{id}/approve checks too."""
    base = select(SendReview).where(SendReview.user_id == user_id,
                                    SendReview.status == send_review.PENDING)
    rows = db.execute(
        select(SendReview, Lead, Message)
        .outerjoin(Lead, Lead.id == SendReview.lead_id)
        .outerjoin(Message, Message.id == SendReview.message_id)
        .where(SendReview.user_id == user_id, SendReview.status == send_review.PENDING)
        .order_by(SendReview.created_at.asc(), SendReview.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = []
    for review, lead, message in rows:
        why = ", ".join(str(t.get("label") or t.get("code") or "")
                        for t in (review.triggers_json or []) if isinstance(t, dict))
        where = (f"{message.channel.value} step {message.step_no}"
                 if message is not None else "message")
        company = f" at {lead.company}" if lead is not None and lead.company else ""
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
        ))
    return items, _count(db, base)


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


def copy_guard_hold_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """Messages a copy guard parked: still SCHEDULED, a day out, with the
    guard's prefix on `error` (app/workers/outreach_tasks.py). The next render
    repeats the claim until the step brief changes, so there is nothing to
    approve -- the item links to the sequence whose brief needs the edit.
    The message body is never read here."""
    held = or_(*[Message.error.like(f"{prefix}%") for prefix in COPY_GUARD_REASONS])
    where = (Message.lead_id.in_(_owned_leads(user_id)),
             Message.status == MessageStatus.SCHEDULED, held)
    rows = db.execute(
        select(Message.id, Message.error, Message.step_no, Message.created_at,
               Message.scheduled_at, Lead, Sequence)
        .join(Lead, Lead.id == Message.lead_id)
        .join(Sequence, Sequence.id == Message.sequence_id)
        .where(*where)
        .order_by(Message.created_at.asc(), Message.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = []
    for message_id, error, step_no, created_at, scheduled_at, lead, sequence in rows:
        label, reason = copy_guard_reason(error) or ("Held by a copy check", "")
        items.append(_item(
            COPY_GUARD_HOLD, message_id,
            title=f"Step {step_no} of “{sequence.name}” is held for {_who(lead)}",
            detail=f"{label}. Edit the step {step_no} brief; the message is "
                   "written again from the new brief and sends if it is clean."
                   + (f" Detail: {_squash(reason, 300)}" if reason else ""),
            created_at=created_at,
            action_url=f"/campaigns?strategy={sequence.strategy_id}&tab=sequences",
            approve=None,
            reason_label=label,
            sequence_id=str(sequence.id), step_no=step_no,
            lead_id=str(lead.id), retry_at=_iso(scheduled_at),
        ))
    return items, _count(db, select(Message.id).where(*where))


# --------------------------------------------------------------------------
# Reply Copilot drafts
# --------------------------------------------------------------------------


def reply_draft_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """Pending drafts, oldest first. Hidden while the feature flag is off:
    every /reply-copilot route answers 404 then, so the link would too."""
    if not reply_copilot.enabled(db):
        return [], 0
    base = select(ReplyDraft).where(ReplyDraft.user_id == user_id,
                                    ReplyDraft.status == reply_copilot.PENDING)
    rows = db.execute(
        select(ReplyDraft, Lead)
        .outerjoin(Lead, Lead.id == ReplyDraft.lead_id)
        .where(ReplyDraft.user_id == user_id, ReplyDraft.status == reply_copilot.PENDING)
        .order_by(ReplyDraft.created_at.asc(), ReplyDraft.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).all()
    items = []
    for draft, lead in rows:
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
    return items, _count(db, base)


# --------------------------------------------------------------------------
# Sequences awaiting a manager
# --------------------------------------------------------------------------


def sequence_approval_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    where = (Product.user_id == user_id,
             Sequence.status == SequenceStatus.PENDING_APPROVAL)
    base = (select(Sequence.id)
            .join(Strategy, Strategy.id == Sequence.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(*where))
    rows = db.execute(
        select(Sequence)
        .join(Strategy, Strategy.id == Sequence.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(*where)
        .order_by(Sequence.approval_requested_at.asc(), Sequence.created_at.asc(), Sequence.id)
        .limit(MAX_ITEMS_PER_CATEGORY)
    ).scalars().all()
    items = [_item(
        SEQUENCE_APPROVAL, sequence.id,
        title=f"Approve the launch of “{sequence.name}”",
        detail=f"A {sequence.channel.value} sequence is waiting for an owner or manager "
               "to approve its launch. Nothing in it sends until then.",
        created_at=sequence.approval_requested_at or sequence.created_at,
        action_url=SEQUENCE_APPROVAL_URL,
        approve=None,
        sequence_id=str(sequence.id), strategy_id=str(sequence.strategy_id),
    ) for sequence in rows]
    return items, _count(db, base)


# --------------------------------------------------------------------------
# The two categories the tab already had
# --------------------------------------------------------------------------


def inbox_reply_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """People waiting for an answer: one item per lead, their oldest unhandled
    reply from a person."""
    rows = db.execute(
        select(InboundReply, Lead)
        .join(Lead, Lead.id == InboundReply.lead_id)
        .where(InboundReply.lead_id.in_(_owned_leads(user_id)),
               InboundReply.handled_at.is_(None))
        .order_by(InboundReply.received_at.asc(), InboundReply.id)
        .limit(INBOX_SCAN_LIMIT)
    ).all()
    seen: set = set()
    items = []
    for reply, lead in rows:
        if lead.id in seen or not inbox_svc.is_from_a_person(reply):
            continue
        seen.add(lead.id)
        items.append(_item(
            INBOX_REPLY, reply.id,
            title=f"Reply to {_who(lead)}",
            detail=f"{lead.company or ''} · {_squash(reply.body, 120)}".strip(" ·"),
            created_at=reply.received_at or reply.created_at,
            action_url=f"/inbox?lead={lead.id}",
            approve=None,
            lead_id=str(lead.id), reply_id=str(reply.id), channel=reply.channel,
        ))
    return items[:MAX_ITEMS_PER_CATEGORY], len(items)


def linkedin_task_items(db: Session, user_id: uuid_module.UUID) -> tuple[list[dict], int]:
    """LinkedIn tasks the user has not approved yet. Vectorae sends nothing on
    LinkedIn (R-L3): each task is approved, opened and sent by the user, on
    the page that shows its text and profile."""
    base = select(LinkedInTask).where(LinkedInTask.user_id == user_id,
                                      LinkedInTask.status == "pending")
    rows = db.execute(base.order_by(LinkedInTask.created_at.asc(), LinkedInTask.id)
                      .limit(MAX_ITEMS_PER_CATEGORY)).scalars().all()
    items = [_item(
        LINKEDIN_TASK, task.id,
        title=f"LinkedIn {task.kind.replace('_', ' ')} to send yourself",
        detail=_squash(task.text, 120),
        created_at=task.created_at,
        action_url=LINKEDIN_TASK_URL,
        approve=None,
        task_id=str(task.id), lead_id=str(task.lead_id) if task.lead_id else None,
    ) for task in rows]
    return items, _count(db, base)


# --------------------------------------------------------------------------
# The tab
# --------------------------------------------------------------------------


def collect(db: Session, user_id, now: datetime | None = None) -> dict:
    """Every item waiting for `user_id`, as a flat list in category order
    (oldest first inside a category), with total counts per category."""
    uid = _uuid(user_id)
    built = {
        SEND_APPROVAL: send_approval_items(db, uid, now),
        SEND_REVIEW: send_review_items(db, uid),
        COPY_GUARD_HOLD: copy_guard_hold_items(db, uid),
        REPLY_DRAFT: reply_draft_items(db, uid),
        SEQUENCE_APPROVAL: sequence_approval_items(db, uid),
        INBOX_REPLY: inbox_reply_items(db, uid),
        LINKEDIN_TASK: linkedin_task_items(db, uid),
    }
    by_category = {category: built[category][1] for category in CATEGORIES}
    return {
        "categories": list(CATEGORIES),
        "summary": {"total": sum(by_category.values()), "by_category": by_category},
        "items": [item for category in CATEGORIES for item in built[category][0]],
    }
