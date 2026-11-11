"""Pending tab — every action that ONLY the account owner can take.

GET /pending      Returns items grouped by category, freshest first.
                  Updated once per month by design: the tab shows the
                  standing queue, not a real-time ticker.

Categories returned:
  send_approval   Today's (or this period's) send gate is not yet approved.
  inbox_replies   Prospects waiting for a human reply.
  linkedin_tasks  LinkedIn tasks that need a manual action from the user.
  review_items    Content rows awaiting human review (approval queue).

The response also returns a `summary` with total counts so a nav badge can
display a single number without parsing the full payload.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.base import get_db
from app.db.models import (
    DailySendApproval,
    InboundReply,
    Lead,
    Message,
    MessageStatus,
    Product,
    Strategy,
    User,
)
from app.services import daily_send_approval as dsa_svc
from app.services import inbox as inbox_svc

router = APIRouter(tags=["pending"])


def _owned_leads(user_id):
    return (
        select(Lead.id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == user_id)
    )


def _send_approval_items(db: Session, user_id) -> list[dict]:
    """Return one item if the current send approval is missing or expired."""
    now = datetime.now(timezone.utc)
    decision = dsa_svc.effective_decision(db, user_id, now)
    if decision is not None:
        return []
    # No valid decision in force → approval needed.
    pending_row = db.execute(
        select(DailySendApproval)
        .where(DailySendApproval.user_id == user_id,
               DailySendApproval.status == "pending")
        .order_by(DailySendApproval.created_at.desc())
        .limit(1)
    ).scalars().first()
    return [{
        "category": "send_approval",
        "action": "approve_send",
        "title": "Approve outbound sends",
        "description": (
            "Vectorae is holding all automatic outbound messages. "
            "Approve today's send to let the pipeline run."
        ),
        "approval_id": str(pending_row.id) if pending_row else None,
        "created_at": (
            pending_row.created_at.isoformat() if pending_row and pending_row.created_at
            else now.isoformat()
        ),
    }]


def _inbox_reply_items(db: Session, user_id) -> list[dict]:
    """Prospects waiting for a reply, capped at 20 for the pending tab."""
    rows = db.execute(
        select(InboundReply, Lead)
        .join(Lead, Lead.id == InboundReply.lead_id)
        .where(
            InboundReply.lead_id.in_(_owned_leads(user_id)),
            InboundReply.handled_at.is_(None),
        )
        .order_by(InboundReply.received_at.asc())
        .limit(20)
    ).all()

    seen_leads: set = set()
    items = []
    for reply, lead in rows:
        if not inbox_svc.is_from_a_person(reply):
            continue
        if lead.id in seen_leads:
            continue
        seen_leads.add(lead.id)
        items.append({
            "category": "inbox_reply",
            "action": "reply_to_lead",
            "title": f"Reply to {lead.full_name or 'prospect'}",
            "description": (
                f"{lead.company or ''} · "
                + (" ".join((reply.body or "").split())[:120])
            ).strip(" ·"),
            "lead_id": str(lead.id),
            "reply_id": str(reply.id),
            "channel": reply.channel,
            "created_at": (
                reply.received_at.isoformat() if reply.received_at else
                reply.created_at.isoformat() if reply.created_at else None
            ),
        })
    return items


def _linkedin_task_items(db: Session, user_id) -> list[dict]:
    """LinkedIn send tasks blocked because the user must action them manually."""
    try:
        from app.db.models import LinkedInTask  # noqa: PLC0415
    except ImportError:
        return []
    rows = db.execute(
        select(LinkedInTask)
        .join(Lead, Lead.id == LinkedInTask.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == user_id,
               LinkedInTask.status == "pending")
        .order_by(LinkedInTask.created_at.asc())
        .limit(20)
    ).scalars().all()
    items = []
    for task in rows:
        lead = db.get(Lead, task.lead_id)
        items.append({
            "category": "linkedin_task",
            "action": "complete_linkedin_task",
            "title": f"LinkedIn: {task.action_type or 'send message'}",
            "description": (
                f"{lead.full_name if lead else 'prospect'} · "
                + (" ".join((task.message_body or "").split())[:120])
            ).strip(" ·"),
            "task_id": str(task.id),
            "lead_id": str(task.lead_id),
            "created_at": task.created_at.isoformat() if task.created_at else None,
        })
    return items


def _review_items(db: Session, user_id) -> list[dict]:
    """Content awaiting human review/approval."""
    try:
        from app.db.models import ContentApprovalQueue  # noqa: PLC0415
    except ImportError:
        return []
    rows = db.execute(
        select(ContentApprovalQueue)
        .where(ContentApprovalQueue.user_id == user_id,
               ContentApprovalQueue.status == "pending")
        .order_by(ContentApprovalQueue.created_at.asc())
        .limit(20)
    ).scalars().all()
    return [{
        "category": "review_item",
        "action": "review_content",
        "title": "Review outreach content",
        "description": f"{row.content_type or 'content'} pending approval",
        "review_id": str(row.id),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    } for row in rows]


@router.get("/pending")
def get_pending(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """All pending user-only actions, grouped by category.

    This tab is meant to be checked once per approval cycle (monthly in
    monthly mode, daily otherwise). It surfaces items the pipeline CANNOT
    resolve without the owner: approval gates, human replies, LinkedIn
    tasks, and content review.
    """
    uid = current_user.id

    send_items = _send_approval_items(db, uid)
    inbox_items = _inbox_reply_items(db, uid)
    linkedin_items = _linkedin_task_items(db, uid)
    review_items = _review_items(db, uid)

    all_items = send_items + inbox_items + linkedin_items + review_items
    all_items.sort(key=lambda x: x.get("created_at") or "", reverse=False)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total": len(all_items),
            "send_approval": len(send_items),
            "inbox_replies": len(inbox_items),
            "linkedin_tasks": len(linkedin_items),
            "review_items": len(review_items),
        },
        "items": all_items,
    }
