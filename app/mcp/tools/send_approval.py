"""Send approval tools: get_send_approval_state, approve_send, decline_send.

This extends CONN-WRITES (DECISIONS.md) beyond the v1 scope. approve_send is
the tool held back in v1 ("approve_message is out of v1 ... nothing is sent
or scheduled from Claude in v1"). As of v2 it is included with full guards:

  - destructiveHint: true -- client asks the person before each call
  - Requires leadpilot:write scope
  - Security audit row on every call (done or refused)
  - LinkedIn requires explicit acknowledgement of the in-tool warning AND
    the versioned LINKEDIN_WARNING_VERSION constant from the service layer
  - Every individual message still passes the full compliance gate at send time

Nothing here marks individual messages as sent. It calls
daily_send_approval.approve(), which releases pending automatic messages on
the specified channels through the normal send-time gate.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import Field

from app.mcp import scopes
from app.mcp.context import tool_call
from app.mcp.tools import read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import daily_send_approval
from mcp.server.mcpserver.exceptions import ToolError

WRITE_TOOLS = frozenset({"approve_send", "decline_send"})


def register(server) -> None:

    @server.tool(
        name="get_send_approval_state",
        title="Get send approval state",
        description=(
            "Returns today's send approval state: approved/declined/pending, "
            "which channels are approved, queued message counts per channel, "
            "and timezone. Use before approve_send to see what's waiting."),
        annotations=read_only("Get send approval state"),
    )
    def get_send_approval_state() -> dict[str, Any]:
        with tool_call() as call:
            s = daily_send_approval.state(call.db, call.user.id)
        approved = s.get("approved_channels", [])
        status = s.get("status", "unknown")
        queued = s.get("queued_counts", {})
        return {
            "summary": (
                f"Send approval: status={status}. "
                f"Approved channels: {approved or 'none'}. "
                f"Queued: {queued}."),
            **s,
        }

    @server.tool(
        name="approve_send",
        title="Approve today's sends",
        description=(
            "Approves automatic sends for today on the specified channels. "
            "Email: approved unconditionally (within compliance limits). "
            "LinkedIn: requires linkedin_risk_acknowledged=true AND "
            "linkedin_warning_version matching the current version "
            f"({daily_send_approval.LINKEDIN_WARNING_VERSION}) -- the caller "
            "must confirm they have read the LinkedIn warning. Vectorae sends "
            "nothing on LinkedIn: approving turns today's LinkedIn steps into "
            "tasks the user opens and sends themselves. "
            "Each message still passes the full compliance check at send time. "
            "Channels not listed remain unapproved for today."),
        annotations=destructive("Approve today's sends", idempotent=False),
    )
    def approve_send(
        channels: Annotated[
            list[str],
            Field(description=(
                "Channels to approve today: 'email', 'linkedin', 'whatsapp', "
                "'phone'. Include only channels you intend to approve.")),
        ],
        linkedin_risk_acknowledged: Annotated[
            bool,
            Field(description=(
                "Required to be true when 'linkedin' is in channels. "
                "Confirms the user has read the LinkedIn warning (the steps "
                "become tasks they send themselves).")),
        ] = False,
        linkedin_warning_version: Annotated[
            str | None,
            Field(description=(
                "Required when 'linkedin' is in channels. Must equal "
                f"'{daily_send_approval.LINKEDIN_WARNING_VERSION}'.")),
        ] = None,
    ) -> dict[str, Any]:
        with tool_call(scope=scopes.WRITE) as call:
            try:
                result = daily_send_approval.approve(
                    call.db, call.user.id,
                    actor_id=call.user.id,
                    channels=channels,
                    linkedin_risk_acknowledged=linkedin_risk_acknowledged,
                    linkedin_warning_version=linkedin_warning_version,
                )
            except daily_send_approval.ApprovalError as exc:
                raise ToolError(str(exc)) from None
            except HTTPException as exc:
                raise refused(call, "approve_send", exc, target_type="send_approval",
                              target_id=call.user.id) from None
            approved_ch = result.get("approved_channels", [])
            audit(call, "approve_send", target_type="send_approval",
                  target_id=call.user.id, outcome="approved",
                  detail=f"channels={approved_ch}")
        return {
            "summary": f"Sends approved for today. Channels: {approved_ch}.",
            "approved_channels": approved_ch,
            "released": result.get("released", 0),
        }

    @server.tool(
        name="decline_send",
        title="Decline today's sends",
        description=(
            "Declines (pauses) automatic sends for today. Any messages queued "
            "for today will not send until a fresh approve_send call. "
            "Any previously approved channels for today are also cleared."),
        annotations=destructive("Decline today's sends", idempotent=True),
    )
    def decline_send(
        note: Annotated[
            str | None,
            Field(max_length=500, description="Optional reason for declining"),
        ] = None,
    ) -> dict[str, Any]:
        with tool_call(scope=scopes.WRITE) as call:
            try:
                result = daily_send_approval.decline(
                    call.db, call.user.id,
                    actor_id=call.user.id,
                    note=note,
                )
            except daily_send_approval.ApprovalError as exc:
                raise ToolError(str(exc)) from None
            except HTTPException as exc:
                raise refused(call, "decline_send", exc, target_type="send_approval",
                              target_id=call.user.id) from None
            audit(call, "decline_send", target_type="send_approval",
                  target_id=call.user.id, outcome="declined",
                  detail=note or "")
        return {
            "summary": "Today's sends declined.",
            **{k: result[k] for k in result if k in ("status", "queued_counts")},
        }
