# Cross-Workspace Write Tools

**Last verified: 2026-12-01** against commit `HEAD`.

## Overview

Two new MCP write tools enable **seamless cross-workspace campaign management** from a single session:

1. **`enroll_leads_in_sequence_cross_workspace`** — Enroll verified leads from any workspace into a sequence (from any workspace)
2. **`activate_sequence_in_workspace`** — Activate/approve a sequence in any workspace

These tools allow you to operate on leads and sequences across multiple workspaces without logging out and back in.

## Use Cases

### Multi-Team Campaign Launch
- Create a sequence in one workspace
- Enroll leads from another workspace
- Activate the sequence to start sending immediately

### Manager Access Control
- Managers can enroll leads from their own workspace into sequences
- Managers can activate sequences to trigger outbound campaigns
- All operations are tenant-isolated and audit-logged

## Tool Details

### `enroll_leads_in_sequence_cross_workspace`

**Requires:** `leadpilot:write` scope

**Arguments:**
- `sequence_id` (required): UUID of the sequence to enroll into (from `list_sequences`)
- `workspace_id` (required): Workspace ID from `list_workplaces`

**Returns:**
- `sequence_id`: The sequence UUID
- `workspace_id`: The workspace ID
- `enrolled`: Number of leads enrolled (0 if all already enrolled)
- `summary`: Human-readable status

**Behavior:**
- Idempotent: re-running does not duplicate enrollments
- Only enrolls leads with `verified` status
- Schedules first-step messages immediately
- Recorded in `security_audit_events` as `mcp.enroll_leads_in_sequence_cross_workspace`

**Example:**
```
enroll_leads_in_sequence_cross_workspace(
  sequence_id="ba507242-a341-4b50-9ef2-f8e63c10de69",
  workspace_id="3d73bd7a-3fed-4f64-a29d-530665c9aefb"
)
→ {
    "summary": "Enrolled 161 lead(s) in sequence ba507242-...",
    "sequence_id": "ba507242-a341-4b50-9ef2-f8e63c10de69",
    "workspace_id": "3d73bd7a-3fed-4f64-a29d-530665c9aefb",
    "enrolled": 161
  }
```

---

### `activate_sequence_in_workspace`

**Requires:** `leadpilot:write` scope

**Arguments:**
- `sequence_id` (required): UUID of the sequence to activate
- `workspace_id` (required): Workspace ID from `list_workplaces`

**Returns:**
- `sequence_id`: The sequence UUID
- `workspace_id`: The workspace ID
- `status`: "active" on success
- `previous_status`: The status before activation (draft, pending_approval)
- `summary`: Human-readable status

**Behavior:**
- Transitions DRAFT → ACTIVE
- Transitions PENDING_APPROVAL → ACTIVE
- Already-ACTIVE sequences return immediately with no change
- **Causes sends**: First-step messages are queued for dispatch on the next send cycle
- Recorded in `security_audit_events` as `mcp.activate_sequence_in_workspace`

**Example:**
```
activate_sequence_in_workspace(
  sequence_id="ba507242-a341-4b50-9ef2-f8e63c10de69",
  workspace_id="3d73bd7a-3fed-4f64-a29d-530665c9aefb"
)
→ {
    "summary": "Sequence 'TopLine Multi-Workspace Campaign' activated and ready to send.",
    "sequence_id": "ba507242-a341-4b50-9ef2-f8e63c10de69",
    "workspace_id": "3d73bd7a-3fed-4f64-a29d-530665c9aefb",
    "status": "active",
    "previous_status": "draft"
  }
```

---

## Workflow Example: Launch a Multi-Workspace Campaign

1. **List workspaces** to find your manager workspace:
   ```
   list_workplaces()
   → manager_ws_id = "3d73bd7a-3fed-4f64-a29d-530665c9aefb" (email's workspace)
   ```

2. **Create a sequence** in the owner workspace (or use an existing one):
   ```
   create_sequence(
     strategy_id="39b9afb0-f636-49b7-b9a9-6a2c635cd790",  # owner ws
     name="Multi-Workspace Campaign",
     steps=[...],
     channel="email"
   )
   → sequence_id = "ba507242-a341-4b50-9ef2-f8e63c10de69"
   ```

3. **Enroll leads** from the manager workspace into the sequence:
   ```
   enroll_leads_in_sequence_cross_workspace(
     sequence_id="ba507242-a341-4b50-9ef2-f8e63c10de69",
     workspace_id="3d73bd7a-3fed-4f64-a29d-530665c9aefb"  # manager ws
   )
   → enrolled 161 leads
   ```

4. **Activate the sequence** to trigger sends:
   ```
   activate_sequence_in_workspace(
     sequence_id="ba507242-a341-4b50-9ef2-f8e63c10de69",
     workspace_id="3d73bd7a-3fed-4f64-a29d-530665c9aefb"
   )
   → status: active, messages queued for dispatch
   ```

5. **Monitor sends** using read tools:
   ```
   list_messages_in_workspace(
     strategy_id="3d73bd7a-...",
     workspace_id="3d73bd7a-3fed-4f64-a29d-530665c9aefb",
     status="sent"
   )
   → 161 messages sent
   ```

---

## Security & Audit

- **Tenant isolation**: Every sequence and lead is verified against the caller's ownership
- **Scope enforcement**: Both tools require `leadpilot:write` scope
- **Audit trail**: Every call is logged to `security_audit_events` with:
  - `action`: `mcp.enroll_...` or `mcp.activate_...`
  - `target_type`: `"sequence"`
  - `target_id`: The sequence UUID
  - `outcome`: `"enrolled"` / `"activated"`
  - `details`: Count, workspace ID, status transition

---

## Errors

| Error | Meaning | Solution |
|-------|---------|----------|
| `sequence not found` | Sequence ID is invalid or not owned by user | Check `list_sequences` for correct ID |
| `cannot_activate` | Sequence is not in DRAFT or PENDING_APPROVAL | Use `list_sequences` to check status |
| `needs the 'leadpilot:write' permission` | OAuth token lacks write scope | Reconnect and approve write permission |
| `ToolError: ...` | Business logic refusal (e.g., plan limit) | Check the error message; same as web app |

---

## Related Tools

**Read tools (no confirmation):**
- `list_workplaces` — Find workspace IDs
- `list_sequences_in_workspace` — See sequences in any workspace
- `get_leads_in_workspace` — See leads in any workspace
- `list_messages_in_workspace` — See messages in any workspace
- `workspace_summary` — Quick health check per workspace

**Write tools:**
- `create_sequence` — Create sequence (can then use cross-workspace tools)
- `enroll_leads_in_sequence` — Enroll within one workspace (simpler, same-workspace)
- `approve_sequence` — Approve within one workspace (simpler, same-workspace)

---

## Implementation (PR #358)

**Commit:** See `app/mcp/tools/workspace_operations.py`  
**Tests:** `tests/mcp/test_workspace_operations.py` (pending)  
**Documentation:** This file + tool references in `.claude/skills/leadpilot-outbound/`
