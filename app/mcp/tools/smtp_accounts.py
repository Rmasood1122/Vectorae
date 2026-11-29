"""MCP connector tools for managing SMTP accounts and testing sends.

The user may connect up to 50 custom SMTP mailboxes per workspace to send mail
directly from their own infrastructure. These tools let them:

  list_smtp_accounts         see all connected SMTP accounts and their status
  add_smtp_account           connect a new account (encrypts password at rest)
  test_smtp_account          verify credentials by opening a live connection
  update_smtp_account_status pause/resume an account without deleting it
  delete_smtp_account        deactivate an account (soft delete)

Each write operation audits as `mcp.<tool>` (CONN-AUDIT) and needs the
`leadpilot:write` scope -- at the tool, via `tool_call(scope=...)`, and in
`app/mcp/server.py`'s `all_write_tools` union, which builds the HTTP scope
challenge. Both halves are required: the union alone is what a read-scoped
HTTP client is challenged on.

`tool_call()` yields a `ToolCall` whose fields are (db, user, token) -- there
is no `.call`. `campaigns.audit` / `campaigns.refused` take `(call, tool)`
positionally and everything else by keyword. `refused` reads
`exc.status_code`, so it cannot take the `SmtpServiceError` this module's
service raises; `_refuse` below records the same audit row for it.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from app.mcp import scopes
from app.mcp.context import ToolCall, tool_call
from app.mcp.tools import parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive
from app.services import custom_smtp_service as svc
from app.services.smtp_channel import SmtpChannel

WRITE_TOOLS = frozenset({"add_smtp_account", "test_smtp_account",
                         "update_smtp_account_status", "delete_smtp_account"})

#: `security_audit_events.target_type` for every row these tools write.
TARGET = "smtp_account"


def _refuse(call: ToolCall, tool: str, exc: Exception, *,
            target_id: uuid.UUID | None) -> ToolError:
    """Audit a refusal the service raised, then hand the model its message.

    `campaigns.refused` is the equivalent for an HTTPException; it reads
    `exc.status_code`, which `svc.SmtpServiceError` does not carry.
    """
    call.db.rollback()
    audit(call, tool, target_type=TARGET, target_id=target_id,
          outcome="refused", detail=str(exc))
    return ToolError(str(exc) if target_id is None
                     else f"{exc} (account_id={target_id})")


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
        with tool_call() as call:
            accounts = svc.list_accounts(call.db, call.user.id)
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
                        "sends_today": svc.sends_today(call.db, a.id),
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
        annotations=destructive("Add SMTP account", idempotent=False),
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
        with tool_call(scope=scopes.WRITE) as call:
            try:
                account = svc.add_account(
                    session=call.db,
                    user_id=call.user.id,
                    email_address=email_address,
                    smtp_host=smtp_host,
                    smtp_port=smtp_port,
                    smtp_username=smtp_username,
                    smtp_password=smtp_password,
                    display_name=display_name,
                    use_tls=use_tls,
                    daily_limit=daily_limit,
                )
                account_id = account.id
                call.db.commit()
            except svc.SmtpServiceError as exc:
                # The password is never in the detail: only host and port.
                raise _refuse(call, "add_smtp_account", exc, target_id=None) from None
            audit(call, "add_smtp_account", target_type=TARGET, target_id=account_id,
                  outcome="added", detail=f"host={smtp_host}:{smtp_port}")
            return {
                "id": str(account_id),
                "email_address": email_address,
                "status": "added",
            }

    @server.tool(
        name="test_smtp_account",
        title="Test SMTP account",
        description=(
            "Verify SMTP credentials by opening a live connection. Tests TLS "
            "if configured. Returns success or error details."
        ),
        annotations=destructive("Test SMTP account", idempotent=True),
    )
    async def test_smtp_account_handler(
        account_id: Annotated[str, Field(description="SMTP account id (UUID)")],
    ) -> dict[str, Any]:
        """Test an SMTP account's credentials."""
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                account = svc.get_account_or_404(call.db, aid, call.user.id)
            except svc.SmtpServiceError as exc:
                raise _refuse(call, "test_smtp_account", exc, target_id=aid) from None
            if SmtpChannel(account).health_check():
                audit(call, "test_smtp_account", target_type=TARGET, target_id=aid,
                      outcome="success")
                return {"ok": True, "message": "SMTP connection successful"}
            audit(call, "test_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="failed")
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
        annotations=destructive("Pause or resume SMTP account", idempotent=True),
    )
    async def update_smtp_account_status_handler(
        account_id: Annotated[str, Field(description="SMTP account id (UUID)")],
        is_active: Annotated[bool, Field(description="true to resume, false to pause")],
    ) -> dict[str, Any]:
        """Pause or resume an SMTP account."""
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                account = svc.get_account_or_404(call.db, aid, call.user.id)
            except svc.SmtpServiceError as exc:
                raise _refuse(call, "update_smtp_account_status", exc,
                              target_id=aid) from None
            account.is_active = is_active
            email_address = account.email_address
            call.db.commit()
            status = "resumed" if is_active else "paused"
            audit(call, "update_smtp_account_status", target_type=TARGET,
                  target_id=aid, outcome=status)
            return {
                "id": str(aid),
                "email_address": email_address,
                "status": status,
            }

    @server.tool(
        name="delete_smtp_account",
        title="Delete SMTP account",
        # Left exactly as merged: it says "Permanently remove" and then
        # "soft-deleted", which contradict. The connector skill reference
        # repeats the first half. Reported, not changed here -- a docs agent
        # owns `.claude/skills/leadpilot-outbound/references/tools.md` and its
        # filecmp-compared copy under `plugins/leadpilot/`, and the wording
        # should move in one place with them (R-C1).
        description=(
            "Permanently remove an SMTP account from this workspace. "
            "The account is soft-deleted (marked inactive). Cannot be undone."
        ),
        annotations=destructive("Delete SMTP account", idempotent=True),
    )
    async def delete_smtp_account_handler(
        account_id: Annotated[str, Field(description="SMTP account id (UUID)")],
    ) -> dict[str, Any]:
        """Delete an SMTP account."""
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                svc.remove_account(call.db, aid, call.user.id)
                call.db.commit()
            except svc.SmtpServiceError as exc:
                raise _refuse(call, "delete_smtp_account", exc, target_id=aid) from None
            audit(call, "delete_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="deleted")
            return {
                "id": str(aid),
                "status": "deleted",
            }
