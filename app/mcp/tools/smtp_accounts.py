"""MCP connector tools for managing SMTP accounts and testing sends.

The user may connect up to 50 custom SMTP mailboxes per workspace to send mail
directly from their own infrastructure. These tools let them:

  list_smtp_accounts         every mailbox, paused and switched-off ones included
                             (never a removed one)
  add_smtp_account           connect a new account (encrypts password at rest)
  test_smtp_account          verify credentials by opening a live connection
  update_smtp_account_status pause/resume an account without deleting it
  delete_smtp_account        remove an account: the stored password is erased
                             and it cannot be resumed

Plain `def` handlers (app/mcp/context.py: sync DB work runs in a worker
thread; test_smtp_account also blocks on a socket). The four writes need
leadpilot:write and each call, done or refused, writes one audit row
`mcp.<tool>` (CONN-AUDIT) in the same commit as the change it records. The
password is never returned, logged or audited.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from app.mcp import scopes
from app.mcp.context import tool_call
from app.mcp.tools import iso, parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import custom_smtp_service as svc
from app.services.smtp_channel import SmtpChannel

WRITE_TOOLS = frozenset({"add_smtp_account", "test_smtp_account",
                         "update_smtp_account_status", "delete_smtp_account"})


TARGET = "smtp_account"


def _refusal(call, tool: str, exc: svc.SmtpServiceError, target_id, status: int):
    """Audit a service refusal; tool_call turns the result into a ToolError.
    A REMOVED mailbox is the same 409 `smtp_account_removed` the REST routes
    answer, whatever status the caller passed for "not found"."""
    if isinstance(exc, svc.SmtpAccountRemoved):
        error = HTTPException(status_code=409, detail=svc.removed_detail())
    else:
        error = HTTPException(status_code=status, detail=str(exc))
    return refused(call, tool, error, target_type=TARGET, target_id=target_id)


def _usable(call, account_id):
    """The caller's own mailbox, refused when it was removed."""
    return svc.ensure_usable(svc.get_account_or_404(call.db, account_id, call.user.id))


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
            "Lists the custom SMTP mailboxes the signed-in user has connected, "
            "INCLUDING paused and switched-off ones (is_active=false), which are "
            "not used for sending. Returns id, email, host, port, display name, "
            "daily limit, is_active, sends_today and created_at; never the "
            "password. A mailbox is switched off by update_smtp_account_status "
            "or automatically when its login is rejected; re-enable it with "
            "update_smtp_account_status. A mailbox removed with "
            "delete_smtp_account is NOT listed and cannot be re-enabled."),
        annotations=read_only("List SMTP accounts"),
    )
    def list_smtp_accounts() -> dict[str, Any]:
        with tool_call() as call:
            accounts = [_out(call.db, a) for a in svc.list_accounts(
                call.db, call.user.id, include_inactive=True)]
        active = sum(1 for a in accounts if a["is_active"])
        return {"summary": f"{len(accounts)} SMTP mailbox(es), {active} active.",
                "count": len(accounts), "active_count": active, "accounts": accounts}

    @server.tool(
        name="add_smtp_account",
        title="Add SMTP account",
        description=(
            "Connects a new custom SMTP mailbox for the signed-in user; active "
            "mailboxes are used for email sends before Gmail. The password is "
            "encrypted at rest and never returned. Does not test the "
            "credentials (call test_smtp_account) and sends nothing. Not "
            "idempotent: calling it twice creates two mailboxes. Refused at "
            f"{svc.MAX_ACCOUNTS} active mailboxes. Requires leadpilot:write scope."),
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

    @server.tool(
        name="test_smtp_account",
        title="Test SMTP account",
        description=(
            "Opens a live connection to one of the user's SMTP mailboxes and "
            "logs in with the stored credentials (up to 10 seconds). Sends no "
            "email and changes nothing on the mailbox. Returns ok=true, or a "
            "tool error when the connection or login fails. A removed mailbox "
            "is refused (smtp_account_removed) and never dialled. "
            "Requires leadpilot:write scope."),
        annotations=destructive("Test SMTP account", idempotent=True),
    )
    def test_smtp_account(
        account_id: Annotated[str, Field(description="SMTP account id from list_smtp_accounts")],
    ) -> dict[str, Any]:
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                account = _usable(call, aid)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "test_smtp_account", exc, aid, 404) from None
            ok = SmtpChannel(account).health_check()
            audit(call, "test_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="ok" if ok else "failed")
        if not ok:
            raise ToolError(
                "SMTP connection failed — check host, port, credentials and TLS setting")
        return {"summary": f"SMTP mailbox {aid} accepted the login.",
                "id": str(aid), "ok": True}

    @server.tool(
        name="update_smtp_account_status",
        title="Pause or resume SMTP account",
        description=(
            "Sets is_active on one of the user's SMTP mailboxes. false pauses it: "
            "it is no longer picked for sending and its row and credentials are "
            "kept. true resumes it, including a mailbox that was switched off "
            "automatically after a rejected login. A mailbox removed with "
            "delete_smtp_account is refused (smtp_account_removed): its "
            "password was erased, so add it again with add_smtp_account. Does "
            "not test the credentials. Requires leadpilot:write scope."),
        annotations=destructive("Pause or resume SMTP account", idempotent=True),
    )
    def update_smtp_account_status(
        account_id: Annotated[str, Field(description="SMTP account id from list_smtp_accounts")],
        is_active: Annotated[bool, Field(description="true to resume, false to pause")],
    ) -> dict[str, Any]:
        aid = parse_id(account_id, "account_id")
        status = "resumed" if is_active else "paused"
        with tool_call(scope=scopes.WRITE) as call:
            try:
                account = _usable(call, aid)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "update_smtp_account_status", exc, aid, 404) from None
            account.is_active = is_active
            call.db.flush()
            audit(call, "update_smtp_account_status", target_type=TARGET, target_id=aid,
                  outcome=status)
            out = _out(call.db, account)
        return {"summary": f"SMTP mailbox {aid} {status}.", "status": status, **out}

    @server.tool(
        name="delete_smtp_account",
        title="Remove SMTP account",
        description=(
            "REMOVES one of the user's SMTP mailboxes. Its stored password is "
            "ERASED, it stops being used for sending, it no longer appears in "
            "list_smtp_accounts, and update_smtp_account_status cannot bring it "
            "back: to use the mailbox again, add it with add_smtp_account as a "
            "new mailbox. Past sends from it stay counted and reported. To stop "
            "a mailbox sending while keeping it, use update_smtp_account_status "
            "with is_active=false instead. When the user has no active SMTP "
            "mailbox left, email sends from Gmail. Requires leadpilot:write scope."),
        annotations=destructive("Remove SMTP account", idempotent=True),
    )
    def delete_smtp_account(
        account_id: Annotated[str, Field(description="SMTP account id from list_smtp_accounts")],
    ) -> dict[str, Any]:
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                svc.remove_account(call.db, aid, call.user.id)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "delete_smtp_account", exc, aid, 404) from None
            audit(call, "delete_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="removed")
        return {"summary": (f"SMTP mailbox {aid} removed: its stored password was erased "
                            "and it cannot be switched back on."),
                "id": str(aid), "status": "removed", "is_active": False,
                "credentials_erased": True}
