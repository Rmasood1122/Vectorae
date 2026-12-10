# Workspace connector tools: repair (GAP-OUT-16)

Spec for the change that made `app/mcp/tools/workspace_operations.py` work.
Shipped with its code (R-C6).

## What was wrong

Every tool in the module called `call.db.model('<name>')`. A SQLAlchemy
`Session` has no `model` method, so each raised `AttributeError` the first
time anyone used it.

**The register said three tools. It is five.** `get_leads_in_workspace`,
`list_messages_in_workspace` and `workspace_summary` were named; but
`enroll_leads_in_sequence_cross_workspace` and
`activate_sequence_in_workspace` called `call.db.model('Sequence')` too, so
both crashed on their success path as well. The register's count is corrected
here, not quietly.

Two of the names passed to that non-existent method were themselves
fictional: `call.db.model('EmailMessage')`. **There is no `EmailMessage`
model anywhere in this codebase**; the message model is `Message`. So the
code could not have worked under any repair of the attribute error alone.

Three further defects sat behind the crash:

1. **Cross-tenant counts (R-C4).** `workspace_summary` counted
   `query(Lead).count()` and the messages table with **no owner filter at
   all**, and `Strategy` by `filter_by(user_id=...)` — a column `Strategy`
   does not have (ownership is `Strategy → Product → Product.user_id`). A
   naive crash fix would have made it report every account on the
   deployment. The register warned against exactly this and it was right.
2. **A column that does not exist.** `list_messages_in_workspace` filtered
   `Message.strategy_id`. M-88 recorded the same mistake in the reschedule
   tool: a message reaches its strategy through its `Sequence`.
3. **No scope challenge (M-89).** `workspace_operations.WRITE_TOOLS` was
   absent from `all_write_tools` in `app/mcp/server.py`, a hand-written union
   per module. Its three write tools still passed `scope=scopes.WRITE` to
   `tool_call`, so a read-scoped token was refused — a missing step-up, not
   an open write. This is the **second** module to be left out of that union;
   it is a place that must be edited per module, and only a test that reads
   `server.py`'s source catches it, because a recomputed union re-derives the
   bug.

## What it does now

| Tool | Scoping |
|---|---|
| `get_leads_in_workspace` | `crm_service.owned_leads_select(user, strategy_id)` — the single place lead tenant scoping is expressed |
| `list_messages_in_workspace` | `select(Message).join(Sequence, …).where(Sequence.strategy_id == …)`, after `owned_strategy` 404s another tenant's id |
| `workspace_summary` | strategies via `Product.user_id`, leads via `owned_leads_select`, messages via `_owned_messages` (Message → Sequence → Strategy → Product) |
| `enroll_leads_in_sequence_cross_workspace` | `db.get(Sequence, …)` then `owned_strategy` |
| `activate_sequence_in_workspace` | same |

`tool_call(workspace_id=…)` resolves the workspace through
`workspaces.resolve`, which enforces the actor's membership, and sets
`call.user` to the **workspace owner**. Scoping on that owner is therefore
the correct tenant boundary, and is what every count above uses.

### A typo is refused, not answered with an empty page

The old code passed the raw status string to `filter_by(status=…)`, so a
misspelling read as "no leads of that status" — indistinguishable from a
genuine empty result. `_as_status` now coerces to `LeadStatus` /
`MessageStatus` and refuses an unknown value, naming it and listing what is
allowed.

### One description corrected

`workspace_summary`'s description promised "total budget spent". Nothing in
the tool ever computed spend and no field carried it. The description now
says what the tool returns and that it does not report spend (D1/D4: fix the
copy to match the code).

## What is NOT changed

No send-path or compliance code (R-L1). No migration. No route. No new tool,
so the connector tool inventory and both `tools.md` copies are untouched
(M-59). `run_outbound_in_workspace` already worked and is not altered.

## Tests

`tests/mcp/test_workspace_operations_tools.py`, 28 cases. All five tools have
a **success-path** test that reads the result, and the two write tools assert
their one audit row — M-91's rule, which is the reason this module stayed
green while every tool crashed: the existing tests exercised refusals only.

Pinned premises, so a future change cannot quietly invalidate the design:

- `Session` has no `.model` attribute.
- `Message` has no `strategy_id` column (if one is added, the join becomes
  optional and the test says so).
- No `EmailMessage` model exists.
- `server.py`'s union names `workspace_operations.WRITE_TOOLS`.

Tenant isolation is proven with the two-tenant `world` fixture: 3 leads of
mine beside 2 of another account's, so an unscoped count reads 5. Each
`workspace_summary` count is asserted at **3**, and the other tenant's own
call is asserted at **2** — a single-tenant test would pass against the
unscoped version.

## Not fixed

- `workspace_summary` reports no spend figure. Adding one is a product
  decision, not a repair (R-C1).
- `get_leads_in_workspace` and `list_messages_in_workspace` return a flat
  page with no cursor; they keep the `limit`/`offset` contract they
  advertised, capped at 50 as every connector page is.
