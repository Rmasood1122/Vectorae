# Mailbox connector tools name their workspace

Spec for `workspace_id` on the six mailbox tools in `app/mcp/tools/smtp_accounts.py` (R-C6).

## The defect

A mailbox belongs to a workspace through its owner: `custom_smtp_accounts.user_id` is the
workspace owner's id. The web app sends the selected workspace as `X-Workspace-Id`, so it
reads and writes the right owner's rows. The six connector tools opened `tool_call()` with
no workspace, so `call.user` was always the person the connector token was issued to, and
every mailbox went to that person's PERSONAL workspace. The selector in a browser is not
visible to the connector and never was. No response named the workspace.

Reported 2026-12-28: a member of two workspaces added the same five mailboxes twice,
switching the browser in between. All ten landed in the personal workspace.

## Behaviour

| Case | Result |
|---|---|
| `workspace_id` given, caller is a member | acts on that workspace |
| `workspace_id` given, caller is not a member | "workspace not found", like an id that does not exist (R-C4) |
| omitted on `add_smtp_account`, caller has 2+ workspaces | refused, nothing added; the message lists each id, name and role |
| omitted in any other case | the caller's personal workspace, `workspace_defaulted: true`, and the summary says so |
| `account_id` from another workspace | "SMTP account not found in '<workspace>'", nothing touched |

- Only adding is refused, because it is the one call that can put a mailbox in the wrong
  place. The other tools take an `account_id`, which is looked up inside one workspace.
- Every response carries `workspace_id`, `workspace_name` and `workspace_defaulted`; every
  mailbox in a list carries `workspace_id` and `workspace_name`.
- Roles are the web app's: a viewer may only list; an sdr may add, test, rename and pause but
  not delete (`tool_call(rbac_method="DELETE")`).
- Audit rows name the member who acted as `user_id` and the workspace owner as
  `owner_user_id`, in the `mcp.*` rows and in `smtp_account.added` / `.removed`.
- No schema change, no send-path change (R-L1), no REST change.

## Finding a misplaced mailbox

Call `list_smtp_accounts` once per workspace from `list_workplaces`. To correct one, add it to
the right workspace, then delete it from the wrong one. There is no move: the password cannot
be read back, and past messages name the mailbox by id.

## Not done

- No duplicate check: the same address can still be added twice, each row with its own daily
  limit, so a duplicated address can send more than either limit.
- `test_smtp_account` has no rate limit; the REST route has one.
- Other connector tools still act on the personal workspace without saying so.

Tests: `tests/mcp/test_smtp_tools_workspace.py` (17). Not sealed (GAP-GATE-06).
