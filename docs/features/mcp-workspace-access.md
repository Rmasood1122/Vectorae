# MCP Workspace Access

**Status:** shipped  
**Decision:** founder request 2026-11-30

## Problem

The Vectorae MCP connector always acted on the signed-in account's own data.
If that account is a member of another workspace (e.g. a manager helping an
SDR's campaign), there was no way to read that workspace's strategies, leads,
messages or sequences through the connector.

## Solution

Two changes:

### 1. `list_workplaces` tool

A new read tool (no arguments) that lists every workspace the signed-in
account belongs to, including their own personal workspace:

```
{
  "summary": "2 workspace(s) accessible.",
  "workplaces": [
    {"id": "<uuid>", "name": "Acme", "slug": "acme", "role": "owner",
     "is_personal": true},
    {"id": "<uuid>", "name": "Client Co", "slug": "client-co", "role": "manager",
     "is_personal": false}
  ]
}
```

### 2. `workspace_id` parameter on read tools

The following tools now accept an optional `workspace_id` parameter (a UUID
from `list_workplaces`):

| Tool | Parameter added |
|---|---|
| `list_strategies` | `workspace_id?` |
| `get_strategy` | `workspace_id?` |
| `get_pipeline_status` | `workspace_id?` |
| `list_leads` | `workspace_id?` |
| `list_messages` | `workspace_id?` |
| `list_sequences` | `workspace_id?` |

When `workspace_id` is supplied, `tool_call()` resolves the workspace via
`workspaces.resolve(db, actor, workspace_id)`, which:

- Verifies the signed-in account is a member of that workspace (raises 404
  if not).
- Returns the workspace's owner `User` object.
- Sets `call.user` to that owner, so all existing ownership filters
  (`Product.user_id`, `owned_strategy`, etc.) work transparently.
- Keeps `call.actor` as the signed-in account for audit purposes.

Omitting `workspace_id` (or passing `None`) behaves exactly as before —
`call.user == call.actor`.

## Security

- Membership check is enforced by `workspaces.resolve()`, which raises HTTP
  404 for a non-member. A non-member gets a `ToolError` with that detail.
- Write tools (`create_strategy`, `pause_campaign`, etc.) do NOT receive
  `workspace_id` and continue to act on the caller's own data only.
- Tenant isolation is preserved: `call.user` is always the workspace **owner**
  whose data is being queried, so all R-C4 ownership filters hold.

## Files changed

- `app/mcp/context.py` — `tool_call()` gains `workspace_id` param; `ToolCall`
  gains `actor` field
- `app/mcp/tools/campaigns.py` — `list_workplaces` tool added
- `app/mcp/tools/strategies.py` — `workspace_id` on `list_strategies`,
  `get_strategy`, `get_pipeline_status`
- `app/mcp/tools/leads.py` — `workspace_id` on `list_leads`
- `app/mcp/tools/messages.py` — `workspace_id` on `list_messages`
- `app/mcp/tools/sequence_ops.py` — `workspace_id` on `list_sequences`
- `tests/mcp/test_read_tools.py` — `list_workplaces` added to inventory
- `tests/mcp/test_workspace_tools.py` — new test file
- `.claude/skills/leadpilot-outbound/references/tools.md` — updated
- `plugins/leadpilot/skills/leadpilot-outbound/references/tools.md` — updated
