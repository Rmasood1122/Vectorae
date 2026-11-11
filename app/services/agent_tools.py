"""Vectorae agent tools — definitions and handlers for the AI assistant tool-use loop.

Each tool handler gets a db session and user_id through a closure created by
`make_handler(db, user_id)`. All queries carry user_id ownership filters (never
cross-tenant).
"""

from __future__ import annotations

import json
import logging
from typing import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tool definitions (Anthropic tool_use format)
# ---------------------------------------------------------------------------

TOOLS: list[dict] = [
    {
        "name": "get_lead_stats",
        "description": (
            "Return counts of leads in each status (sourced, contacted, replied, "
            "interested, unsubscribed, etc.) for this account."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_pipeline_status",
        "description": (
            "List active strategies/campaigns with their current status, "
            "campaign_state, flow_type, and lead counts."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_inbox_summary",
        "description": "Return count of inbox threads that need a reply.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_billing_info",
        "description": "Return the current plan tier, subscription status, and days left.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "approve_send",
        "description": (
            "Approve today's (or monthly) automatic outreach sends for all channels. "
            "Only use when the user explicitly asks you to approve sends."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "get_recent_activity",
        "description": "Return the last 10 sent outreach messages (email/LinkedIn/phone).",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
]


# ---------------------------------------------------------------------------
# Individual tool handlers — all take (db, user_id), return str
# ---------------------------------------------------------------------------

def _get_lead_stats(db: Session, user_id) -> str:
    from app.db.models import Lead, Strategy, Product  # noqa: PLC0415

    rows = (
        db.execute(
            select(Lead.status, func.count(Lead.id).label("n"))
            .join(Strategy, Strategy.id == Lead.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id)
            .group_by(Lead.status)
        )
        .all()
    )
    if not rows:
        return "No leads found."
    stats = {str(r.status): r.n for r in rows}
    total = sum(stats.values())
    lines = [f"Total leads: {total}"]
    for status, count in sorted(stats.items()):
        lines.append(f"  {status}: {count}")
    return "\n".join(lines)


def _get_pipeline_status(db: Session, user_id) -> str:
    from app.db.models import Lead, Strategy, Product, StrategyStatus  # noqa: PLC0415

    strategies = (
        db.execute(
            select(Strategy)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user_id)
            .order_by(Strategy.created_at.desc())
            .limit(20)
        )
        .scalars()
        .all()
    )
    if not strategies:
        return "No strategies found."
    lines = []
    for s in strategies:
        lead_count = db.execute(
            select(func.count(Lead.id)).where(Lead.strategy_id == s.id)
        ).scalar() or 0
        lines.append(
            f"- {s.flow_type} | status={s.status} | campaign={s.campaign_state} | "
            f"leads={lead_count} | id={s.id}"
        )
    return "\n".join(lines)


def _get_inbox_summary(db: Session, user_id) -> str:
    from app.db.models import InboxThread  # noqa: PLC0415

    try:
        needs_reply = (
            db.execute(
                select(func.count(InboxThread.id))
                .where(InboxThread.user_id == user_id, ~InboxThread.handled)
            )
            .scalar() or 0
        )
        return f"Inbox threads needing reply: {needs_reply}"
    except Exception:  # noqa: BLE001
        return "Inbox summary unavailable."


def _get_billing_info(db: Session, user_id) -> str:
    from app.db.models import User  # noqa: PLC0415
    from app.services import billing  # noqa: PLC0415

    user = db.get(User, user_id)
    if user is None:
        return "User not found."
    try:
        info = billing.overview(db, user)
        plan = info.get("plan", "unknown")
        days = info.get("days_left")
        sub = info.get("subscription") or {}
        status = sub.get("status", "none") if isinstance(sub, dict) else "none"
        parts = [f"Plan: {plan}", f"Subscription status: {status}"]
        if days is not None:
            parts.append(f"Days remaining: {days}")
        return "\n".join(parts)
    except Exception as exc:  # noqa: BLE001
        return f"Billing info unavailable: {exc}"


def _approve_send(db: Session, user_id) -> str:
    from app.services import daily_send_approval  # noqa: PLC0415

    try:
        channels = ["email", "linkedin", "phone"]
        daily_send_approval.approve(db, user_id, actor_id=user_id, channels=channels,
                                    actor_role="owner")
        return "Sends approved for all channels."
    except Exception as exc:  # noqa: BLE001
        return f"Could not approve sends: {exc}"


def _get_recent_activity(db: Session, user_id) -> str:
    from app.db.models import Message, Strategy, Lead, Product  # noqa: PLC0415
    from app.db.models import MessageStatus  # noqa: PLC0415

    rows = (
        db.execute(
            select(Message.channel, Message.sent_at, Lead.full_name)
            .join(Strategy, Strategy.id == Message.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .join(Lead, Lead.id == Message.lead_id)
            .where(
                Product.user_id == user_id,
                Message.status == MessageStatus.SENT,
            )
            .order_by(Message.sent_at.desc())
            .limit(10)
        )
        .all()
    )
    if not rows:
        return "No sent messages found."
    lines = []
    for r in rows:
        sent = r.sent_at.strftime("%Y-%m-%d %H:%M") if r.sent_at else "unknown"
        lines.append(f"- {r.channel} to {r.full_name} at {sent}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Dispatch table and factory
# ---------------------------------------------------------------------------

_HANDLERS: dict[str, Callable[[Session, object], str]] = {
    "get_lead_stats": _get_lead_stats,
    "get_pipeline_status": _get_pipeline_status,
    "get_inbox_summary": _get_inbox_summary,
    "get_billing_info": _get_billing_info,
    "approve_send": _approve_send,
    "get_recent_activity": _get_recent_activity,
}


def make_handler(db: Session, user_id) -> Callable[[str, dict], str]:
    """Return a tool_handler closure bound to db + user_id.

    Passed to `complete_with_tools(tool_handler=...)`.
    """
    def handler(name: str, _input: dict) -> str:
        fn = _HANDLERS.get(name)
        if fn is None:
            logger.warning("agent_tools: unknown tool %r", name)
            return f"Unknown tool: {name}"
        try:
            return fn(db, user_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("agent_tools: tool %r failed", name)
            return f"Tool error: {exc}"

    return handler
