# Workspace-Aware MCP Tools

## Overview

New MCP tools have been added to allow cross-workspace operations from a single session. These tools explicitly accept `workspace_id` parameter, enabling seamless management of multiple workspaces (e.g., owner workspace + manager workspaces).

## New Tools

### 1. `run_outbound_in_workspace`
**Runs the pipeline for one strategy in any workspace** (write tool: needs `leadpilot:write`)

```
Parameters:
- strategy_id (required): Strategy UUID
- workspace_id (required): Target workspace ID from list_workplaces

Returns:
- The same result as run_outbound (docs/features/run-pipeline.md): ok, summary,
  nothing_happened, sourcing, enrollment, autopilot, messages_dispatched_now
- workspace_id
```

**Use Case**: Trigger a campaign from email's workspace without switching accounts.

### 2. `list_sequences_in_workspace`
**Lists sequences in any workspace**

```
Parameters:
- strategy_id (required): Strategy UUID
- workspace_id (required): Target workspace ID
- limit (1-50, default 20)
- offset (default 0)

Returns:
- Sequence ID, name, channel, status (draft/active/completed)
- Enrollment count, step count
- Creation date
```

**Use Case**: View all sequences across workspaces in one place.

### 3. `get_leads_in_workspace`
**Lists leads from a strategy in any workspace**

```
Parameters:
- strategy_id (required): Strategy UUID
- workspace_id (required): Target workspace ID
- status (optional): Filter by status (verified, flagged, dropped, enriched)
- limit (1-50, default 20)
- offset (default 0)

Returns:
- Lead name, company, email
- Status (verified/flagged/dropped/enriched)
- AI booking likelihood
```

**Use Case**: Check lead pool size and quality in email's workspace.

### 4. `list_messages_in_workspace`
**Lists messages from a strategy in any workspace**

```
Parameters:
- strategy_id (required): Strategy UUID
- workspace_id (required): Target workspace ID
- status (optional): Filter by status (sent, scheduled, awaiting_review, failed)
- limit (1-50, default 20)
- offset (default 0)

Returns:
- Message ID, lead ID, sequence ID
- Status (sent/scheduled/awaiting_review/failed)
- Scheduled date, sent date
- Channel (email/whatsapp/linkedin)
```

**Use Case**: Track sent/pending messages across workspaces.

### 5. `workspace_summary`
**Get summary stats for any workspace**

```
Parameters:
- workspace_id (required): Target workspace ID

Returns:
- Strategies count
- Total leads
- Messages by status (sent/scheduled/awaiting_review)
```

**Use Case**: Quick health check of a workspace.

## Usage Example

### Send 30+ mails from multiple workspaces

```
1. list_workplaces → get workspace IDs
   - carla's workspace: xxx-xxx-xxx
   - email's workspace: yyy-yyy-yyy

2. run_outbound_in_workspace
   - strategy_id: carla's strategy
   - workspace_id: xxx-xxx-xxx
   → Dispatches 21 messages

3. run_outbound_in_workspace
   - strategy_id: email's strategy
   - workspace_id: yyy-yyy-yyy
   → Dispatches 10+ messages (once sequences are activated)

4. workspace_summary
   - workspace_id: xxx-xxx-xxx
   → Shows 42 sent, 15 scheduled

5. workspace_summary
   - workspace_id: yyy-yyy-yyy
   → Shows 10+ sent
```

## Technical Implementation

### How It Works

1. **Explicit workspace context**: Each tool accepts `workspace_id` parameter
2. **Tool context wrapper**: Uses `tool_call(workspace_id=workspace_id)` from `app/mcp/context.py`
3. **Multi-tenant safety**: Tenant filtering applied via `call.user` to ensure isolation
4. **Backward compatible**: Existing tools still work with omitted `workspace_id` (defaults to user's workspace)

### Files Modified

- `app/mcp/tools/workspace_operations.py` (NEW): Workspace-aware tool implementations
- `app/mcp/server.py`: Registered new tools in `build_server()`

## Benefits

✅ **Single-session multi-workspace management**: No need to log out/in  
✅ **Coordinated campaigns**: Send from multiple workspaces simultaneously  
✅ **Cross-workspace visibility**: View leads/sequences/messages across all workspaces  
✅ **Better UX**: Unified dashboard for all outbound activity  
✅ **Automated workflows**: Scripts can manage multiple workspaces at once  

## Future Enhancements

- Batch operations across workspaces (enroll leads in bulk)
- Workspace-aware lead recovery and rescoring
- Multi-workspace budgeting and spend tracking
- Workspace merge/consolidation utilities
