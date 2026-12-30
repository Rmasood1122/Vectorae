# Change the daily limit of connected mailboxes (2026-12-30)

**Status:** built on `claude/mailbox-daily-limit`. No migration, no new route.

Founder request, 2026-12-30: "set limit of 10 on every mailbox". `PATCH /smtp-accounts/{id}` already accepted
`daily_limit`, but no screen and no connector tool ever sent it, so the limit chosen when a mailbox was added
was final.

- **Settings, Custom email accounts:** one field sets the limit of every sending mailbox. The changes are sent
  one after the other; if one fails, the message names the mailbox and says how many were changed.
- **Connector:** `set_smtp_daily_limit(daily_limit, account_id?, workspace_id?)`, write scope, one audit row.
  Without `account_id` it changes every mailbox of the workspace, paused ones too, never a removed one.
- 1 to 50, as on the route. The limit is a ceiling beside the sending ramp (`docs/features/sending-ramp.md`)
  and the lower number wins: a limit of 10 also stops the ramp at 10.
- No send-path code changed (R-L1).

## Limits

- The screen has no field for a single mailbox. The connector does it with `account_id`.
- `add_smtp_account` still accepts up to 500 for a new mailbox, against 50 everywhere else.

## Tests

`tests/mcp/test_daily_limit_tool.py`, `frontend/src/tests/mailboxDailyLimit.test.tsx`.
