# Connector actor attribution and workspace role enforcement

GAP-OUT-25. Fixes two defects in the Vectorae MCP connector's workspace
path, both live on `master` before this change.

## What was wrong

`app/mcp/context.py::tool_call` resolves a workspace with
`workspaces.resolve`, which proves the caller is a MEMBER and returns the
member's ROLE. Both results were then discarded:

1. **No role check.** The REST API gates every non-safe method with
   `rbac.enforce` (`app/services/rbac.py`), which gives a `viewer` read-only
   access to a workspace. The connector consulted `ctx.role` nowhere, so a
   viewer in someone else's workspace could call a WRITE tool
   (`enroll_leads_in_sequence_cross_workspace`, `activate_sequence_in_workspace`,
   `run_outbound_in_workspace`) and have it carried out as the owner. This is
   M-93's shape: a rule enforced in the route and not where the connector
   reaches it is enforced for one caller only.
2. **The owner was recorded as the actor.** `ToolCall` carries `user` (the
   workspace owner, whose data is touched) and `actor` (the signed-in member).
   `actor` was assigned once, in `tool_call`, and read NOWHERE — a grep for
   `.actor` across `app/mcp/` returned that single assignment. Both copies of
   `audit()` wrote `user_id=call.user.id, owner_user_id=call.user.id`: the
   owner twice. Every cross-workspace write was therefore attributed to the
   owner, and the member who performed it was thrown away.

`security_audit.record` had taken both ids all along
(`app/services/security_audit.py`): `user_id` is who acted, `owner_user_id` is
whose data it was. The schema supported the distinction; the connector simply
did not use it. Same family as GAP-UI-01 and GAP-LV-15 — the field exists and
nothing reaches it.

## What was NOT wrong

Three claims commonly attached to this are false, and were checked rather than
assumed:

* **Scope.** `enroll_leads_in_sequence` runs under
  `tool_call(scope=scopes.WRITE)`, is in `sequence_ops.WRITE_TOOLS` and is in
  `all_write_tools` (`app/mcp/server.py`), so `ScopeChallenge` requires
  `leadpilot:write`. A read-scoped token is refused.
* **Launch checks.** `sequence_engine.STOPPED_SEQUENCE_STATUSES` refuses a
  paused or completed sequence, and access is owner-scoped through
  `_owned_sequence` (R-C4).
* **Sending.** Enrolling writes `SCHEDULED` rows; it sends nothing. Dispatch is
  separately gated by `Strategy.campaign_state`, daily send approval and
  pre-authorisation, the send-review queue, first-touch suppression and the
  copy guards. No send-path or compliance code is touched here (R-L1).

A DRAFT sequence is deliberately still enrollable: Autopilot creates a DRAFT
sequence, enrols into it and only then marks it ACTIVE, so refusing draft
breaks every Autopilot launch (GAP-LV-08, M-47). Changing that is a founder
decision, not a bug fix.

## The fix

**Authorization** is enforced in `tool_call` itself, not per tool, because
every workspace tool passes through that one place. A tool added later cannot
miss the check the way whole modules went missing from the hand-written
`all_write_tools` union (M-89):

```python
if scope == scopes.WRITE:
    rbac.enforce(ctx.role, "POST", "/")
```

`("POST", "/")` is what every workspace write tool is today: a non-safe method
on a path no `SDR_BLOCKED_PREFIXES` rule blocks. So this mirrors REST exactly —
`viewer` refused, `sdr` and above allowed — rather than inventing a second
policy (R-C1). **A workspace tool that DELETES would need its own method passed
in**; none exists today, and building that generality now would be unused code.

**Attribution** in both copies of `audit()`:

```python
user_id=(call.actor or call.user).id,
owner_user_id=call.user.id,
```

`audit()` exists twice — `app/mcp/tools/campaigns.py` and a nested copy in
`app/mcp/tools/workspace_operations.py`. Fixing one copy is not fixing the
defect, so `TestBothCopiesOfAuditUseTheActor` reads both files' source and
fails if either stops passing the actor.

Own-workspace calls are unchanged: there `actor is user`, so both ids stay the
owner's and the ordinary single-account case reads exactly as before.

## Evidence

`tests/mcp/test_connector_actor_attribution.py`, 8 tests. Both halves were
sabotaged to prove the tests catch them:

* Removing the `rbac.enforce` line → `test_viewer_cannot_write_in_another_workspace`
  fails, and the log shows the viewer's enrolment really did execute (it
  reached F-P-T-A scoring).
* Restoring `user_id=call.user.id` → 3 tests fail, including both source
  checks.

The test file is **not sealed**; whether an authorization guard counts under
R-G5 is the open question in GAP-GATE-06.

## Found while building this, reported not fixed (R-C1)

`list_sequences_in_workspace` calls `sequence_engine.list_sequences`, which
**does not exist** — no `def list_sequences` anywhere in `app/services/`. The
tool raises `AttributeError` for every caller. It is a sixth tool of the shape
GAP-OUT-16 repaired, missed because that work's success-path tests did not
cover it (M-91). Live on `master`.

Also: on the production account read 2026-12-13, `GET /account/settings`
returns one identity while `list_workplaces` shows the principal owning a
personal workspace slugged differently and holding `manager` in another. Those
do not reconcile and are worth a look, being the same family of confusion.

## Not recorded in MEMORY.md

MEMORY.md is at its 150-line budget, so the durable facts above live here and
in the register row until the `memory: prune` PR the file's own header asks for
has run.

## Reconciling with sequence-permissions (both merged 2026-12-13)

This feature's coarse gate and the per-member sequence grant were built on
branches cut before either had merged, so each was green alone and they
contradicted each other once both were on `master`:

* `rbac.enforce` exempts a member an owner or manager has GRANTED sequence
  management, but only on a **sequence path**. This feature called it with
  `"POST", "/"`, deliberately, as "a non-safe method on a path no SDR rule
  blocks" -- and `is_sequence_path("/")` is False, so the grant could never
  apply. A granted viewer or sdr was refused at this coarse gate, before the
  finer `require_can_manage_sequences` ran, contradicting
  `docs/features/sequence-permissions.md`'s own promise of "2xx once granted
  (a granted **viewer** included)".
* This file's tests asserted "anyone from sdr up may call them". The
  sequence-permissions feature narrowed exactly that to owner/manager always,
  sdr/viewer by grant.

Resolution, with no gate weakened (R-G2):

* `tool_call` takes `sequence_tool`, passed by the two tools that act on a
  sequence, so the coarse gate is asked the same question the REST sequence
  routes are asked and the grant reaches it. Forgetting the flag on a future
  sequence tool REFUSES a granted member and never admits an ungranted one, so
  the miss fails closed -- the opposite direction to the hand-written
  `all_write_tools` union, where a miss admitted a read token (M-89).
* The NARROWER rule is kept: an ungranted sdr is now refused just as an
  ungranted viewer is, and this file's expectation was changed with the
  changed requirement named (M-62), not the other way round.
* An ungranted viewer is refused by the COARSE gate ("Viewers have read-only
  access to this workspace."), which covers every workspace write tool rather
  than only these two, so that is the refusal kept; the sequence-permissions
  test that asserted the finer sentence now asserts this one. Both are
  refusals and neither activates anything -- the change is wording, not
  outcome.

