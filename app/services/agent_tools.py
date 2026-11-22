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
    {
        "name": "get_send_approval_state",
        "description": (
            "Return whether outreach sending is approved right now, which channels "
            "are approved, and how many messages are waiting. Read-only. Use it "
            "before approve_send or decline_send so the answer says what changed."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "decline_send",
        "description": (
            "Stop today's automatic outreach sends on every channel. The opposite "
            "of approve_send. Use it when the user asks to stop, hold or cancel "
            "today's sending. Covers TODAY only -- for a lasting stop use "
            "pause_all_campaigns. Nothing already delivered can be recalled."
        ),
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "pause_all_campaigns",
        "description": (
            "Pause outreach on EVERY active campaign this account has. Use it when "
            "the user wants sending stopped for good, not just today. Reversible: "
            "scheduled messages are held, not cancelled. Only use when the user "
            "clearly asks to stop sending."
        ),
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
    """Approve today's EMAIL sending.

    Two faults fixed here, both of which made this tool answer "Could not
    approve sends" every single time it was called:

      * it passed `actor_role="owner"`, which `daily_send_approval.approve`
        does not accept -- a TypeError, swallowed by the except below, so the
        tool had never once succeeded;
      * it asked for `linkedin`, which raises ApprovalError unless the LinkedIn
        risk warning has been acknowledged. That acknowledgement is a risk
        disclosure a PERSON must make (their account can be restricted), so a
        support agent must not make it on their behalf. Email only, and the
        reply says what was left out.
    """
    from app.services import daily_send_approval  # noqa: PLC0415

    try:
        daily_send_approval.approve(db, user_id, actor_id=user_id, channels=["email"])
    except Exception:  # noqa: BLE001
        logger.exception("agent_tools: approve_send failed")
        return "Could not approve sends. Please approve from the Pending page."
    return ("Today's email sending is approved. LinkedIn is not — that one "
            "needs you to accept its risk warning yourself.")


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

def _get_send_approval_state(db: Session, user_id) -> str:
    from app.services import daily_send_approval  # noqa: PLC0415

    try:
        state = daily_send_approval.state(db, user_id)
    except Exception:  # noqa: BLE001
        logger.exception("agent_tools: send approval state failed")
        return "I could not read the sending state just now."
    queued = state.get("queued") or {}
    waiting = ", ".join(f"{k}={v}" for k, v in queued.items() if v) or "nothing waiting"
    return (
        f"Sending is {state.get('status')}. "
        f"Approved channels: {', '.join(state.get('approved_channels') or []) or 'none'}. "
        f"Waiting to go out: {waiting}."
    )


def _decline_send(db: Session, user_id) -> str:
    """Today's stop -- the counterpart approve_send never had. The assistant
    could start sending and had no way to stop it."""
    from app.services import daily_send_approval  # noqa: PLC0415

    try:
        daily_send_approval.decline(db, user_id, actor_id=user_id,
                                    note="declined from support chat")
    except Exception:  # noqa: BLE001
        logger.exception("agent_tools: decline_send failed")
        return ("I could not stop today's sends. Please use Decline on the "
                "Pending page.")
    return ("Today's sends are stopped on every channel. This covers today only -- "
            "say so if you want sending paused until further notice.")


def _pause_all_campaigns(db: Session, user_id) -> str:
    """The lasting stop. decline_send covers today; this holds every campaign
    until it is resumed."""
    from app.db.models import Product, Strategy  # noqa: PLC0415
    from app.db.models import User as UserModel  # noqa: PLC0415
    from app.services import campaign_control  # noqa: PLC0415
    from app.services import sequence_engine  # noqa: PLC0415

    user = db.get(UserModel, user_id)
    if user is None:
        return "Could not pause: account not found."
    strategies = db.execute(
        select(Strategy)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == user_id)          # R-C4: this account only
    ).scalars().all()
    paused, failed = [], []
    for strategy in strategies:
        # ONLY a campaign that is actually running. The first version skipped
        # anything whose state contained "paused", which let two bad things
        # through:
        #   * a STOPPED campaign does not contain "paused", so it was rewritten
        #     to paused_manual -- and campaign_control.resume() refuses only
        #     "stopped", so a PERMANENTLY stopped campaign became resumable
        #     again. stop()'s own docstring calls that state irreversible.
        #   * a strategy that never launched defaults to "active", so it was
        #     "paused" and fired a campaign_paused webhook for nothing.
        if strategy.campaign_state != sequence_engine.CAMPAIGN_ACTIVE:
            continue
        try:
            campaign_control.pause(db, strategy, user)
            paused.append(str(strategy.id))
        except Exception:  # noqa: BLE001
            # The id is the customer's own and is safe to name; the exception
            # text is not (ERRORS.md section 5).
            logger.exception("agent_tools: pause failed for strategy %s", strategy.id)
            failed.append(str(strategy.id))
    if not paused and not failed:
        return "Nothing to pause -- no campaign is currently running."
    out = f"Paused {len(paused)} campaign(s). Scheduled messages are held, not cancelled."
    if failed:
        out += f" Could not pause {len(failed)}: {', '.join(failed)}."
    return out


_HANDLERS: dict[str, Callable[[Session, object], str]] = {
    "get_lead_stats": _get_lead_stats,
    "get_pipeline_status": _get_pipeline_status,
    "get_inbox_summary": _get_inbox_summary,
    "get_billing_info": _get_billing_info,
    "approve_send": _approve_send,
    "get_recent_activity": _get_recent_activity,
    "get_send_approval_state": _get_send_approval_state,
    "decline_send": _decline_send,
    "pause_all_campaigns": _pause_all_campaigns,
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
