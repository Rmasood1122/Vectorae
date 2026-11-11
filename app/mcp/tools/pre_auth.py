"""Pre-auth tools: create_pre_auth, get_pre_auth, cancel_pre_auth.

Wraps app/services/send_approval_pre_auth.py. The feature gate
(send_approval_pre_auth_enabled system setting) must be ON; if off,
create_pre_auth returns a tool error. Email only -- LinkedIn is NEVER
pre-authorized. All writes are destructiveHint=true and audited in
security_audit_events (action mcp.<tool>).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import Field

from app.mcp import scopes
from app.mcp.context import tool_call
from app.mcp.tools import read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import send_approval_pre_auth
from mcp.server.mcpserver.exceptions import ToolError

WRITE_TOOLS = frozenset({"create_pre_auth", "cancel_pre_auth"})


def register(server) -> None:

    @server.tool(
        name="create_pre_auth",
        title="Pre-authorize sends",
        description=(
            "Pre-authorizes daily automatic email sends for up to 30 days. "
            "Email only -- LinkedIn is NEVER pre-authorized via this tool. "
            "Requires the send_approval_pre_auth_enabled system setting to be ON "
            "(admin enables after Terms §3 and Privacy §3 are updated). "
            "Replaces any existing pre-auth. The beat task at 07:30 UTC approves "
            "email automatically until authorized_until is reached."),
        annotations=destructive("Pre-authorize sends", idempotent=False),
    )
    def create_pre_auth(
        days: Annotated[int, Field(ge=1, le=30,
                                   description="Days to pre-authorize (1–30)")],
    ) -> dict[str, Any]:
        with tool_call(scope=scopes.WRITE) as call:
            try:
                row = send_approval_pre_auth.create_or_replace(
                    call.db, call.user.id,
                    actor_id=call.user.id,
                    days=days,
                )
            except send_approval_pre_auth.PreAuthError as exc:
                raise ToolError(str(exc)) from None
            except HTTPException as exc:
                raise refused(call, "create_pre_auth", exc, target_type="pre_auth",
                              target_id=call.user.id) from None
            audit(call, "create_pre_auth", target_type="pre_auth",
                  target_id=call.user.id, outcome="created",
                  detail=f"days={days}")
        return {
            "summary": (
                f"Pre-auth created: email sends approved daily for {days} days "
                f"until {row.authorized_until.isoformat()}."),
            "user_id": str(row.user_id),
            "channels": list(row.channels_json),
            "authorized_until": row.authorized_until.isoformat(),
            "days_requested": days,
        }

    @server.tool(
        name="get_pre_auth",
        title="Get pre-auth status",
        description="Returns the active send pre-authorization for this account, "
                    "or {active: false} if none.",
        annotations=read_only("Get pre-auth status"),
    )
    def get_pre_auth() -> dict[str, Any]:
        with tool_call() as call:
            row = send_approval_pre_auth.get_active(call.db, call.user.id)
        if row is None:
            return {"summary": "No active pre-auth.", "active": False}
        return {
            "summary": (
                f"Active pre-auth: email sends approved until "
                f"{row.authorized_until.isoformat()}."),
            "active": True,
            "channels": list(row.channels_json),
            "authorized_until": row.authorized_until.isoformat(),
        }

    @server.tool(
        name="cancel_pre_auth",
        title="Cancel pre-auth",
        description=(
            "Cancels the active send pre-authorization. Daily sends revert to "
            "requiring manual approve_send after the next beat run."),
        annotations=destructive("Cancel pre-auth", idempotent=True),
    )
    def cancel_pre_auth() -> dict[str, Any]:
        with tool_call(scope=scopes.WRITE) as call:
            try:
                existed = send_approval_pre_auth.cancel(call.db, call.user.id)
            except HTTPException as exc:
                raise refused(call, "cancel_pre_auth", exc, target_type="pre_auth",
                              target_id=call.user.id) from None
            if existed:
                audit(call, "cancel_pre_auth", target_type="pre_auth",
                      target_id=call.user.id, outcome="cancelled")
        return {
            "summary": "Pre-auth cancelled." if existed else "No active pre-auth to cancel.",
            "cancelled": existed,
        }
