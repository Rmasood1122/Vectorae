"""Message tools: list_messages, get_message, reschedule_messages.

Through message_read (tenant filter on the lead's Product.user_id). A list
carries structured fields only; get_message adds subject/body -- model
output written from prospect data -- under untrusted_content.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Annotated, Literal

from fastapi import HTTPException
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy import and_, select

from app.db.models import ChannelType, Message, MessageStatus, Product, Sequence, Strategy
from app.mcp import untrusted
from app.mcp.context import tool_call
from app.mcp.tools import MAX_LIMIT, optional_id, parse_id, read_only
from app.services import crm_service, message_read

MessageStatusArg = Literal[
    "scheduled", "sending", "sent", "failed", "cancelled", "bounced", "skipped",
    "needs_template", "awaiting_review", "rejected_downstream",
]
ChannelArg = Literal["email", "whatsapp", "linkedin", "phone"]

WRITE_TOOLS = frozenset({"reschedule_messages"})

_NOT_FOUND_HELP = (
    " in this workspace. If list_messages showed it with a workspace_id, pass the same "
    "workspace_id. An id from list_review_queue is a review id: use its message_id.")


def register(server) -> None:

    @server.tool(
        name="list_messages",
        title="List messages",
        description=(
            "Lists the signed-in user's outreach messages (scheduled, sent, failed, "
            "awaiting review, ...), most recent activity first, without their text. "
            "Optional filters: status, channel, strategy_id, lead_id. Use "
            "offset/limit (limit 1-50) to page."),
        annotations=read_only("List messages"),
    )
    def list_messages(
        status: MessageStatusArg | None = None,
        channel: ChannelArg | None = None,
        strategy_id: str | None = None,
        lead_id: str | None = None,
        limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
        workspace_id: Annotated[str | None, Field(
            description="Workspace id from list_workplaces; omit for your own workspace"
        )] = None,
    ) -> dict[str, Any]:
        strategy_uuid = optional_id(strategy_id, "strategy_id")
        lead_uuid = optional_id(lead_id, "lead_id")
        with tool_call(workspace_id=workspace_id) as call:
            if strategy_uuid is not None:
                crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            if lead_uuid is not None:
                crm_service.owned_lead(call.db, lead_uuid, call.user)
            page = message_read.list_owned(
                call.db, call.user,
                status=MessageStatus(status) if status else None,
                channel=ChannelType(channel) if channel else None,
                strategy_id=strategy_uuid, lead_id=lead_uuid,
                limit=limit, offset=offset)
            items = [message_read.message_out(m, include_body=False)
                     for m in page["items"]]
        return {
            "summary": (f"{len(items)} of {page['total']} messages "
                        f"(offset {offset}); has_more={page['has_more']}."),
            "total": page["total"], "limit": page["limit"], "offset": page["offset"],
            "has_more": page["has_more"], "items": items,
        }

    @server.tool(
        name="get_message",
        title="Get message",
        description=(
            "Returns one outreach message by id: channel, step, status, schedule "
            "and send times, opens, and its subject and body. For a message "
            "listed with a workspace_id, pass the same workspace_id here."),
        annotations=read_only("Get message"),
    )
    def get_message(
        message_id: str,
        workspace_id: Annotated[str | None, Field(
            description="Workspace id from list_workplaces; omit for your own workspace"
        )] = None,
    ) -> dict[str, Any]:
        message_uuid = parse_id(message_id, "message_id")
        with tool_call(workspace_id=workspace_id) as call:
            try:
                message = message_read.owned_message(call.db, message_uuid, call.user)
            except HTTPException as exc:
                # Same answer for "another account's" and "no such id". It says
                # what usually went wrong, because the id was often right.
                raise HTTPException(status_code=exc.status_code,
                                    detail=f"{exc.detail}{_NOT_FOUND_HELP}") from None
            out = message_read.message_out(message, include_body=True)
        text = {k: out.pop(k) for k in ("subject", "body", "error")}
        return {
            "summary": (f"Message {out['id']}: {out['channel']} step {out['step_no']}, "
                        f"status {out['status']}."),
            **out, **untrusted.envelope(text),
            "untrusted_content_notice": untrusted.NOTICE,
        }

    @server.tool(
        name="reschedule_messages",
        title="Reschedule messages",
        description=(
            "Reschedule pending (scheduled, unsent) messages in a strategy to send at a "
            "new time, optionally filtering by sequence. Applies a staggered offset to "
            "prevent thundering herd. Use scheduled_start/scheduled_end to distribute across a time window. "
            "COSTS MONEY if messages are queued in outreach. Requires leadpilot:write scope."),
        annotations=ToolAnnotations(title="Reschedule messages", read_only_hint=False, destructive_hint=True, idempotent_hint=False),
    )
    def reschedule_messages(
        strategy_id: str,
        new_scheduled_at: str | None = None,
        offset_seconds: Annotated[int, Field(ge=0)] = 300,
        sequence_id: str | None = None,
        scheduled_start: str | None = None,
        scheduled_end: str | None = None,
    ) -> dict[str, Any]:
        """Reschedule pending messages in a strategy."""
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        sequence_uuid = optional_id(sequence_id, "sequence_id") if sequence_id else None

        # Parse time window if provided, otherwise parse single new_scheduled_at
        window_start = None
        window_end = None
        new_time = None

        if scheduled_start and scheduled_end:
            try:
                window_start = datetime.fromisoformat(scheduled_start.replace('Z', '+00:00'))
                window_end = datetime.fromisoformat(scheduled_end.replace('Z', '+00:00'))
                new_time = window_start
            except (ValueError, AttributeError):
                return {"error": "Invalid datetime format for scheduled_start/scheduled_end. Use ISO 8601 (e.g., 2026-11-28T18:42:00Z)"}
        elif new_scheduled_at:
            try:
                new_time = datetime.fromisoformat(new_scheduled_at.replace('Z', '+00:00'))
            except (ValueError, AttributeError):
                return {"error": "Invalid datetime format. Use ISO 8601 (e.g., 2026-11-28T18:42:00Z)"}
        else:
            new_time = datetime.now(timezone.utc)

        with tool_call() as call:
            # Verify user owns this strategy
            strategy = call.db.scalar(
                select(Strategy)
                .join(Product, Product.id == Strategy.product_id)
                .where(and_(Strategy.id == strategy_uuid, Product.user_id == call.user.id))
            )
            if not strategy:
                return {"error": f"Strategy {strategy_id} not found or not owned by user"}

            # Messages carry sequence_id, not strategy_id: reach the strategy
            # through the sequence that owns the message.
            stmt = (
                select(Message)
                .join(Sequence, Sequence.id == Message.sequence_id)
                .where(
                    and_(
                        Sequence.strategy_id == strategy_uuid,
                        Message.status == MessageStatus.SCHEDULED,
                        Message.sent_at.is_(None),
                    )
                )
                .order_by(Message.scheduled_at, Message.id)
            )

            if sequence_uuid:
                stmt = stmt.where(Message.sequence_id == sequence_uuid)

            messages = call.db.scalars(stmt).all()

            if not messages:
                return {
                    "summary": "No pending messages found to reschedule",
                    "updated_count": 0,
                    "strategy_id": strategy_id,
                    "sequence_id": sequence_id,
                }

            # Calculate step size for distributing messages across window
            if window_start and window_end:
                window_duration = (window_end - window_start).total_seconds()
                if len(messages) > 1:
                    step_size = max(int(window_duration / len(messages)), 1) if offset_seconds == 0 else offset_seconds
                else:
                    step_size = offset_seconds
            else:
                step_size = offset_seconds

            # Update each message with staggered time
            for idx, msg in enumerate(messages):
                scheduled_time = new_time + timedelta(seconds=idx * step_size)
                # Ensure message doesn't go past the end window if one was specified
                if window_end and scheduled_time > window_end:
                    scheduled_time = window_end
                msg.scheduled_at = scheduled_time

            call.db.commit()

            first_time = new_time
            last_time = new_time + timedelta(seconds=(len(messages) - 1) * offset_seconds)

            return {
                "summary": f"Rescheduled {len(messages)} messages",
                "updated_count": len(messages),
                "strategy_id": strategy_id,
                "sequence_id": sequence_id,
                "first_scheduled_at": first_time.isoformat(),
                "last_scheduled_at": last_time.isoformat(),
            }
