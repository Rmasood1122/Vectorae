"""MCP connector tools for managing SMTP accounts and testing sends.

The user may connect up to 50 custom SMTP mailboxes per workspace to send mail
directly from their own infrastructure. These tools let them:

  list_smtp_accounts         every mailbox, paused and deactivated ones included
  add_smtp_account           connect a new account (encrypts password at rest)
  test_smtp_account          verify credentials by opening a live connection
  update_smtp_account_status pause/resume an account without deleting it
 claude/zealous-cerf-j6hxfg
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

  delete_smtp_account        deactivate an account (the row is kept)

Plain `def` handlers (app/mcp/context.py: sync DB work runs in a worker
thread; test_smtp_account also blocks on a socket). The four writes need
leadpilot:write and each call, done or refused, writes one audit row
`mcp.<tool>` (CONN-AUDIT) in the same commit as the change it records. The
password is never returned, logged or audited.
 master
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import HTTPException
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from app.mcp import scopes
 claude/zealous-cerf-j6hxfg
from app.mcp.context import ToolCall, tool_call
from app.mcp.tools import parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive

from app.mcp.context import tool_call
from app.mcp.tools import iso, parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive, refused
 master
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


TARGET = "smtp_account"


def _refusal(call, tool: str, exc: svc.SmtpServiceError, target_id, status: int):
    """Audit a service refusal; tool_call turns the result into a ToolError."""
    return refused(call, tool, HTTPException(status_code=status, detail=str(exc)),
                   target_type=TARGET, target_id=target_id)


def _out(db, a) -> dict[str, Any]:
    return {"id": str(a.id), "email_address": a.email_address,
            "display_name": a.display_name, "smtp_host": a.smtp_host,
            "smtp_port": a.smtp_port, "use_tls": a.use_tls,
            "daily_limit": a.daily_limit, "is_active": a.is_active,
            "sends_today": svc.sends_today(db, a.id), "created_at": iso(a.created_at)}


def register(server) -> None:

    @server.tool(
        name="list_smtp_accounts",
        title="List SMTP accounts",
        description=(
            "Lists every custom SMTP mailbox the signed-in user has connected, "
            "INCLUDING paused and deactivated ones (is_active=false), which are "
            "not used for sending. Returns id, email, host, port, display name, "
            "daily limit, is_active, sends_today and created_at; never the "
            "password. A mailbox is deactivated by delete_smtp_account, by "
            "update_smtp_account_status, or automatically when its login is "
            "rejected; re-enable it with update_smtp_account_status."),
        annotations=read_only("List SMTP accounts"),
    )
 claude/zealous-cerf-j6hxfg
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

    def list_smtp_accounts() -> dict[str, Any]:
        with tool_call() as call:
            accounts = [_out(call.db, a) for a in svc.list_accounts(
                call.db, call.user.id, include_inactive=True)]
        active = sum(1 for a in accounts if a["is_active"])
        return {"summary": f"{len(accounts)} SMTP mailbox(es), {active} active.",
                "count": len(accounts), "active_count": active, "accounts": accounts}
 master

    @server.tool(
        name="add_smtp_account",
        title="Add SMTP account",
        description=(
 claude/zealous-cerf-j6hxfg
            "Connect a new SMTP mailbox to this workspace. The password is "
            "encrypted at rest. Returns the account id if successful."
        ),

            "Connects a new custom SMTP mailbox for the signed-in user; active "
            "mailboxes are used for email sends before Gmail. The password is "
            "encrypted at rest and never returned. Does not test the "
            "credentials (call test_smtp_account) and sends nothing. Not "
            "idempotent: calling it twice creates two mailboxes. Refused at "
            f"{svc.MAX_ACCOUNTS} active mailboxes. Requires leadpilot:write scope."),
 master
        annotations=destructive("Add SMTP account", idempotent=False),
    )
    def add_smtp_account(
        email_address: Annotated[str, Field(description="Email address for this mailbox")],
        smtp_host: Annotated[str, Field(description="SMTP server hostname")],
        smtp_username: Annotated[str, Field(description="SMTP username (often the email address)")],
        smtp_password: Annotated[str, Field(description="SMTP password (encrypted before storage, never logged)")],
        smtp_port: Annotated[int, Field(ge=1, le=65535, description="587 for STARTTLS, 465 for SSL")] = 587,
        display_name: Annotated[str | None, Field(description="Friendly name for this account")] = None,
        use_tls: Annotated[bool, Field(description="true = STARTTLS (port 587); false = SSL (port 465)")] = True,
        daily_limit: Annotated[int, Field(ge=1, le=500, description="Max sends per day from this account")] = 25,
    ) -> dict[str, Any]:
 claude/zealous-cerf-j6hxfg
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

        with tool_call(scope=scopes.WRITE) as call:
            try:
                account = svc.add_account(
                    session=call.db, user_id=call.user.id, email_address=email_address,
                    smtp_host=smtp_host, smtp_port=smtp_port, smtp_username=smtp_username,
                    smtp_password=smtp_password, display_name=display_name,
                    use_tls=use_tls, daily_limit=daily_limit)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "add_smtp_account", exc, None, 400) from None
            audit(call, "add_smtp_account", target_type=TARGET, target_id=account.id,
                  outcome="added", detail=f"host={smtp_host}:{smtp_port}")
            out = _out(call.db, account)
        return {"summary": f"SMTP mailbox {out['id']} added; not yet tested.",
                "status": "added", **out}
 master

    @server.tool(
        name="test_smtp_account",
        title="Test SMTP account",
        description=(
 claude/zealous-cerf-j6hxfg
            "Verify SMTP credentials by opening a live connection. Tests TLS "
            "if configured. Returns success or error details."
        ),

            "Opens a live connection to one of the user's SMTP mailboxes and "
            "logs in with the stored credentials (up to 10 seconds). Sends no "
            "email and changes nothing on the mailbox. Returns ok=true, or a "
            "tool error when the connection or login fails. "
            "Requires leadpilot:write scope."),
 master
        annotations=destructive("Test SMTP account", idempotent=True),
    )
    def test_smtp_account(
        account_id: Annotated[str, Field(description="SMTP account id from list_smtp_accounts")],
    ) -> dict[str, Any]:
 claude/zealous-cerf-j6hxfg
        """Test an SMTP account's credentials."""

 master
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                account = svc.get_account_or_404(call.db, aid, call.user.id)
            except svc.SmtpServiceError as exc:
 claude/zealous-cerf-j6hxfg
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

                raise _refusal(call, "test_smtp_account", exc, aid, 404) from None
            ok = SmtpChannel(account).health_check()
            audit(call, "test_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="ok" if ok else "failed")
        if not ok:
            raise ToolError(
                "SMTP connection failed — check host, port, credentials and TLS setting")
        return {"summary": f"SMTP mailbox {aid} accepted the login.",
                "id": str(aid), "ok": True}
 master

    @server.tool(
        name="update_smtp_account_status",
        title="Pause or resume SMTP account",
        description=(
 claude/zealous-cerf-j6hxfg
            "Pause an SMTP account temporarily (is_active=false) without deleting it, "
            "or resume a paused account. The account remains in the workspace."
        ),
            "Sets is_active on one of the user's SMTP mailboxes. false pauses it: "
            "it is no longer picked for sending and its row and credentials are "
            "kept. true resumes it, including a mailbox that was deactivated by "
            "delete_smtp_account or automatically after a rejected login. Does "
            "not test the credentials. Requires leadpilot:write scope."),
 master
        annotations=destructive("Pause or resume SMTP account", idempotent=True),
    )
    def update_smtp_account_status(
        account_id: Annotated[str, Field(description="SMTP account id from list_smtp_accounts")],
        is_active: Annotated[bool, Field(description="true to resume, false to pause")],
    ) -> dict[str, Any]:
 claude/zealous-cerf-j6hxfg
        """Pause or resume an SMTP account."""
        aid = parse_id(account_id, "account_id")

        aid = parse_id(account_id, "account_id")
        status = "resumed" if is_active else "paused"
 master
        with tool_call(scope=scopes.WRITE) as call:
            try:
                account = svc.get_account_or_404(call.db, aid, call.user.id)
            except svc.SmtpServiceError as exc:
 claude/zealous-cerf-j6hxfg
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

                raise _refusal(call, "update_smtp_account_status", exc, aid, 404) from None
            account.is_active = is_active
            call.db.flush()
            audit(call, "update_smtp_account_status", target_type=TARGET, target_id=aid,
                  outcome=status)
            out = _out(call.db, account)
        return {"summary": f"SMTP mailbox {aid} {status}.", "status": status, **out}

    @server.tool(
        name="delete_smtp_account",
        title="Deactivate SMTP account",
        description=(
            "Deactivates one of the user's SMTP mailboxes (sets is_active=false) "
            "-- the same effect as update_smtp_account_status with "
            "is_active=false. The row and its stored credentials are KEPT, "
            "nothing is erased, and it still appears in list_smtp_accounts; "
            "update_smtp_account_status with is_active=true brings it back. "
            "When the user has no active SMTP mailbox left, email sends from "
            "Gmail. Requires leadpilot:write scope."),
        annotations=destructive("Deactivate SMTP account", idempotent=True),
 master
    )
    def delete_smtp_account(
        account_id: Annotated[str, Field(description="SMTP account id from list_smtp_accounts")],
    ) -> dict[str, Any]:
 claude/zealous-cerf-j6hxfg
        """Delete an SMTP account."""

 master
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                svc.remove_account(call.db, aid, call.user.id)
 claude/zealous-cerf-j6hxfg
                call.db.commit()
            except svc.SmtpServiceError as exc:
                raise _refuse(call, "delete_smtp_account", exc, target_id=aid) from None
            audit(call, "delete_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="deleted")
            return {
                "id": str(aid),
                "status": "deleted",
            }

            except svc.SmtpServiceError as exc:
                raise _refusal(call, "delete_smtp_account", exc, aid, 404) from None
            audit(call, "delete_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="deactivated")
        return {"summary": f"SMTP mailbox {aid} deactivated; its row is kept.",
                "id": str(aid), "status": "deactivated", "is_active": False}
 master
