# `list_sequences_in_workspace` — repair of a tool that could never run

**GAP-OUT-26** · branch `claude/dreamy-edison-80jijs` · 2026-12-13

## What was wrong

`app/mcp/tools/workspace_operations.py` called:

```python
page = sequence_engine.list_sequences(call.db, strategy, limit=limit, offset=offset)
```

`sequence_engine.list_sequences` **does not exist**. A grep for its definition across the
services and the API layer returns one hit, and it is a route, not a service function:

```
$ grep -rn 'def list_sequences' app/services/ app/api/
app/api/ui_support.py:133:def list_sequences(
```

So every call raised `AttributeError` before touching the database, and the connector
surfaced the bare `Error executing tool list_sequences_in_workspace` — a message that says
nothing about the tool being broken rather than the request being wrong.

Proven by execution before any fix, with a throwaway probe calling the tool with a real
workspace id: `is_error: True`.

### Two more defects behind the crash

Neither could fire, because the line above them raised first:

| Line | Defect |
|---|---|
| `seq.enrollments_count` | No model declares this attribute. It sat behind `hasattr`, so once the crash was fixed it would have reported **0 enrollments for every sequence**, silently. |
| `page["items"]` | Read from a return value that never arrived. |

### Why nothing caught it

This is M-91's pattern, which GAP-OUT-16 repaired for five sibling tools in this same
module. This was the **sixth**, and it was missed because that repair's success-path tests
did not cover it.

Its only prior coverage was `tests/mcp/test_read_tools.py`'s
`test_suspended_account_is_refused_by_every_tool` — a **refusal** sweep. It returns before
reaching the crash. It also passes a **user** id where `workspace_id` is expected, so even
against an unsuspended account it would never have resolved a workspace at all.

## What it does now

The same query `app/mcp/tools/sequence_ops.py`'s working `list_sequences` already runs —
not a new rule invented for this tool:

- access through `crm_service.owned_strategy`, so another account's `strategy_id` answers
  the same 404 as a missing one (R-C4);
- `ORDER BY created_at DESC, id` — **newest first**, which is what the tool's own reference
  entry promises;
- `total` from a count, so `has_more` is real rather than inferred from the page size;
- `enrollment_count` **counted** by one grouped query over `SequenceEnrollment`, keyed on
  *this page's own sequence ids*. Every one of those is already under the owned strategy, so
  a neighbouring strategy cannot inflate the figure;
- `step_count` from `len(seq.steps)`.

The `sequence_engine` import **stays**: `enroll_leads` in the same module still uses it.

### The documentation was already right

Both copies of the skill reference
(`.claude/skills/leadpilot-outbound/references/tools.md` and the `plugins/leadpilot/` copy
that `tests/test_connector_skill.py` compares with `filecmp`) already documented exactly
this contract:

> id, name, channel, status, created_at, step_count, enrollment_count, **newest first**

So the repair honours a contract that was already published, and **neither copy needed a
change**. The docs described a tool that had never worked.

## Evidence

| Check | Result |
|---|---|
| Probe of the tool's success path, before the fix | `is_error: True`, `Error executing tool list_sequences_in_workspace` |
| `pytest tests/mcp/test_list_sequences_in_workspace.py -q` **before** the fix | **6 failed, 1 passed** (the pass is the 404 isolation test, which refuses before the crash) |
| `pytest tests/mcp/test_list_sequences_in_workspace.py -q` **after** | **7 passed**, exit 0 |
| `pytest tests/mcp/ -q` | **391 passed**, exit 0 |
| Sabotage: put the non-existent call back | **6 failed** |
| Sabotage: `created_at.desc()` → `.asc()` | **2 failed** (`test_newest_first`, `test_paging_reports_what_remains`) |
| Sabotage: drop `owned_strategy` | **1 failed** (`test_another_accounts_strategy_is_not_found`) |
| `ruff check --select E9,F63,F7,F82` (the set `quick_gate` enforces) | All checks passed |

The five `F401` unused-import findings on this file are **pre-existing** — identical before
and after this change, and outside the gated set. Not touched (R-C1).

## Limitations

- `tests/mcp/test_list_sequences_in_workspace.py` is **not sealed** (GAP-GATE-06).
- `test_read_tools.py:357` still passes a user id as `workspace_id`. Left alone: it is a
  refusal sweep and refuses correctly either way, and changing it is not this fix (R-C1).
- `sequence_ops.list_sequences` already accepts `workspace_id`, so this tool is a redundant
  duplicate of it. Whether to retire one of them is a product decision, not made here.
