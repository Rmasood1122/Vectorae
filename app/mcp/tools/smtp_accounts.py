"""MCP connector tools for managing SMTP accounts and testing sends.

The user may connect up to 50 custom SMTP mailboxes per workspace to send mail
directly from their own infrastructure. These tools let them:

  list_smtp_accounts         see all connected SMTP accounts and their status
  add_smtp_account           connect a new account (encrypts password at rest)
  test_smtp_account          verify credentials by opening a live connection
  update_smtp_account_status pause/resume an account without deleting it
  delete_smtp_account        permanently remove an account

Each write operation audits as `mcp.smtp_accounts` (CONN-AUDIT).
"""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from app.mcp import scopes
from app.mcp.context import tool_call
from app.mcp.tools import MAX_LIMIT, parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import custom_smtp_service as svc
from app.services.smtp_channel import SmtpChannel

WRITE_TOOLS = frozenset({"add_smtp_account", "test_smtp_account",
                         "update_smtp_account_status", "delete_smtp_account"})


def register(server) -> None:

    @server.tool(
        name="list_smtp_accounts",
        title="List SMTP accounts",
        description=(
            "List all SMTP accounts connected by this workspace. Returns account "
            "id, email, host, port, display name, daily limit, active status, "
            "and connection history."
        ),
        annotations=read_only("List SMTP accounts"),
    )
    async def list_smtp_accounts_handler() -> dict[str, Any]:
        """List SMTP accounts for the current user."""
        with tool_call(scopes.READ, "list_smtp_accounts") as ctx:
            if ctx.call.user is None:
                raise ToolError("authentication required")
            accounts = svc.list_accounts(ctx.db, ctx.call.user.id)
            return {
                "accounts": [
                    {
                        "id": str(a.id),
                        "email_address": a.email_address,
                        "display_name": a.display_name,
                        "smtp_host": a.smtp_host,
                        "smtp_port": a.smtp_port,
                        "use_tls": a.use_tls,
                        "daily_limit": a.daily_limit,
                        "is_active": a.is_active,
                        "sends_today": svc.sends_today(ctx.db, a.id),
                        "created_at": a.created_at.isoformat(),
                    }
                    for a in accounts
                ],
                "count": len(accounts),
            }

    @server.tool(
        name="add_smtp_account",
        title="Add SMTP account",
        description=(
            "Connect a new SMTP mailbox to this workspace. The password is "
            "encrypted at rest. Returns the account id if successful."
        ),
        annotations={"destructiveHint": True},
    )
    async def add_smtp_account_handler(
        email_address: Annotated[str, Field(description="Email address for this mailbox")],
        smtp_host: Annotated[str, Field(description="SMTP server hostname, e.g., smtp.gmail.com")],
        smtp_port: Annotated[int, Field(description="SMTP port (typically 587 for TLS, 465 for SSL)", default=587, ge=1, le=65535)],
        smtp_username: Annotated[str, Field(description="SMTP username (often the email address)")],
        smtp_password: Annotated[str, Field(description="SMTP password (encrypted before storage, never logged)")],
        display_name: Annotated[str | None, Field(description="Friendly name for this account", default=None)] = None,
        use_tls: Annotated[bool, Field(description="Use TLS (true for port 587, false for port 465)", default=True)] = True,
        daily_limit: Annotated[int, Field(description="Max sends per day from this account (1-500)", ge=1, le=500, default=25)] = 25,
    ) -> dict[str, Any]:
        """Add a new SMTP account."""
        with tool_call(scopes.WRITE, "add_smtp_account") as ctx:
            if ctx.call.user is None:
                raise ToolError("authentication required")
            try:
                account = svc.add_account(
                    session=ctx.db,
                    user_id=ctx.call.user.id,
                    email_address=email_address,
                    smtp_host=smtp_host,
                    smtp_port=smtp_port,
                    smtp_username=smtp_username,
                    smtp_password=smtp_password,
                    display_name=display_name,
                    use_tls=use_tls,
                    daily_limit=daily_limit,
                )
                ctx.db.commit()
                audit(ctx.db, ctx.call.user.id, "mcp.add_smtp_account",
                      {"email": email_address, "host": smtp_host})
                return {
                    "id": str(account.id),
                    "email_address": account.email_address,
                    "status": "added",
                }
            except svc.SmtpServiceError as e:
                refused(ctx.db, ctx.call.user.id, "mcp.add_smtp_account",
                        {"error": str(e)})
                raise ToolError(str(e))

    @server.tool(
        name="test_smtp_account",
        title="Test SMTP account",
        description=(
            "Verify SMTP credentials by opening a live connection. Tests TLS "
            "if configured. Returns success or error details."
        ),
        annotations={"destructiveHint": True},
    )
    async def test_smtp_account_handler(
        account_id: Annotated[str, Field(description="SMTP account id (UUID)")],
    ) -> dict[str, Any]:
        """Test an SMTP account's credentials."""
        with tool_call(scopes.READ, "test_smtp_account") as ctx:
            if ctx.call.user is None:
                raise ToolError("authentication required")
            aid = parse_id(account_id, "account_id")
            try:
                account = svc.get_account_or_404(ctx.db, aid, ctx.call.user.id)
            except svc.SmtpServiceError as e:
                raise ToolError(f"account not found: {account_id}")
            channel = SmtpChannel(account)
            ok = channel.health_check()
            if ok:
                audit(ctx.db, ctx.call.user.id, "mcp.test_smtp_account",
                      {"account_id": str(aid), "result": "success"})
                return {"ok": True, "message": "SMTP connection successful"}
            else:
                refused(ctx.db, ctx.call.user.id, "mcp.test_smtp_account",
                        {"account_id": str(aid), "result": "failed"})
                raise ToolError(
                    "SMTP connection failed — check host, port, credentials and TLS setting"
                )

    @server.tool(
        name="update_smtp_account_status",
        title="Pause or resume SMTP account",
        description=(
            "Pause an SMTP account temporarily (is_active=false) without deleting it, "
            "or resume a paused account. The account remains in the workspace."
        ),
        annotations={"destructiveHint": True},
    )
    async def update_smtp_account_status_handler(
        account_id: Annotated[str, Field(description="SMTP account id (UUID)")],
        is_active: Annotated[bool, Field(description="true to resume, false to pause")],
    ) -> dict[str, Any]:
        """Pause or resume an SMTP account."""
        with tool_call(scopes.WRITE, "update_smtp_account_status") as ctx:
            if ctx.call.user is None:
                raise ToolError("authentication required")
            aid = parse_id(account_id, "account_id")
            try:
                account = svc.get_account_or_404(ctx.db, aid, ctx.call.user.id)
                account.is_active = is_active
                ctx.db.commit()
                audit(ctx.db, ctx.call.user.id, "mcp.update_smtp_account_status",
                      {"account_id": str(aid), "is_active": is_active})
                status = "resumed" if is_active else "paused"
                return {
                    "id": str(account.id),
                    "email_address": account.email_address,
                    "status": status,
                }
            except svc.SmtpServiceError as e:
                raise ToolError(f"account not found: {account_id}")

    @server.tool(
        name="delete_smtp_account",
        title="Delete SMTP account",
        description=(
            "Permanently remove an SMTP account from this workspace. "
            "The account is soft-deleted (marked inactive). Cannot be undone."
        ),
        annotations={"destructiveHint": True},
    )
    async def delete_smtp_account_handler(
        account_id: Annotated[str, Field(description="SMTP account id (UUID)")],
    ) -> dict[str, Any]:
        """Delete an SMTP account."""
        with tool_call(scopes.WRITE, "delete_smtp_account") as ctx:
            if ctx.call.user is None:
                raise ToolError("authentication required")
            aid = parse_id(account_id, "account_id")
            try:
                svc.remove_account(ctx.db, aid, ctx.call.user.id)
                ctx.db.commit()
                audit(ctx.db, ctx.call.user.id, "mcp.delete_smtp_account",
                      {"account_id": str(aid)})
                return {
                    "id": str(aid),
                    "status": "deleted",
                }
            except svc.SmtpServiceError as e:
                refused(ctx.db, ctx.call.user.id, "mcp.delete_smtp_account",
                        {"account_id": str(aid), "error": str(e)})
                raise ToolError(str(e))
