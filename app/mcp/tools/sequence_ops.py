"""Sequence operation tools: list_sequences, create_sequence, enroll_leads,
update_step_brief, unenroll_lead, set_lead_status.

list_sequences and enroll_leads give Claude control over which leads enter
the outreach pipeline for a strategy. create_sequence lets Claude build a
new multi-step email/LinkedIn/WhatsApp cadence. update_step_brief lets Claude
edit the messaging brief on a sequence step -- the template field that the AI
renderer reads to personalize each message.

unenroll_lead stops a lead's enrollment (all live enrollments for that
lead). This is a human-interpretable "stop contacting" action.

set_lead_status moves a lead between pipeline statuses under the same
transition table the web app uses (app/services/lead_status.py). It is the
stronger form of unenroll_lead: unenrolling a lead that was never enrolled
returns {stopped: 0} and leaves it enrollable, whereas moving it to `dropped`
also makes the send path refuse it. Reaching for unenroll_lead when the lead
must never be contacted again is the mistake this tool exists to prevent.

Security posture:
  - create_sequence, enroll_leads and unenroll_lead are destructive and
    require write scope.
  - update_step_brief is destructive: changing the brief changes what the
    AI will write for every future message on that step.
  - set_lead_status is destructive: `dropped` stops live enrollments and
    cancels their pending messages. The caller's `reason` is recorded in the
    audit row only; the reason stored on the enrollment is derived from the
    target status (sequence_engine.status_stop_reason) so the completion
    report categorises a connector drop exactly as it categorises the web
    app's, and so model free text cannot put lead PII there.
  - Tenant isolation: every sequence and lead is verified against call.user
    via crm_service.owned_* before any mutation.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core.plans import SEQUENCE_STEP_CAP, PlanLimitExceeded
from app.core.rate_limiting import enforce_rate_limit
from app.db.models import ChannelType, LeadStatus, Sequence, SequenceEnrollment, SequenceStep, SequenceStatus
from app.mcp import scopes, untrusted
from app.mcp.context import tool_call
from app.mcp.tools import MAX_LIMIT, parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import crm_service, lead_status, sequence_admin, sequence_engine, sequence_launch
from mcp.server.mcpserver.exceptions import ToolError

WRITE_TOOLS = frozenset({"create_sequence", "enroll_leads_in_sequence",
                          "unenroll_lead", "update_step_brief", "set_lead_status",
                          "delete_sequence", "append_sequence_steps", "approve_sequence",
                          # SHAPE: both RENUMBER steps, so both are gated on the
                          # sequence having no mail at stake. The gate is the
                          # service's (M-93); tests/mcp/test_sequence_shape_tools.py.
                          "remove_sequence_step", "reorder_sequence_steps",
                          # GAP-LV-15: the first MANUAL writer of a stopped
                          # status. The status rule is the service's, so route
                          # and tool cannot drift (M-93).
                          "pause_sequence", "resume_sequence"})


class StepBrief(BaseModel):
    """One step for append_sequence_steps: content and timing only."""

    brief: str = Field(min_length=10, max_length=sequence_admin.STEP_BRIEF_MAX_CHARS,
                       description="The AI's instruction for writing this step's messages")
    delay_days: int = Field(default=3, ge=0, le=60,
                            description="Days to wait after the previous step sends")


def _owned_sequence(db, sequence_id, user) -> Sequence:
    """One 404 message for an unknown id and another account's (review S-9)."""
    seq = db.get(Sequence, sequence_id)
    try:
        if seq is not None:
            crm_service.owned_strategy(db, seq.strategy_id, user)
            return seq
    except HTTPException:
        pass
    raise HTTPException(status_code=404, detail="sequence not found")


class SequenceStepCreate(BaseModel):
    """One step for create_sequence: messaging brief, timing, and channel."""

    step_no: int = Field(ge=1, le=20, description="Step number (1-based, no gaps)")
    template: str = Field(min_length=1, max_length=sequence_admin.STEP_BRIEF_MAX_CHARS,
                          description="The AI's instruction for writing this step's messages")
    delay_days: int = Field(default=3, ge=0, le=60,
                            description="Days to wait after the previous step sends")


def register(server) -> None:

    @server.tool(
        name="create_sequence",
        title="Create sequence",
        description=(
            "Creates a new multi-step email sequence for a strategy. The sequence "
            "starts in DRAFT status and must be approved/launched before it enrolls "
            "leads. Steps are numbered 1..n with no gaps. Each step has a messaging "
            "brief (the AI's instruction for personalizing messages on that step, "
            "not the message itself), a channel (email/LinkedIn/WhatsApp), and a "
            "delay in days after the previous step sends. Requires leadpilot:write scope."),
        annotations=destructive("Create sequence", idempotent=False),
    )
    def create_sequence(
        strategy_id: Annotated[str, Field(description="Strategy UUID from list_strategies")],
        name: Annotated[str, Field(min_length=1, max_length=200,
                                  description="Sequence name (e.g. 'Outreach — Email')")],
        steps: Annotated[list[SequenceStepCreate], Field(
            min_length=1, max_length=20,
            description="Steps in order (step_no, template, delay_days)")],
        channel: Annotated[str, Field(
            default="email",
            description="Default channel: 'email', 'linkedin' or 'whatsapp'")] = "email",
        booking_url: Annotated[str | None, Field(
            default=None, max_length=500,
            description="Optional calendar/booking link for step templates")] = None,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        # Map string channel to enum
        try:
            channel_enum = ChannelType(channel.lower())
        except ValueError:
            raise ToolError(f"unknown channel {channel!r}; one of: "
                           f"{', '.join(c.value for c in ChannelType)}") from None

        with tool_call(scope=scopes.WRITE) as call:
            try:
                crm_service.owned_strategy(call.db, strategy_uuid, call.user)
                # Verify step_nos are 1..n with no gaps
                step_nos = [s.step_no for s in steps]
                if sorted(step_nos) != list(range(1, len(step_nos) + 1)):
                    raise ValueError("steps must be numbered 1..n with no gaps")

                # Create the sequence
                sequence = Sequence(
                    strategy_id=strategy_uuid,
                    name=name,
                    channel=channel_enum,
                    booking_url=booking_url,
                    status=SequenceStatus.DRAFT,
                    audience="prospects",
                )
                call.db.add(sequence)
                call.db.flush()

                # Add steps
                for step in steps:
                    call.db.add(SequenceStep(
                        sequence_id=sequence.id,
                        step_no=step.step_no,
                        template=step.template,
                        delay_days=step.delay_days,
                        channel=None,
                        variant="A",
                    ))
                call.db.flush()
            except (ValueError, HTTPException) as exc:
                call.db.rollback()
                if isinstance(exc, ValueError):
                    raise ToolError(str(exc)) from None
                raise refused(call, "create_sequence", exc, target_type="strategy",
                             target_id=strategy_uuid) from None

            audit(call, "create_sequence", target_type="sequence",
                  target_id=sequence.id, outcome="created",
                  detail=f"name={name} channel={channel} steps={len(steps)}")

        return {
            "summary": f"Created sequence '{name}' with {len(steps)} step(s) in DRAFT status.",
            "sequence_id": str(sequence.id),
            "name": name,
            "channel": channel,
            "status": "draft",
            "step_count": len(steps),
            "steps": [{"step_no": s.step_no, "delay_days": s.delay_days}
                     for s in sorted(steps, key=lambda x: x.step_no)],
        }

    @server.tool(
        name="list_sequences",
        title="List sequences",
        description=(
            "Lists the sequences for a strategy (email/LinkedIn/WhatsApp channels, "
            "step count, enrollment_count, status, created_at), NEWEST FIRST, "
            "with each step's step_no, delay_days and its current brief (under "
            "untrusted_content) -- read the brief here before update_step_brief "
            "replaces it. Use strategy_id from list_strategies."),
        annotations=read_only("List sequences"),
    )
    def list_sequences(
        strategy_id: Annotated[str, Field(description="Strategy UUID from list_strategies")],
        limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
        workspace_id: Annotated[str | None, Field(
            description="Workspace id from list_workplaces; omit for your own workspace"
        )] = None,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(workspace_id=workspace_id) as call:
            crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            rows = call.db.execute(
                select(Sequence).where(Sequence.strategy_id == strategy_uuid)
                .order_by(Sequence.created_at.desc(), Sequence.id)
                .offset(offset).limit(limit)
            ).scalars().all()
            total = call.db.query(Sequence).filter(
                Sequence.strategy_id == strategy_uuid).count()
            # Keyed on the page's own sequence ids, all of them already under
            # the owned strategy (R-C4).
            enrolled = dict(call.db.execute(
                select(SequenceEnrollment.sequence_id, func.count())
                .where(SequenceEnrollment.sequence_id.in_([s.id for s in rows]))
                .group_by(SequenceEnrollment.sequence_id)).all())
            items = [
                {"id": str(s.id), "channel": s.channel.value, "name": s.name,
                 "status": s.status.value,
                 "created_at": s.created_at.isoformat() if s.created_at else None,
                 "step_count": len(s.steps),
                 "enrollment_count": enrolled.get(s.id, 0),
                 "steps": [{"step_no": st.step_no, "id": str(st.id),
                            "delay_days": st.delay_days,
                            **untrusted.envelope({"brief": st.template})}
                           for st in sorted(s.steps, key=lambda st: st.step_no)]}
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
        brief: Annotated[str, Field(min_length=10, max_length=sequence_admin.STEP_BRIEF_MAX_CHARS,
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
                released = sequence_admin.release_copy_holds(call.db, seq.id, step_no)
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
            "released_holds": released,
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
                # Same launch gate the REST route applies (sequence-permissions).
                sequence_launch.launch_checks(call.db, seq)
                skipped: dict[str, int] = {}
                enrolled = sequence_engine.enroll_leads(call.db, seq, skipped=skipped)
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
            **({"skipped": skipped} if skipped else {}),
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
                # Postgres rejects a reason wider than the column; SQLite does not.
                width = SequenceEnrollment.stop_reason.type.length
                stopped = sequence_engine.stop_live_enrollments(
                    call.db, lead.id, reason=reason[:width])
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

    @server.tool(
        name="delete_sequence",
        title="Delete sequence",
        description=(
            "Permanently deletes one sequence and its steps, enrolments, queued "
            "messages and reviews. Use it to remove a duplicate or abandoned "
            "cadence; `list_sequences` returns newest first with created_at so "
            "you can tell them apart. REFUSED if the sequence has already sent "
            "anything: those message rows are the record of what was mailed and "
            "an unsubscribe complaint is answered from them. A sequence cannot be "
            "paused; to stop one that has sent, use pause_campaign (stops the "
            "whole strategy's sending) or unenroll_lead (one lead). "
            "Deleting also clears the sequence from Autopilot's per-channel map, "
            "so Autopilot builds a fresh one rather than reusing a dead id. "
            "This cannot be undone. Requires leadpilot:write scope."),
        annotations=destructive("Delete sequence", idempotent=False),
    )
    def delete_sequence(
        sequence_id: Annotated[str, Field(
            description="Sequence UUID from list_sequences")],
    ) -> dict[str, Any]:
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                sequence = _owned_sequence(call.db, sequence_uuid, call.user)
                summary = sequence_admin.delete_sequence(call.db, sequence,
                                                         commit=False)
                call.db.flush()
            except sequence_admin.SequenceHasSentMail as exc:
                # Refusing is the guard doing its job, so it is audited as a
                # refusal and the caller is told why -- not a 500.
                audit(call, "delete_sequence", target_type="sequence",
                      target_id=sequence_uuid, outcome="refused", detail=str(exc))
                raise ToolError(str(exc)) from None
            except HTTPException as exc:
                raise refused(call, "delete_sequence", exc, target_type="sequence",
                              target_id=sequence_uuid) from None
            audit(call, "delete_sequence", target_type="sequence",
                  target_id=sequence_uuid, outcome="deleted",
                  detail=(f"{summary['name']} ({summary['channel']}, "
                          f"{summary['status']}) steps={summary['steps_deleted']} "
                          f"enrollments={summary['enrollments_deleted']} "
                          f"messages={summary['messages_deleted']}"))
        return {
            "summary": (f"Deleted sequence {summary['name']} "
                        f"({summary['channel']}) and "
                        f"{summary['messages_deleted']} queued message(s)."),
            **summary,
        }

    @server.tool(
        name="append_sequence_steps",
        title="Append sequence steps",
        description=(
            "Adds steps to the END of an existing sequence -- the way to lengthen "
            "a cadence that is live or has already sent (it can be neither deleted "
            "nor rebuilt). Append-only: nothing existing is moved, edited or "
            "removed. Each step is a brief (the AI's instruction, NOT the message) "
            "sent on the sequence's own channel `delay_days` after the step before "
            "it. CAUSES SENDS: every enrollment still in flight receives the new "
            "steps once its current last step has sent. Leads who already "
            "COMPLETED the sequence are NOT re-activated and receive nothing "
            "(`enrollments.completed_not_resumed`). Refused, adding nothing, past "
            "the plan's step limit or when a brief trips a blocking rule of the "
            "pre-send review. Read the existing briefs with list_sequences first. "
            "Requires leadpilot:write scope."),
        annotations=destructive("Append sequence steps", idempotent=False),
    )
    def append_sequence_steps(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
        steps: Annotated[list[StepBrief], Field(min_length=1, max_length=10,
                                                description="The steps to add, in order")],
    ) -> dict[str, Any]:
        TOOL = "append_sequence_steps"
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                # The route's own hourly bucket, or the tool is a way round it.
                enforce_rate_limit(str(call.user.id), "crm_write", "RATE_LIMIT_CRM_WRITE")
                sequence = _owned_sequence(call.db, sequence_uuid, call.user)
                summary = sequence_admin.append_steps(
                    call.db, sequence,
                    [sequence_admin.NewStep(template=s.brief, delay_days=s.delay_days)
                     for s in steps],
                    owner=call.user, commit=False)
            except (ValueError, PlanLimitExceeded) as exc:
                # A step rule, the cap, the review or the plan limit: the guard
                # doing its job, so it is audited as a refusal, not a 500.
                call.db.rollback()
                reason = getattr(exc, "message", None) or str(exc)
                audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                      outcome="refused", detail=reason)
                raise ToolError(reason) from None
            except HTTPException as exc:
                raise refused(call, TOOL, exc, target_type="sequence",
                              target_id=sequence_uuid) from None
            audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                  outcome="appended", detail=(f"steps={summary['added_step_nos']} "
                                              f"enrollments={summary['enrollments']}"))
        counts = summary["enrollments"]
        return {
            "summary": (f"Added step(s) {summary['added_step_nos']} to sequence "
                        f"{summary['name']}; it now has {summary['step_count']}. "
                        f"{counts['continuing']} enrollment(s) in flight will receive "
                        f"them; {counts['completed_not_resumed']} completed and "
                        f"{counts['stopped']} stopped enrollment(s) will not."),
            **summary,
        }

    @server.tool(
        name="pause_sequence",
        title="Pause one sequence",
        description=(
            "STOPS one sequence sending and enrolling, reversibly, without "
            "touching the strategy's other sequences. Mail already queued stays "
            "queued and goes out when the sequence is resumed -- nothing is "
            "cancelled and nothing is deleted, so this is the control to reach "
            "for when a cadence is duplicating another one or its copy is wrong. "
            "Returns `held`: how many messages the pause is holding back. "
            "Refused for a COMPLETED or already-paused sequence. Note a DRAFT "
            "sequence CAN send, so pausing a draft is meaningful. "
            "Requires leadpilot:write scope."),
        annotations=destructive("Pause sequence", idempotent=False),
    )
    def pause_sequence(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
    ) -> dict[str, Any]:
        TOOL = "pause_sequence"
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                sequence = _owned_sequence(call.db, sequence_uuid, call.user)
                summary = sequence_admin.pause_sequence(call.db, sequence, commit=False)
            except ValueError as exc:
                # PauseRefused: the status rule doing its job. The rule is the
                # service's, so the tool cannot drift from the REST route (M-93).
                call.db.rollback()
                reason = getattr(exc, "message", None) or str(exc)
                audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                      outcome="refused", detail=reason)
                raise ToolError(reason) from None
            except HTTPException as exc:
                raise refused(call, TOOL, exc, target_type="sequence",
                              target_id=sequence_uuid) from None
            audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                  outcome="paused",
                  detail=(f"{summary['paused_from_status']} -> paused "
                          f"held={summary['held']}"))
        return {
            "summary": (f"Sequence '{sequence.name}' is paused; "
                        f"{summary['held']} queued message(s) are held and will go "
                        f"out if you resume it."),
            "sequence_id": str(sequence_uuid),
            **summary,
        }

    @server.tool(
        name="resume_sequence",
        title="Resume a paused sequence",
        description=(
            "Undoes pause_sequence: the sequence goes back to the status it was "
            "paused from (draft, pending_approval or active) and its held mail "
            "may go out again. Returns `released`: how many messages that is. "
            "Refused when the sequence is not paused. Requires leadpilot:write "
            "scope."),
        annotations=destructive("Resume sequence", idempotent=False),
    )
    def resume_sequence(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
    ) -> dict[str, Any]:
        TOOL = "resume_sequence"
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                sequence = _owned_sequence(call.db, sequence_uuid, call.user)
                summary = sequence_admin.resume_sequence(call.db, sequence, commit=False)
            except ValueError as exc:
                call.db.rollback()
                reason = getattr(exc, "message", None) or str(exc)
                audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                      outcome="refused", detail=reason)
                raise ToolError(reason) from None
            except HTTPException as exc:
                raise refused(call, TOOL, exc, target_type="sequence",
                              target_id=sequence_uuid) from None
            audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                  outcome="resumed",
                  detail=f"paused -> {summary['status']} released={summary['released']}")
        return {
            "summary": (f"Sequence '{sequence.name}' is {summary['status']} again; "
                        f"{summary['released']} queued message(s) may now go out."),
            "sequence_id": str(sequence_uuid),
            **summary,
        }

    @server.tool(
        name="remove_sequence_step",
        title="Remove sequence step",
        description=(
            "Deletes ONE step from a sequence and RENUMBERS the steps after it "
            "so the cadence stays 1..n with no gaps -- removing step 2 of 4 "
            "makes the old step 3 the new step 2. The result's `renumbered` map "
            "gives every old number that moved and its new number; read it "
            "before you refer to a step number again. REFUSED, changing nothing, "
            "once mail is at stake: if the sequence has already sent anything, "
            "or has any message still to go out, the refusal reports both counts "
            "(a queued message records its step by number only, so renumbering "
            "would change what a prospect receives). Also refused for the last "
            "remaining step -- a sequence must keep one; delete the sequence "
            "instead. To change what a step SAYS rather than remove it, use "
            "update_step_brief, which is allowed at any status; to lengthen a "
            "cadence that has sent, use append_sequence_steps. "
            "Requires leadpilot:write scope."),
        annotations=destructive("Remove sequence step", idempotent=False),
    )
    def remove_sequence_step(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
        step_no: Annotated[int, Field(ge=1, le=SEQUENCE_STEP_CAP,
                                      description="The step number to delete, as it "
                                                  "stands now")],
    ) -> dict[str, Any]:
        TOOL = "remove_sequence_step"
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                # The route's own hourly bucket, or the tool is a way round it.
                enforce_rate_limit(str(call.user.id), "crm_write", "RATE_LIMIT_CRM_WRITE")
                sequence = _owned_sequence(call.db, sequence_uuid, call.user)
                summary = sequence_admin.remove_step(call.db, sequence, step_no,
                                                     commit=False)
            except (ValueError, PlanLimitExceeded) as exc:
                # The shape gate, the last-step rule, an unknown step number, a
                # lost race or the pre-send review: the guard doing its job, so
                # it is audited as a refusal, not a 500. The gate lives in the
                # service (M-93), which is why the tool cannot drift from the
                # REST route -- asserted in tests/mcp/test_sequence_shape_tools.py.
                call.db.rollback()
                reason = getattr(exc, "message", None) or str(exc)
                audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                      outcome="refused", detail=reason)
                raise ToolError(reason) from None
            except HTTPException as exc:
                raise refused(call, TOOL, exc, target_type="sequence",
                              target_id=sequence_uuid) from None
            audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                  outcome="removed", detail=(f"step={step_no} "
                                             f"renumbered={summary['renumbered']} "
                                             f"steps={summary['step_count']}"))
        return {
            "summary": (f"Removed step {step_no} from sequence {summary['name']}; "
                        f"it now has {summary['step_count']} step(s). "
                        f"Renumbered (old -> new): {summary['renumbered'] or 'nothing'}."),
            **summary,
        }

    @server.tool(
        name="reorder_sequence_steps",
        title="Reorder sequence steps",
        description=(
            "RENUMBERS a sequence's steps into a new order. `order` is the "
            "sequence's EXISTING step numbers in the order wanted and must name "
            "every one of them exactly once -- `order[0]` becomes step 1, "
            "`order[1]` step 2, and so on; a partial list is refused because it "
            "would leave the numbering ambiguous. Nothing is added or deleted "
            "and no brief is rewritten; only the numbers move, so the result's "
            "`mapping` (old number -> new number) is what to read before "
            "referring to a step again. REFUSED, changing nothing, once mail is "
            "at stake: if the sequence has already sent anything, or has any "
            "message still to go out, the refusal reports both counts (a queued "
            "message records its step by number only, so renumbering would "
            "change what a prospect receives). To change what a step SAYS "
            "instead of where it sits, use update_step_brief, which is allowed "
            "at any status; to lengthen a cadence that has sent, use "
            "append_sequence_steps. Requires leadpilot:write scope."),
        annotations=destructive("Reorder sequence steps", idempotent=False),
    )
    def reorder_sequence_steps(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
        # min_length is 1, NOT 2, to match `StepsReorder.order` on the REST
        # route (`app/api/sequences.py`). At 2 a one-step sequence met a raw
        # schema error here while the route answered 200 for the same body --
        # `{"order": [1]}` IS a valid permutation of a one-step sequence, so
        # the honest answer is the no-op the caller asked for. One input rule
        # in two callers is the shape M-93 warns about. An EMPTY list is
        # still refused: it names no step at all, and the service's
        # permutation message would read as if the sequence were empty.
        order: Annotated[list[int], Field(min_length=1,
                                          max_length=SEQUENCE_STEP_CAP,
                                          description="Every current step_no, each "
                                                      "exactly once, in the order "
                                                      "wanted: order[0] becomes step 1")],
    ) -> dict[str, Any]:
        TOOL = "reorder_sequence_steps"
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                # The route's own hourly bucket, or the tool is a way round it.
                enforce_rate_limit(str(call.user.id), "crm_write", "RATE_LIMIT_CRM_WRITE")
                sequence = _owned_sequence(call.db, sequence_uuid, call.user)
                summary = sequence_admin.reorder_steps(call.db, sequence, list(order),
                                                       commit=False)
            except (ValueError, PlanLimitExceeded) as exc:
                # Same three branches as remove_sequence_step, same reason.
                call.db.rollback()
                reason = getattr(exc, "message", None) or str(exc)
                audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                      outcome="refused", detail=reason)
                raise ToolError(reason) from None
            except HTTPException as exc:
                raise refused(call, TOOL, exc, target_type="sequence",
                              target_id=sequence_uuid) from None
            audit(call, TOOL, target_type="sequence", target_id=sequence_uuid,
                  outcome="reordered", detail=(f"mapping={summary['mapping']} "
                                               f"steps={summary['step_count']}"))
        return {
            "summary": (f"Reordered the {summary['step_count']} step(s) of sequence "
                        f"{summary['name']}. New numbering (old -> new): "
                        f"{summary['mapping']}."),
            **summary,
        }

    @server.tool(
        name="set_lead_status",
        title="Set lead status",
        description=(
            "Moves one lead to a new status, applying the same transition rules "
            "the web app enforces. Use this to take a lead out of the pipeline: "
            "'dropped' stops every live enrollment, cancels its pending messages, "
            "and the send path then refuses the lead, so it is the way to stop a "
            "wrong or non-compliant lead for good rather than only unenrolling it. "
            "Allowed moves depend on the current status (sourced/enriched/"
            "email_found -> dropped; verified <-> flagged -> dropped; and the "
            "post-meeting stages). One of YOUR OWN bulk-imported leads "
            "(uploaded by CSV) may also move straight to 'verified' from "
            "'sourced', 'enriched' or 'email_found', not only 'flagged' -- a "
            "sourced or dataset lead in those statuses still cannot. Setting "
            "the status the lead already has is a no-op, not an error. A "
            "disallowed move is refused and changes nothing. A connected CRM "
            "is updated by the next 15-minute sync, not immediately. Requires "
            "leadpilot:write scope."),
        annotations=destructive("Set lead status", idempotent=True),
    )
    def set_lead_status(
        lead_id: Annotated[str, Field(description="Lead UUID from list_leads")],
        status: Annotated[str, Field(
            description="Target status, e.g. 'dropped' to take the lead out of "
                        "the pipeline")],
        reason: Annotated[str, Field(
            max_length=500,
            description="Why. Recorded in the audit trail, not on the lead")] = "",
    ) -> dict[str, Any]:
        lead_uuid = parse_id(lead_id, "lead_id")
        try:
            target = LeadStatus(status)
        except ValueError:
            raise ToolError(
                f"unknown status {status!r}; one of: "
                f"{', '.join(sorted(s.value for s in LeadStatus))}") from None
        with tool_call(scope=scopes.WRITE) as call:
            try:
                lead = crm_service.owned_lead(call.db, lead_uuid, call.user)
                previous = lead.status
                # The caller's reason goes in the AUDIT row only (below).
                # What is stored on the stopped enrollments must stay inside
                # sequence_completion's vocabulary, or categorize() returns
                # `other` and this deliberate removal is counted as an
                # UNAUTHORISED drop -- while the identical move through
                # PATCH /leads/{id} is counted as `lead_removed`. The "_mcp"
                # suffix still records the channel: categorize() matches on
                # prefix, so `lead_removed_mcp` -> lead_removed and
                # `crm_closed_won_mcp` -> crm_closed. Free model text would
                # also put lead PII in a field that completion reports read.
                moved = lead_status.set_status(
                    call.db, lead, target,
                    reason=f"{sequence_engine.status_stop_reason(target)}_mcp",
                    commit=False)
                call.db.flush()
            except lead_status.InvalidTransition as exc:
                # A refused move is the backend doing its job, so it is audited
                # as a refusal and the caller is told why -- not a 500.
                audit(call, "set_lead_status", target_type="lead",
                      target_id=lead_uuid, outcome="refused", detail=str(exc))
                raise ToolError(str(exc)) from None
            except HTTPException as exc:
                raise refused(call, "set_lead_status", exc, target_type="lead",
                              target_id=lead_uuid) from None
            audit(call, "set_lead_status", target_type="lead",
                  target_id=lead_uuid,
                  outcome="moved" if moved else "unchanged",
                  detail=f"{previous.value}->{target.value}"
                         + (f" reason={reason[:200]}" if reason else ""))
        return {
            "summary": (f"Lead {lead_uuid} moved from {previous.value} to "
                        f"{target.value}." if moved else
                        f"Lead {lead_uuid} is already {target.value}; nothing changed."),
            "lead_id": str(lead_uuid),
            "previous_status": previous.value,
            "status": target.value,
            "moved": moved,
        }

    @server.tool(
        name="approve_sequence",
        title="Approve and activate sequence",
        description=(
            "Activates a sequence, launching it for all enrolled leads. If DRAFT, moves "
            "to ACTIVE. Messages start generating immediately. Requires leadpilot:write scope."),
        annotations=destructive("Approve sequence", idempotent=False),
    )
    def approve_sequence(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
    ) -> dict[str, Any]:
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                from datetime import datetime, timezone  # noqa: PLC0415
                sequence = crm_service.owned_sequence(call.db, sequence_uuid, call.user)
                old_status = sequence.status

                if sequence.status == SequenceStatus.ACTIVE:
                    return {
                        "summary": f"Sequence '{sequence.name}' is already ACTIVE.",
                        "sequence_id": str(sequence_uuid),
                        "status": sequence.status.value,
                    }

                if sequence.status not in (SequenceStatus.DRAFT, SequenceStatus.PENDING_APPROVAL):
                    raise HTTPException(
                        status_code=409,
                        detail={"error": "cannot_activate", "message": f"Status is {sequence.status.value}"})

                # Same launch gate the REST route applies (sequence-permissions).
                sequence_launch.launch_checks(call.db, sequence)

                sequence.status = SequenceStatus.ACTIVE
                sequence.approved_by_user_id = call.user.id
                sequence.approved_at = datetime.now(timezone.utc)
                call.db.commit()

                audit(call, "approve_sequence", target_type="sequence",
                      target_id=sequence_uuid, outcome="activated",
                      detail=f"{old_status.value} -> ACTIVE")

                return {
                    "summary": f"Sequence '{sequence.name}' activated successfully.",
                    "sequence_id": str(sequence_uuid),
                    "status": sequence.status.value,
                }

            except HTTPException as exc:
                raise refused(call, "approve_sequence", exc, target_type="sequence",
                              target_id=sequence_uuid) from None
