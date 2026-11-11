"""Sequence operation tools: list_sequences, enroll_leads, update_step_brief,
unenroll_lead.

list_sequences and enroll_leads give Claude control over which leads enter
the outreach pipeline for a strategy. update_step_brief lets Claude edit
the messaging brief on a sequence step -- the template field that the AI
renderer reads to personalize each message.

unenroll_lead stops a lead's enrollment (all live enrollments for that
lead). This is a human-interpretable "stop contacting" action.

Security posture:
  - enroll_leads and unenroll_lead are destructive (they schedule or cancel
    messages) and require write scope.
  - update_step_brief is destructive: changing the brief changes what the
    AI will write for every future message on that step.
  - Tenant isolation: every sequence and lead is verified against call.user
    via crm_service.owned_* before any mutation.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select

from app.db.models import Sequence, SequenceStep
from app.mcp import scopes
from app.mcp.context import tool_call
from app.mcp.tools import MAX_LIMIT, parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import crm_service, sequence_engine
from mcp.server.mcpserver.exceptions import ToolError

WRITE_TOOLS = frozenset({"enroll_leads_in_sequence", "unenroll_lead",
                          "update_step_brief"})


def _owned_sequence(db, sequence_id, user) -> Sequence:
    seq = db.get(Sequence, sequence_id)
    if seq is None:
        raise HTTPException(status_code=404, detail="sequence not found")
    crm_service.owned_strategy(db, seq.strategy_id, user)
    return seq


def register(server) -> None:

    @server.tool(
        name="list_sequences",
        title="List sequences",
        description=(
            "Lists the sequences for a strategy (email/LinkedIn/WhatsApp channels, "
            "step count, enrolment count, status). Use strategy_id from list_strategies."),
        annotations=read_only("List sequences"),
    )
    def list_sequences(
        strategy_id: Annotated[str, Field(description="Strategy UUID from list_strategies")],
        limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call() as call:
            crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            rows = call.db.execute(
                select(Sequence).where(Sequence.strategy_id == strategy_uuid)
                .offset(offset).limit(limit)
            ).scalars().all()
            total = call.db.query(Sequence).filter(
                Sequence.strategy_id == strategy_uuid).count()
            items = [
                {"id": str(s.id), "channel": s.channel.value, "name": s.name,
                 "status": s.status.value,
                 "step_count": len(s.steps),
                 "steps": [{"step_no": st.step_no, "id": str(st.id)}
                            for st in s.steps]}
                for s in rows
            ]
        return {
            "summary": f"{total} sequence(s) for strategy {strategy_uuid}.",
            "total": total, "limit": limit, "offset": offset,
            "items": items,
        }

    @server.tool(
        name="update_step_brief",
        title="Update sequence step brief",
        description=(
            "Updates the messaging brief (template) on one sequence step. "
            "The brief is the AI's instruction for personalizing each message "
            "on this step -- it is NOT the message itself. "
            "Every future message on this step is generated from the new brief. "
            "Use list_sequences to get step_no and sequence_id."),
        annotations=destructive("Update sequence step brief", idempotent=True),
    )
    def update_step_brief(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
        step_no: Annotated[int, Field(ge=1, le=20, description="Step number (1-based)")],
        brief: Annotated[str, Field(min_length=10, max_length=4000,
                                    description="New messaging brief / template text")],
    ) -> dict[str, Any]:
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                seq = _owned_sequence(call.db, sequence_uuid, call.user)
                step = call.db.execute(
                    select(SequenceStep)
                    .where(SequenceStep.sequence_id == sequence_uuid,
                           SequenceStep.step_no == step_no)
                ).scalars().first()
                if step is None:
                    raise HTTPException(status_code=404, detail=f"step {step_no} not found")
                old_brief = step.template or ""
                step.template = brief
                call.db.flush()
            except HTTPException as exc:
                raise refused(call, "update_step_brief", exc, target_type="sequence_step",
                              target_id=sequence_uuid) from None
            audit(call, "update_step_brief", target_type="sequence_step",
                  target_id=step.id, outcome="updated",
                  detail=f"step_no={step_no} len={len(brief)}")
        return {
            "summary": f"Step {step_no} brief updated on sequence {sequence_uuid}.",
            "sequence_id": str(sequence_uuid),
            "step_no": step_no,
            "step_id": str(step.id),
            "brief_length": len(brief),
            "previous_length": len(old_brief),
        }

    @server.tool(
        name="enroll_leads_in_sequence",
        title="Enroll leads in sequence",
        description=(
            "Enrolls verified leads in a sequence, scheduling their first "
            "step message. Only 'verified' status leads can be enrolled. "
            "Idempotent: already-enrolled leads are skipped. "
            "Use list_sequences to get sequence_id."),
        annotations=destructive("Enroll leads in sequence", idempotent=True),
    )
    def enroll_leads_in_sequence(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
    ) -> dict[str, Any]:
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                seq = _owned_sequence(call.db, sequence_uuid, call.user)
                enrolled = sequence_engine.enroll_leads(call.db, seq)
            except (ValueError, HTTPException) as exc:
                if isinstance(exc, ValueError):
                    raise ToolError(str(exc)) from None
                raise refused(call, "enroll_leads_in_sequence", exc,
                              target_type="sequence", target_id=sequence_uuid) from None
            audit(call, "enroll_leads_in_sequence", target_type="sequence",
                  target_id=sequence_uuid, outcome="enrolled",
                  detail=f"count={enrolled}")
        return {
            "summary": f"Enrolled {enrolled} lead(s) in sequence {sequence_uuid}.",
            "sequence_id": str(sequence_uuid),
            "enrolled": enrolled,
        }

    @server.tool(
        name="unenroll_lead",
        title="Unenroll lead",
        description=(
            "Stops all active sequence enrollments for a lead ('stop contacting'). "
            "Cancels any pending messages; the lead is not deleted. "
            "Idempotent: if the lead has no active enrollments, returns {stopped: 0}."),
        annotations=destructive("Unenroll lead", idempotent=True),
    )
    def unenroll_lead(
        lead_id: Annotated[str, Field(description="Lead UUID from list_leads")],
        reason: Annotated[str, Field(max_length=500,
                                     description="Reason for stopping (e.g. 'not interested')")] = "mcp_unenroll",
    ) -> dict[str, Any]:
        lead_uuid = parse_id(lead_id, "lead_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                lead = crm_service.owned_lead(call.db, lead_uuid, call.user)
                stopped = sequence_engine.stop_live_enrollments(
                    call.db, lead.id, reason=reason[:200])
            except HTTPException as exc:
                raise refused(call, "unenroll_lead", exc, target_type="lead",
                              target_id=lead_uuid) from None
            audit(call, "unenroll_lead", target_type="lead",
                  target_id=lead_uuid, outcome="unenrolled",
                  detail=f"stopped={stopped} reason={reason[:100]}")
        return {
            "summary": f"Stopped {stopped} enrollment(s) for lead {lead_uuid}.",
            "lead_id": str(lead_uuid),
            "stopped": stopped,
        }
