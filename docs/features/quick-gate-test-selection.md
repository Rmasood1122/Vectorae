# Quick-gate test selection (GAP-GATE-07)

Why `scripts/gate/quick_gate.sh` can report PASS for tests it never ran, and
what now stops that. Gate change, so its own PR (R-G1).

## The defect

`select_tests` ended with one line:

```python
ordered = sorted(selected)[:MAX_SELECTED_TEST_FILES]   # 60
```

An **alphabetical** cut. The set it cuts is the union of two different things:
the test files in the diff, and every test file that imports a module the diff
changed. On a diff touching a widely-imported module that second set is large,
so the cut lands early in the alphabet and silently discards the rest — the
author's own new test files among them, because a new feature's tests are named
after the feature, not after the letter `a`.

Measured on the Microsoft 365 send branch, 2026-12-10, with the real diff:

| | |
|---|---|
| Selected before the cut | 179 files |
| Dropped by the cut | **119 files** |
| Test files in the diff | 5 |
| Test files in the diff that were dropped | **4** |

Also dropped: `tests/test_plumbing.py`, the suite for the HTTP layer that diff
edited, and `tests/test_sender_account_priority.py`, the suite that pins the
sender-priority rule it reordered. The step printed
`[PASS] tests 327.5s 111 file(s): 3250 passed` with no indication that 119
files had been left out.

So a green quick gate did not mean the change had been tested. It meant 60
alphabetically-early files had passed.

This is not GAP-GATE-04, which is "a green quick gate does not imply
`eval-gate` passes". This one is narrower and worse: a green quick gate did not
imply the diff's own tests ran at all.

## What changed

`select_tests_with_dropped` replaces the single cut with three rules, in
`scripts/gate/quick_gate.py` (select_tests_with_dropped):

1. **A test file in the diff is pinned.** It is selected before the cap applies
   and cannot be dropped, however many importers there are. The author's tests
   are the most relevant tests that exist for the change.
2. **The sweep is ranked by relevance, not by filename.** An importer named
   after a module the diff changed (`app/integrations/plumbing.py` →
   `tests/test_plumbing.py`) sorts ahead of everything else; the rest keep
   alphabetical order. That is the suite which covers the change.
3. **What the cap omits is returned**, and `step_tests` prints it:
   `108 file(s): ... -- 102 more file(s) NOT run (cap 60); first: a, b, c`.
   A partial run reported as a plain PASS is the defect; the cap itself is not.

`select_tests` stays as it was — a one-line wrapper returning the kept list —
so every existing caller and `tests/test_gate_scripts.py` are untouched.

A test file the diff **deleted** is in the changed list too. Pinning it would
hand `pytest` a path that is not on disk and error the whole step, where the old
cut could truncate it away by luck, so pinned paths are checked for existence.
Found while building rule 1, not after.

## What did NOT change

- **The cap is still 60.** It exists for runtime: the full 179 files would take
  the step from about 5.5 to about 9 minutes, on a gate that runs before every
  push (M-51 — CI is billed, and so is a developer's wait). Pinning plus
  visibility fixes the defect without paying that.
- **No threshold, no test, no pass/fail rule was weakened** (R-G2). The step
  still fails on any failing test.
- **The step does not fail merely because the cap dropped files.** That would
  block every diff touching a shared module, which is most of them. It reports.

## Residual exposure, stated

- `tests/test_sender_account_priority.py` is **still** dropped on that diff. It
  covers the sender-priority rule but is not named after any changed module, and
  there is no general way to infer that from the diff. Rule 2 catches
  `test_<module>.py`; it cannot catch a suite named after a behaviour.
- The cap still silences 102 files on a broad diff. They are now named in the
  output, so a reader can run them, but nothing forces it.
- `eval-gate` runs the full offline suite in CI, so the repository's last word
  on a change is still complete. This fixes what the local gate claims, not
  what CI covers.

## Evidence

```
python3 -m pytest tests/test_gate_test_selection.py -q    # 12 passed
python3 -m pytest tests/test_gate_scripts.py -q           # 51 passed (unchanged)
```

Pre-fix failing state, through the public entry point, before any new function
existed:

```
AssertionError: assert 'tests/test_zzz_new.py' in ['tests/test_aaa_000.py', ...]
  where [...] = quick_gate.select_tests(root, ['app/services/foo.py', 'tests/test_zzz_new.py'])
```

Sabotage checks, each reverted after:

| Sabotage | Result |
|---|---|
| Pinning removed (one flat alphabetical cut) | 5 tests red |
| `dropped` hard-coded to `[]` | 2 tests red |
| Relevance ranking removed | 1 test red |

The third sabotage passed on the first attempt, which proved the ranking was
unasserted; the two ranking tests were written because of it, not before.
