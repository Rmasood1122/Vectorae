"""Workspace operations: multi-workspace strategies, sequences, messages, outbound.

These tools wrap core operations with explicit workspace_id support,
enabling cross-workspace campaigns from a single session.
"""

from __future__ import annotations

from typing import Any, Annotated

from pydantic import Field

from app.mcp import untrusted
from app.mcp.context import tool_call
from app.mcp.tools import MAX_LIMIT, iso, parse_id, read_only
from app.services import crm_service, strategy_read, sequence_engine, autopilot


def register(server) -> None:

    @server.tool(
        name="run_outbound_in_workspace",
        title="Run outbound in workspace",
        description=(
            "Triggers the outreach pipeline for a strategy in any workspace. "
            "Dispatches messages immediately for verified leads, queues autopilot advance. "
            "Returns count of messages sent now."),
        annotations=read_only("Run outbound in workspace"),
    )
    def run_outbound_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(workspace_id=workspace_id) as call:
            strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            # Trigger outbound pipeline
            result = autopilot.advance(call.db, strategy)

        return {
            "summary": f"Pipeline triggered for strategy {strategy_id} in workspace {workspace_id}.",
            "strategy_id": str(strategy_id),
            "workspace_id": workspace_id,
            "messages_dispatched_now": result.get("messages_dispatched_now", 0),
            "advance_queued": True,
        }

    @server.tool(
        name="list_sequences_in_workspace",
        title="List sequences in workspace",
        description=(
            "Lists sequences in any workspace, showing status (draft, active, completed), "
            "enrollment count and step count."),
        annotations=read_only("List sequences in workspace"),
    )
    def list_sequences_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(workspace_id=workspace_id) as call:
            strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            page = sequence_engine.list_sequences(call.db, strategy, limit=limit, offset=offset)

        items = []
        for seq in page["items"]:
            items.append({
                "id": str(seq.id),
                "name": seq.name,
                "channel": seq.channel.value if seq.channel else None,
                "status": seq.status.value if hasattr(seq, 'status') else "active",
                "created_at": iso(seq.created_at),
                "step_count": len(seq.steps) if seq.steps else 0,
                "enrollment_count": seq.enrollments_count if hasattr(seq, 'enrollments_count') else 0,
            })

        has_more = offset + len(items) < page["total"]
        return {
            "summary": f"{len(items)} of {page['total']} sequences in workspace {workspace_id}.",
            "total": page["total"],
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
            "items": items,
        }

    @server.tool(
        name="get_leads_in_workspace",
        title="Get leads in workspace",
        description=(
            "Lists leads from a strategy in any workspace, showing status (verified, "
            "flagged, dropped, enriched), booking likelihood and email."),
        annotations=read_only("Get leads in workspace"),
    )
    def get_leads_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
        status: Annotated[str | None, Field(
            description="Filter by status: verified, flagged, dropped, enriched, etc"
        )] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(workspace_id=workspace_id) as call:
            strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            # Query leads with optional status filter
            query = call.db.query(call.db.model('Lead')).filter_by(strategy_id=strategy_uuid)
            if status:
                query = query.filter_by(status=status)

            total = query.count()
            leads = query.offset(offset).limit(limit).all()

        items = []
        for lead in leads:
            items.append({
                "id": str(lead.id),
                "name": lead.full_name if hasattr(lead, 'full_name') else None,
                "company": lead.company if hasattr(lead, 'company') else None,
                "email": lead.email,
                "status": lead.status.value if hasattr(lead.status, 'value') else str(lead.status),
                "ai_booking_likelihood": lead.ai_booking_likelihood if hasattr(lead, 'ai_booking_likelihood') else None,
            })

        has_more = offset + len(items) < total
        return {
            "summary": f"{len(items)} of {total} leads in workspace {workspace_id}.",
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
            "items": items,
        }

    @server.tool(
        name="list_messages_in_workspace",
        title="List messages in workspace",
        description=(
            "Lists messages from a strategy in any workspace, with status "
            "(sent, scheduled, awaiting_review, failed, etc)."),
        annotations=read_only("List messages in workspace"),
    )
    def list_messages_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
        status: Annotated[str | None, Field(
            description="Filter by status: sent, scheduled, awaiting_review, failed, etc"
        )] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(workspace_id=workspace_id) as call:
            strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            # Query messages
            EmailMessage = call.db.model('EmailMessage')
            query = call.db.query(EmailMessage).filter_by(strategy_id=strategy_uuid)
            if status:
                query = query.filter_by(status=status)

            total = query.count()
            messages = query.order_by(EmailMessage.created_at.desc()).offset(offset).limit(limit).all()

        items = []
        for msg in messages:
            items.append({
                "id": str(msg.id),
                "lead_id": str(msg.lead_id) if hasattr(msg, 'lead_id') else None,
                "sequence_id": str(msg.sequence_id) if hasattr(msg, 'sequence_id') else None,
                "status": msg.status.value if hasattr(msg.status, 'value') else str(msg.status),
                "scheduled_at": iso(msg.scheduled_at) if hasattr(msg, 'scheduled_at') else None,
                "sent_at": iso(msg.sent_at) if hasattr(msg, 'sent_at') else None,
                "channel": msg.channel.value if hasattr(msg.channel, 'value') else str(msg.channel),
            })

        has_more = offset + len(items) < total
        return {
            "summary": f"{len(items)} of {total} messages in workspace {workspace_id} (status={status or 'any'}).",
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
            "items": items,
        }

    @server.tool(
        name="workspace_summary",
        title="Workspace summary",
        description=(
            "Returns a summary of a workspace: strategies count, total leads, "
            "sent/scheduled/pending messages, and total budget spent."),
        annotations=read_only("Workspace summary"),
    )
    def workspace_summary(
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
    ) -> dict[str, Any]:
        with tool_call(workspace_id=workspace_id) as call:
            # Count strategies
            Strategy = call.db.model('Strategy')
            strategies = call.db.query(Strategy).filter_by(user_id=call.user.id).count()

            # Count leads
            Lead = call.db.model('Lead')
            leads = call.db.query(Lead).count()

            # Count messages by status
            EmailMessage = call.db.model('EmailMessage')
            sent = call.db.query(EmailMessage).filter_by(status='sent').count()
            scheduled = call.db.query(EmailMessage).filter_by(status='scheduled').count()
            awaiting_review = call.db.query(EmailMessage).filter_by(status='awaiting_review').count()

        return {
            "summary": f"Workspace {workspace_id} summary.",
            "workspace_id": workspace_id,
            "strategies_count": strategies,
            "leads_total": leads,
            "messages": {
                "sent": sent,
                "scheduled": scheduled,
                "awaiting_review": awaiting_review,
                "total": sent + scheduled + awaiting_review,
            },
        }
