# Plan step entitlement (`autopilot._max_steps`)

Spec for the fix to a paying-customer defect: a Growth account was receiving the
Free tier's sequence-step ceiling. Ships with `app/services/autopilot.py`
(`_max_steps`) and `tests/test_sequence_depth.py::TestEachPlanGetsItsOwnCeiling`.

## 1. The defect

`app/core/plans.get_plan` takes a plan-name **string** and ends in
`PLANS.get(plan_name, PLANS["free"])`. `_max_steps` passed the `User` row
instead. A SQLAlchemy instance is hashable, so the dict lookup **missed and
fell through to the default** with no error: every plan resolved to `free`.

Measured against the real model before the fix:

| plan | `max_sequence_steps` sold | `_max_steps` before | after |
|---|---|---|---|
| free | 5 | 5 | 5 |
| starter | 10 | 5 | 7 |
| growth | 15 | 5 | **7** |
| scale | 20 | 5 | 7 |
| pay_per_meeting | 10 | 5 | 7 |
| pro / enterprise | 20 | 5 | 7 |
| leads_only | 0 | 5 | 1 |

`leads_only` ran the defect the other way: it sells no sequence steps and was
being given five.

This was the only one of nine `get_plan()` call sites in `app/` not passing a
plan name; the other eight use `getattr(user, "plan", "free") or "free"`, and
`_max_steps` now matches them. `PlanTier` is a `str` enum whose members hash and
compare equal to their values, so the member read off the row resolves
correctly without a `.value` unwrap.

## 2. The rule

```
plan_name = getattr(owner, "plan", "free") or "free"
limit     = get_plan(plan_name)["max_sequence_steps"]
ceiling   = MAX_STEPS            if limit in (None, -1)
          else max(1, min(MAX_STEPS, int(limit)))
```

`None` and `-1` mean unlimited and yield `MAX_STEPS`. The `max(1, ...)` floor
is unchanged: a plan declaring 0 still gets one step rather than an empty
sequence. `create_sequence` applies the ceiling with `steps[:_max_steps(owner)]`.

## 3. What this fix does and does not deliver

**Growth moves from 5 to 7, not from 5 to 15.** `autopilot.MAX_STEPS` is 7 by
founder decision (GAP-OUT-02, MEMORY.md M-73) and `min(MAX_STEPS, int(limit))`
still binds, so every tier selling 10 or more steps delivers 7.

The remaining gap between what Growth and Scale **advertise** (15 and 20) and
what Autopilot **builds** (7) is therefore still open. It is a product decision
about cadence length — raising `MAX_STEPS` lengthens every sequence and the
repetition rules in `tests/test_sequence_depth.py` exist because a longer
cadence degrades into bare nudges — and is **not** fixed here (R-C1). What is
fixed is that a paid tier is no longer silently given the Free number.

## 4. Regression guard

`tests/test_sequence_depth.py::test_the_ceiling_is_at_or_above_every_plans_own_limit`
was supposed to catch this and could not: it reads the `MAX_STEPS` constant and
never calls `_max_steps` with a user, so it stayed green for the whole life of
the defect. The guard is now
`TestEachPlanGetsItsOwnCeiling`, which builds a committed `User` row on **each**
plan in `PLANS` and asserts:

1. `_max_steps(owner)` equals that plan's own declared limit capped at
   `MAX_STEPS` (parametrised over every plan, so a new plan is covered on the
   day it is added);
2. every tier selling more steps than free **delivers** more than free;
3. the observable outcome — `create_sequence` writes 7 `SequenceStep` rows for
   Growth and 5 for free.

All three fail against the pre-fix code.
