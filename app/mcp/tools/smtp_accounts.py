"""MCP connector tools for managing SMTP accounts and testing sends.

The user may connect up to 50 custom SMTP mailboxes per workspace to send mail
directly from their own infrastructure. A mailbox belongs to exactly one
workspace (its owner's `user_id`). Every tool takes `workspace_id` from
list_workplaces and names the workspace it acted on; the workspace selected in
a browser is never read (docs/features/smtp-tools-workspace.md).

Without `workspace_id` a tool acts on the caller's PERSONAL workspace and says
so. `add_smtp_account` is stricter: when the caller has more than one workspace
it refuses and lists them, because that is the one call that would otherwise
put a mailbox in the wrong place.

  list_smtp_accounts         every mailbox, paused and switched-off ones included
                             (never a removed one)
  add_smtp_account           connect a new account (encrypts password at rest)
  test_smtp_account          verify credentials by opening a live connection
  update_smtp_account_status pause/resume an account without deleting it
  set_smtp_display_name      set the name a recipient sees, after the mailbox
                             exists
  set_smtp_daily_limit       change the daily limit of one mailbox, or of all
  delete_smtp_account        remove an account: the stored password is erased
                             and it cannot be resumed

Plain `def` handlers (app/mcp/context.py: sync DB work runs in a worker
thread; test_smtp_account also blocks on a socket). The six writes need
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
from app.services import workspaces
from app.services.smtp_channel import SmtpChannel

WRITE_TOOLS = frozenset({"add_smtp_account", "test_smtp_account",
                         "update_smtp_account_status", "delete_smtp_account",
                         "set_smtp_display_name", "set_smtp_daily_limit"})

#: Matches the REST schema's own bound (app/api/smtp_accounts.py,
#: SmtpAccountPatch.display_name), so the two surfaces cannot disagree about
#: what fits. A display name is not a secret, so a Field constraint that
#: echoes the rejected value in a 422 is harmless here -- unlike a password,
#: where it printed the secret (M-101).
DISPLAY_NAME_MAX_CHARS = 200

#: The bound of SmtpAccountPatch.daily_limit (app/api/smtp_accounts.py).
DAILY_LIMIT_MAX = 50


TARGET = "smtp_account"

WorkspaceId = Annotated[str | None, Field(
    description="Workspace id from list_workplaces: the workspace the mailbox "
                "belongs to. Omitted = your personal workspace, named in the "
                "response. Never the workspace selected in a browser.")]


def _workspace(call) -> dict[str, Any]:
    """The workspace this call acts on, as every response reports it."""
    ws = call.workspace or workspaces.personal_workspace(call.db, call.user)
    return {"workspace_id": str(ws.id), "workspace_name": ws.name}


def _where(call) -> dict[str, Any]:
    """`_workspace` plus whether it was chosen by default."""
    return {**_workspace(call), "workspace_defaulted": call.workspace is None}


def _in(where: dict[str, Any]) -> str:
    """" in <name>", for a summary line."""
    note = (" (your personal workspace, used because no workspace_id was given)"
            if where.get("workspace_defaulted") else "")
    return f" in {where['workspace_name']!r}{note}"


def _require_unambiguous(call) -> None:
    """A new mailbox needs a named workspace when there is a choice."""
    if call.workspace is not None:
        return
    mine = workspaces.memberships(call.db, call.user)
    if len(mine) > 1:
        options = "; ".join(f"{w['id']} = {w['name']!r} ({w['role']})" for w in mine)
        raise refused(call, "add_smtp_account", HTTPException(status_code=422, detail=(
            "You belong to more than one workspace, so workspace_id is required to "
            f"add a mailbox. Nothing was added. Workspaces: {options}")),
            target_type=TARGET, target_id=None)


def _refusal(call, tool: str, exc: svc.SmtpServiceError, target_id, status: int):
    """Audit a service refusal; tool_call turns the result into a ToolError.
    A REMOVED mailbox is the same 409 `smtp_account_removed` the REST routes
    answer, whatever status the caller passed for "not found"."""
    if isinstance(exc, svc.SmtpAccountRemoved):
        error = HTTPException(status_code=409, detail=svc.removed_detail())
    elif status == 404:
        error = HTTPException(status_code=404, detail=(
            f"{exc}{_in(_where(call))}. Pass the workspace_id the mailbox belongs "
            "to; list_workplaces lists yours."))
    else:
        error = HTTPException(status_code=status, detail=str(exc))
    return refused(call, tool, error, target_type=TARGET, target_id=target_id)


def _usable(call, account_id):
    """The caller's own mailbox, refused when it was removed."""
    return svc.ensure_usable(svc.get_account_or_404(call.db, account_id, call.user.id))


def _out(call, a, where: dict[str, Any]) -> dict[str, Any]:
    return {"workspace_id": where["workspace_id"],
            "workspace_name": where["workspace_name"], "id": str(a.id), "email_address": a.email_address,
            "display_name": a.display_name, "smtp_host": a.smtp_host,
            "smtp_port": a.smtp_port, "use_tls": a.use_tls,
            "daily_limit": a.daily_limit, "is_active": a.is_active,
            "sends_today": svc.sends_today(call.db, a.id), "created_at": iso(a.created_at)}


def register(server) -> None:

    @server.tool(
        name="list_smtp_accounts",
        title="List SMTP accounts",
        description=(
            "Lists the custom SMTP mailboxes of ONE workspace, "
            "INCLUDING paused and switched-off ones (is_active=false), which are "
            "not used for sending. Without workspace_id it lists your personal "
            "workspace only and says so; call it once per workspace from "
            "list_workplaces to see them all. Returns workspace_id, "
            "workspace_name, id, email, host, port, display name, "
            "daily limit, is_active, sends_today and created_at; never the "
            "password. A mailbox is switched off by update_smtp_account_status "
            "or automatically when its login is rejected; re-enable it with "
            "update_smtp_account_status. A mailbox removed with "
            "delete_smtp_account is NOT listed and cannot be re-enabled."),
        annotations=read_only("List SMTP accounts"),
    )
    def list_smtp_accounts(workspace_id: WorkspaceId = None) -> dict[str, Any]:
        with tool_call(workspace_id=workspace_id) as call:
            where = _where(call)
            accounts = [_out(call, a, where) for a in svc.list_accounts(
                call.db, call.user.id, include_inactive=True)]
        active = sum(1 for a in accounts if a["is_active"])
        return {"summary": f"{len(accounts)} SMTP mailbox(es), {active} active"
                           f"{_in(where)}.",
                **where,
                "count": len(accounts), "active_count": active, "accounts": accounts}

    @server.tool(
        name="add_smtp_account",
        title="Add SMTP account",
        description=(
            "Connects a new custom SMTP mailbox to one workspace; active "
            "mailboxes are used for email sends before Gmail. The password is "
            "encrypted at rest and never returned. Does not test the "
            "credentials (call test_smtp_account) and sends nothing. Not "
            "idempotent: calling it twice creates two mailboxes. workspace_id "
            "is required when you belong to more than one workspace (the "
            "refusal lists them). Refused at "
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
        workspace_id: WorkspaceId = None,
    ) -> dict[str, Any]:
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id) as call:
            _require_unambiguous(call)
            where = _where(call)
            try:
                account = svc.add_account(
                    session=call.db, user_id=call.user.id, email_address=email_address,
                    smtp_host=smtp_host, smtp_port=smtp_port, smtp_username=smtp_username,
                    smtp_password=smtp_password, display_name=display_name,
                    use_tls=use_tls, daily_limit=daily_limit,
                    actor_id=(call.actor or call.user).id)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "add_smtp_account", exc, None, 400) from None
            audit(call, "add_smtp_account", target_type=TARGET, target_id=account.id,
                  outcome="added", detail=f"host={smtp_host}:{smtp_port}")
            out = _out(call, account, where)
        return {"summary": f"SMTP mailbox {out['id']} added{_in(where)}; not yet tested.",
                "status": "added", **where, **out}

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
        workspace_id: WorkspaceId = None,
    ) -> dict[str, Any]:
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id) as call:
            where = _where(call)
            try:
                account = _usable(call, aid)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "test_smtp_account", exc, aid, 404) from None
            channel = SmtpChannel(account)
            ok = channel.health_check()
            audit(call, "test_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="ok" if ok else "failed")
        if not ok:
            raise ToolError(
                "SMTP connection failed — " + (
                    channel.login_problem or "check host, port, credentials and TLS setting"))
        return {"summary": f"SMTP mailbox {aid} accepted the login{_in(where)}.",
                **where, "id": str(aid), "ok": True}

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
        workspace_id: WorkspaceId = None,
    ) -> dict[str, Any]:
        aid = parse_id(account_id, "account_id")
        status = "resumed" if is_active else "paused"
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id) as call:
            where = _where(call)
            try:
                account = _usable(call, aid)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "update_smtp_account_status", exc, aid, 404) from None
            account.is_active = is_active
            call.db.flush()
            audit(call, "update_smtp_account_status", target_type=TARGET, target_id=aid,
                  outcome=status)
            out = _out(call, account, where)
        return {"summary": f"SMTP mailbox {aid} {status}{_in(where)}.",
                "status": status, **where, **out}

    @server.tool(
        name="set_smtp_display_name",
        title="Set SMTP mailbox display name",
        description=(
            "Sets the display name on one of the user's SMTP mailboxes -- the "
            "name a recipient sees beside the address, and the name the copy "
            "generator is told to sign as. Give the name explicitly: this tool "
            "derives nothing from the address, because a name guessed from "
            "`info@` or a shared mailbox would be wrong and would then be used "
            "on every email it sends. Surrounding spaces are dropped and a "
            "blank name is refused. A mailbox removed with delete_smtp_account "
            "is refused (smtp_account_removed). Changes nothing else and sends "
            "nothing. Requires leadpilot:write scope."),
        annotations=destructive("Set SMTP mailbox display name", idempotent=True),
    )
    def set_smtp_display_name(
        account_id: Annotated[str, Field(description="SMTP account id from list_smtp_accounts")],
        display_name: Annotated[str, Field(
            min_length=1, max_length=DISPLAY_NAME_MAX_CHARS,
            description="The name a recipient sees, e.g. 'Carla Duggan'")],
        workspace_id: WorkspaceId = None,
    ) -> dict[str, Any]:
        aid = parse_id(account_id, "account_id")
        name = " ".join(display_name.split())
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id) as call:
            where = _where(call)
            if not name:
                # Blank is what the defect LOOKS like: every mailbox on the
                # live account held null or "". Storing it again would be a
                # no-op that reads as success.
                raise _refusal(
                    call, "set_smtp_display_name",
                    svc.SmtpServiceError("display_name must not be blank"),
                    aid, 422)
            try:
                account = _usable(call, aid)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "set_smtp_display_name", exc, aid, 404) from None
            account.display_name = name
            call.db.flush()
            # The row says WHICH mailbox was renamed, never to what: a
            # display name is a person's name (R-S5).
            audit(call, "set_smtp_display_name", target_type=TARGET, target_id=aid,
                  outcome="renamed")
            out = _out(call, account, where)
        return {"summary": f"SMTP mailbox {aid} renamed{_in(where)}.", **where, **out}

    @server.tool(
        name="set_smtp_daily_limit",
        title="Set SMTP mailbox daily limit",
        description=(
            "Sets the most emails a day for one connected SMTP mailbox, or for "
            "EVERY mailbox of the workspace (paused ones too) when account_id is "
            "left out. It is a ceiling: a new mailbox also follows the sending "
            "ramp (10, then 15, then 20 a day), and the lower number wins, so a "
            "limit of 10 also stops the ramp at 10. Applies from the next send. "
            "Sends nothing. A removed mailbox is refused (smtp_account_removed). "
            "Requires leadpilot:write scope."),
        annotations=destructive("Set SMTP mailbox daily limit", idempotent=True),
    )
    def set_smtp_daily_limit(
        daily_limit: Annotated[int, Field(
            ge=1, le=DAILY_LIMIT_MAX, description="Most emails a day from each mailbox")],
        account_id: Annotated[str | None, Field(
            description="SMTP account id from list_smtp_accounts. Omitted = every "
                        "mailbox of the workspace")] = None,
        workspace_id: WorkspaceId = None,
    ) -> dict[str, Any]:
        aid = parse_id(account_id, "account_id") if account_id else None
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id) as call:
            where = _where(call)
            try:
                accounts = ([_usable(call, aid)] if aid else svc.list_accounts(
                    call.db, call.user.id, include_inactive=True))
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "set_smtp_daily_limit", exc, aid, 404) from None
            changed = [a for a in accounts if a.daily_limit != daily_limit]
            for account in changed:
                account.daily_limit = daily_limit
            call.db.flush()
            audit(call, "set_smtp_daily_limit", target_type=TARGET, target_id=aid,
                  outcome="limited",
                  detail=f"daily_limit={daily_limit} changed={len(changed)}")
            out = [{"id": str(a.id), "email_address": a.email_address,
                    "daily_limit": a.daily_limit} for a in accounts]
        return {"summary": f"{len(out)} SMTP mailbox(es) limited to {daily_limit} emails a "
                           f"day{_in(where)}; {len(changed)} changed.",
                **where, "changed": len(changed), "accounts": out}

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
        workspace_id: WorkspaceId = None,
    ) -> dict[str, Any]:
        aid = parse_id(account_id, "account_id")
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id,
                       rbac_method="DELETE") as call:
            where = _where(call)
            try:
                svc.remove_account(call.db, aid, call.user.id,
                                   removed_by=(call.actor or call.user).id)
            except svc.SmtpServiceError as exc:
                raise _refusal(call, "delete_smtp_account", exc, aid, 404) from None
            audit(call, "delete_smtp_account", target_type=TARGET, target_id=aid,
                  outcome="removed")
        return {"summary": (f"SMTP mailbox {aid} removed{_in(where)}: its stored "
                            "password was erased and it cannot be switched back on."),
                **where, "id": str(aid), "status": "removed", "is_active": False,
                "credentials_erased": True}
