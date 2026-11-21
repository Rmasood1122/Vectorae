# F-P-T-A scores both ways

## What it does

Every dimension records **both** scores — the deterministic heuristic and
the model's adjustment — with `used` naming the one that decided:

```python
lead.fpta_reasons_json["fit"] = {
  "score": 72,            # the value used (unchanged meaning)
  "reason": "...",        # the reason for that value (unchanged)
  "signals": [...],       # the evidence (unchanged)
  "baseline": 66,         # the heuristic number (unchanged)
  "evidence": True,       # evidence or a floor (docs/features/fpta-evidence.md)
  "heuristic": {"score": 66, "reason": "Fit: Title: Owner; ..."},
  "model":     {"score": 72, "reason": "..."},   # None when the model did not answer
  "used": "model",
}
```

## Why

Before this, a model row **overwrote the heuristic's reason outright**. Once
the model had spoken there was no way to see what the deterministic evidence
said on its own, and `fpta_method` only reported which path won across the
whole lead. So a model that drifted — scoring every prospect a little
higher, or justifying a score with something the evidence does not support —
left no trace to compare against. Keeping both is what makes that visible.

## The rules

- The heuristic is computed **every time**, including when the model answers.
- `model` is `None`, not missing, when the model did not answer. A missing
  key cannot be told apart from a row written before this existed.
- What is stored under `model` is the **clamped** value actually used
  (`MAX_ADJUSTMENT`), so `score == model["score"]` always holds and nothing
  has to re-derive the clamp to read it. The raw proposal is not kept.
- `used` is per dimension; `fpta_method` stays per lead
  (`model` / `heuristic` / `mixed`).

## Backwards compatibility

`score`, `reason`, `signals`, `baseline` and `evidence` keep their meanings,
because `app/api/schemas.py`, `app/mcp/tools/leads.py`,
`app/services/roleplay.py`, `app/services/meeting_prep.py` and
`frontend/src/lib/api/types.ts` all read them. A test asserts each one's
presence and type for every dimension.

## Rescoring

`rescore_leads` (connector) and
`POST /strategies/{id}/leads/fpta/rescore` (route, which already existed)
both write this shape. `only_unscored=true` is the default and never
overwrites a score someone has already read; pass `false` after the ICP or
the scoring rules change — which is exactly what this branch did to them.

## Cost control

`score_leads` makes model calls, and neither it nor the connector's
`tool_call` opens a usage scope. The `rescore_leads` tool therefore applies
the same two guards as the REST route — `enforce_rate_limit(...,
"fpta_rescore", ...)` and `usage_meter.user_scope(..., "lead_scoring")` —
before scoring. Without them the connector is a way around the account's
daily AI cap (M-49), and sign-up is open (M-1), so that is reachable without
a sale.

## Tests

`tests/test_fpta_both_ways.py` (9 cases): without the model, the heuristic
is recorded and used and the model slot is explicitly empty; with the model,
both are kept, `used` names the model, `score` matches it, a dimension the
model skipped falls back cleanly, and the clamp is what gets stored; plus
the backwards-compatibility shape and `fpta_method`.
