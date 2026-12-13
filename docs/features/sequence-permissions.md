# Sequence permissions: owner/manager always, sdr/viewer by grant

Spec for the change that lets a team member handle sequences (create, edit,
launch, enroll, delete) only if their role is owner/manager, or an owner or
manager has granted `can_manage_sequences` — and for two connector defects a
security review raised, fixed alongside it (R-C6).

## What was asked for

> Manager and owner can only Handle Sequences and those who are signed from
> owner or Manager can Handle Sequences. Owner and Manager can give
> Permissions. Build UI and UX and backend.

## The carried-over security finding

> "enroll_leads_in_sequence schedules sends with no launch checks, even on a
> draft sequence. Team members act as the owner, and audit records show the
> owner as the actor."

Confirmed in code, two defects: (1) the connector's enroll/activate tools
(`sequence_ops.py`, `workspace_operations.py`) called `enroll_leads` or set
`ACTIVE` directly, with none of the REST route's strategy-VERIFIED /
campaign-active / campaign-window gate; (2) `app/mcp/context.py::tool_call()`
computed the caller's role via `workspaces.resolve()` and then **discarded
it**, so the cross-workspace write tools never checked it — and every write
tool's audit row recorded `user_id=call.user.id`, the workspace **owner**,
not the real signed-in person.

## What it does now

Backend:

- `workspace_members.can_manage_sequences` (migration `0132`, default
  `False`), never consulted for owner/manager. `workspaces.Context
  .can_manage_sequences`, computed once in `resolve()`, is what
  `rbac.enforce`, the sequences routes and the MCP tools all read.
- `workspaces.set_sequence_permission(db, ctx, user_id, can_manage)`: same
  grantor rule as a role change (owner manages anyone but the owner; manager
  manages sdr/viewer only). Targeting an owner/manager is 409
  `sequence_permission_not_applicable`.
- `rbac.enforce(role, method, path, can_manage_sequences=False)`: a granted
  sdr/viewer now passes the coarse gate on a sequence path; the default
  keeps every other call site unchanged.
- `app/api/sequences.py::_require_sequence_permission`: the finer check,
  added to `create_sequence`, `update_sequence`, `update_followup_settings`,
  `update_step`, `append_steps`, `delete_sequence` — none had an
  owner/manager-only gate before. `enroll`/`approve`/`reject` stay
  ungated by it (Feature Group 8's manager-approval queue already covers an
  ungranted sdr); `_needs_approval` gained one bypass so a **granted** sdr
  launches directly instead of queuing.
- `app/services/sequence_launch.py` (new): the launch gate extracted out of
  `_launch_checks` so the connector's launch tools share it instead of
  calling `enroll_leads` with no check. The route's other checks (lawful
  basis, phone, deliverability, plan limits, red-team review) stay
  web-only, not replicated here (reported below, R-C1).
- `ToolCall` gained `role`/`can_manage_sequences` (defaults `"owner"`/
  `True`); `tool_call()` now assigns them from `workspaces.resolve()`
  instead of discarding them.
- `campaigns.require_can_manage_sequences(call, tool, *, target_id)`: the
  connector's version of the check, auditing its own refusal first
  (CONN-AUDIT wants one row per call, done or refused).
- `campaigns.audit()` now writes `user_id=(call.actor or call.user).id`, not
  `call.user.id`. `workspace_operations.py` keeps its own separate `audit()`
  (never imported this one) and gets the identical fix.
- `enroll_leads_in_sequence` / `approve_sequence` (`sequence_ops.py`) and
  `enroll_leads_in_sequence_cross_workspace` /
  `activate_sequence_in_workspace` (`workspace_operations.py`, the latter
  two also gated by `require_can_manage_sequences` first) now call
  `sequence_launch.launch_checks`.
- `PATCH /workspaces/current/members/{user_id}`: `role` is now optional; a
  new optional `can_manage_sequences` sets the grant (422 if neither sent).
  `workspaces.members()` returns it per row (always `true` for
  owner/manager).

Frontend (Team → Members): `Member.can_manage_sequences`;
`setSequencePermission(userId, canManage, twoStep?)`; the members list shows
a static "always" for owner/manager, a checkbox (same 2-step step-up as the
role control) for an sdr/viewer the signed-in user may manage, else a plain
label.

## What this does not do (reported, not fixed — R-C1)

- The connector's enroll/activate tools share the strategy/campaign gate
  only, not the REST route's lawful-basis, phone, deliverability, plan or
  red-team checks.
- `enroll`/`approve`/`reject` are not gated by the new check, by design.
- No change to `Sequence.status` gating (GAP-LV-08) or a manual
  pause/resume control (GAP-LV-15, still open).

## Tests

`tests/test_workspaces.py`: grant/revoke (403/409/422); REST 403
`sequence_permission_required` for an ungranted sdr/viewer on every gated
route, 2xx once granted (a granted **viewer** included); a granted sdr's
launch skipping the approval queue. `tests/mcp/test_sequence_review_tools.py`,
`tests/mcp/test_workspace_operations_tools.py`: the launch-check refusal on
an unverified strategy; a cross-workspace sdr/viewer refused without a grant,
succeeding with one; the audit row for both naming the real actor.
