# Sequence permissions: owner/manager always, sdr/viewer by grant

Spec for the change that lets a team member handle sequences (create, edit,
launch, enroll, delete) only if their role is owner/manager, or an owner or
manager granted `can_manage_sequences` — and for two connector defects a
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
  .can_manage_sequences`, computed once in `resolve()`, is what `rbac`,
  the sequences routes and the MCP tools all read.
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
  `True`); `tool_call()` assigns them from `workspaces.resolve()` instead
  of discarding them. `campaigns.require_can_manage_sequences(call, tool,
  *, target_id)` is the connector's version, auditing its own refusal
  (CONN-AUDIT). `campaigns.audit()` now writes
  `user_id=(call.actor or call.user).id`, not `call.user.id`;
  `workspace_operations.py`'s own separate `audit()` gets the same fix.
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
`setSequencePermission(userId, canManage, twoStep?)`; the members list
shows a static "always" for owner/manager, a checkbox (same 2-step step-up
as the role control) for a manageable sdr/viewer, else a plain label.

## What this does not do (reported, not fixed — R-C1)

- The connector's enroll/activate tools share the strategy/campaign gate
  only, not the REST route's lawful-basis, phone, deliverability, plan or
  red-team checks.
- No change to `Sequence.status` gating (GAP-LV-08) or a manual
  pause/resume control (GAP-LV-15, still open).

## Follow-up: the connector's same-workspace tools had no gate at all

The paragraph above left `enroll_leads_in_sequence` / `approve_sequence`
ungated by design, on the REST route's precedent: `enroll`/`approve`/
`reject` skip `_require_sequence_permission` there because an ungranted
sdr is already caught by the manager-approval queue (`_needs_approval`)
and a viewer can never reach the route at all (`rbac.enforce`). That
precedent does not hold for the connector: `sequence_ops.py` has no
approval-queue equivalent, and `rbac.enforce` is never consulted for a
same-workspace tool, because these tools take no `workspace_id` at all —
`create_sequence`, `enroll_leads_in_sequence`, `update_step_brief`,
`delete_sequence`, `append_sequence_steps` and `approve_sequence` give
`tool_call()` no way to know whose data they touch, so it assumed the
caller acts on their own data and defaulted `role`/`can_manage_sequences`
to owner/`True` unconditionally (`app/mcp/context.py`). But the ownership
check these tools use, `crm_service.owned_strategy` / `_owned_sequence`,
lets ANY workspace member through — a tenant check (R-C4), not an RBAC
one — so a viewer or an un-granted sdr, signed in as themselves, could
call any of the six on another account's sequence and it worked exactly
as if they were the owner. This is the connector half of the original
finding ("Team members act as the owner") that the first round of this
fix did not reach.

Fixed: `campaigns.resolve_same_workspace_permission(db, call, *,
owner_user_id)` re-resolves `call.role`/`call.can_manage_sequences`
against the target's real owner whenever the actor is not that owner
(looking up their membership in the owner's workspace and failing closed
— viewer, no grant — if none is found), returning a corrected `ToolCall`.
`sequence_ops._require_can_manage_sequences(call, tool, *, strategy_id,
target_id)` combines that with `require_can_manage_sequences` in one call;
all six tools call it right after their existing ownership check and
before any mutation.

Also fixed in the same module: `approve_sequence` called
`crm_service.owned_sequence`, a function that does not exist anywhere in
`app/services/` — every call raised `AttributeError` before any role
could be checked (the M-91 shape: a write tool with no success-path test
hides its defects behind one crash). It now uses the same `_owned_sequence`
every other tool in this file uses.

`call.user` itself is unchanged for these tools (still the actor, not the
re-resolved owner) — `audit()`'s `owner_user_id` is still the actor's own
id for this code path, not the account whose sequence was touched, unlike
the cross-workspace tools where `tool_call(workspace_id=...)` sets
`call.user` to the real owner. Correcting that is a broader change (it
also feeds `enforce_rate_limit`'s key and `append_steps`'s `owner=`
argument) and is reported, not fixed here (R-C1).

### Tests

`tests/mcp/test_sequence_permissions_same_workspace.py`: for each of the
six tools, an un-granted sdr/viewer is refused `sequence_permission_
required` (`"owner"`/`"manager"` in the message) and nothing is created,
enrolled, edited, appended, deleted or activated; a granted member of the
same role succeeds; the literal owner (no team membership involved) is
unaffected; the refusal is audited under the real actor's id. The
`approve_sequence` success-path tests also stand as the crash fix's
regression test — before this change every call to that tool, whatever
the caller's role, raised `AttributeError`.

## Tests

`tests/test_workspaces.py`: grant/revoke (403/409/422); REST 403
`sequence_permission_required` for an ungranted sdr/viewer on every gated
route, 2xx once granted (a granted **viewer** included); a granted sdr's
launch skipping the approval queue. `tests/mcp/test_sequence_review_tools.py`
and `test_workspace_operations_tools.py`: the launch-check refusal on an
unverified strategy; a cross-workspace sdr/viewer refused without a grant,
succeeding with one; the audit row for both naming the real actor.
