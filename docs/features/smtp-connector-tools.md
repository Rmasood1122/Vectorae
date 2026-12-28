# SMTP account connector tools

> Which workspace each tool acts on: `docs/features/smtp-tools-workspace.md`.

Spec for the five MCP tools in `app/mcp/tools/smtp_accounts.py` (R-C6). They let a
signed-in user manage their own custom SMTP mailboxes from the connector — the
mailboxes that M-70 makes the **first choice** for every email send, so a workspace
whose SMTP pool is misconfigured cannot send at all.

| Tool | Scope | Effect |
|---|---|---|
| `list_smtp_accounts` | `leadpilot:read` | Active mailboxes with host, port, TLS, daily limit and `sends_today`. Never the password or its ciphertext. |
| `add_smtp_account` | `leadpilot:write` | `custom_smtp_service.add_account` — password encrypted at rest; refuses past `MAX_ACCOUNTS`. |
| `test_smtp_account` | `leadpilot:write` | Opens one live connection (`SmtpChannel.health_check`). |
| `update_smtp_account_status` | `leadpilot:write` | Pause (`is_active=false`) or resume. |
| `delete_smtp_account` | `leadpilot:write` | **Soft** delete: `is_active=false`, the row stays. |

## What must hold

1. **The tool body runs.** `tool_call()` yields a `ToolCall` whose fields are exactly
   `(db, user, token)`; there is no `.call`. All five tools reached for `ctx.call.user`
   and raised `AttributeError: 'ToolCall' object has no attribute 'call'` on every
   call. The only test that touched the module called `list_smtp_accounts` on a
   **suspended** account, which refuses inside `tool_call` before the body runs
   (`tests/mcp/test_read_tools.py`), so nothing covered any body.
2. **Audit calls match the helper.** `campaigns.audit(call, tool, *, target_type,
   target_id, outcome, detail)` and `campaigns.refused(call, tool, exc, *, …)` are
   keyword-only after the first two arguments, and `audit` prefixes the action with
   `mcp.` itself. Every site here passed `(db, user_id, "mcp.<tool>", {...})`
   positionally, so the row would have been `mcp.mcp.<tool>` even if it had been
   reachable. Rows are now `action="mcp.<tool>"`, `target_type="smtp_account"`,
   `target_id=<account id>`, `outcome` one of
   `added | success | failed | paused | resumed | deleted | refused`.
   `refused()` is **not** usable here: it reads `exc.status_code`, and this service
   raises `svc.SmtpServiceError`. `_refuse()` writes the same row for it.
3. **Write scope in both places.** A write tool needs `tool_call(scope=scopes.WRITE)`
   *and* its module in `server.py`'s `all_write_tools` union — the union is what
   builds the HTTP `ScopeChallenge`. `smtp_accounts.WRITE_TOOLS` was absent from it
   and no tool passed a scope, so a read-scoped token could add, test, pause and
   delete mailboxes. Same omission as `messages.WRITE_TOOLS` (GAP-OUT-08).
4. **Tenant isolation (R-C4).** Every path goes through `svc.list_accounts` /
   `svc.get_account_or_404` / `svc.remove_account`, all filtered on `user_id`.
   Another account's id reads as "SMTP account not found" and nothing changes.
5. **No credential leaves the service layer.** The list payload has no password
   field, and the audit detail carries `host:port` only.

## Deliberately not changed

- `delete_smtp_account`'s description still says "Permanently remove … Cannot be
  undone" next to "soft-deleted". The connector skill reference
  (`.claude/skills/leadpilot-outbound/references/tools.md` and its filecmp-compared
  copy under `plugins/leadpilot/`) repeats the first half. The wording belongs in one
  change with those files, which another agent owns (R-C1).
- `test_smtp_account` is not rate-limited. It opens an outbound socket per call, so
  it is a (cheap) resource a connector token can spend without limit;
  `campaigns._metered_ai` is the pattern if that is wanted.
- Nothing re-enables a mailbox that the send path deactivated on a rejected login
  (M-71); `update_smtp_account_status(is_active=true)` is now that control from the
  connector, but no code calls it automatically.

Tests: `tests/mcp/test_smtp_account_tools.py` (20 cases, offline — `health_check` is
stubbed, no socket is opened, R-G6/R-S6).
