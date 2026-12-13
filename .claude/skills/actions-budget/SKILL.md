---
name: actions-budget
description: Cuts GitHub Actions spend on this repository, which is private and billed - one push to an OPEN pull request starts eval-gate (1 job) and verify (6 jobs, each billed rounded up to the minute), and the merge runs both again on master. Use it before every git push, before opening a PR or marking one ready for review, whenever CI fails in seconds with no steps recorded, and whenever anyone asks about Actions minutes, CI cost, the billing budget, or why checks are not running. Read it even when the task is only "push this branch", because the push is the spend.
---

# Actions budget

The budget has been exhausted twice (2026-11-16, 2026-11-18), and each time CI stopped for
every PR in the repository and the failure looked exactly like a code failure (M-36). The cost
is per push, not per line changed, so the lever is *when* you push, not how big the diff is.

## 1. What a push actually costs

Measured from `.github/workflows/` and the run history, not from memory:

| Workflow | Fires on | Jobs | Note |
|---|---|---|---|
| `eval-gate` | `pull_request` (**no** `types:`, **no** draft guard) and push to `master` | 1 | `timeout-minutes: 45` |
| `verify` | `pull_request` and push to `master` | **6** | every heavy job guarded `github.event.pull_request.draft == false` |
| `claude-ai-review` | PR opened / reopened / ready_for_review / labeled | 1 | path-filtered |
| `post-merge-alarm` | after eval-gate or verify on `master` | 1 | cheap, leave it |

Two consequences worth holding in your head:

- **A branch push with no PR dispatches nothing.** Both gates are `pull_request`-triggered or
  `master`-only, so pushing a `claude/*` branch that has no PR costs zero. Confirmed by reading
  the triggers and by `gh api repos/{owner}/{repo}/actions/runs?branch=<branch>` coming back
  empty after a push.
- **A DRAFT PR costs `verify` almost nothing but `eval-gate` everything.** `verify`'s jobs each
  carry `if: github.event_name == 'push' || github.event.pull_request.draft == false`.
  `eval-gate` has no such condition, so a draft still pays the full eval suite on every push.

Measured on 2026-12-13 with the bundled script, which bills per job rather than per run:

```
python3 .claude/skills/actions-budget/scripts/ci_spend.py --repo Rmasood1122/Vectorae --days 1 --jobs
eval-gate   242 billed job-minutes      verify   221      claude-ai-review  8
                                                          TOTAL           483
```

**483 billed job-minutes in one day.** Over the week to 2026-12-13 the same script counted 57
`eval-gate` and 62 `verify` runs on PRs plus 25 and 26 on `master` - and one branch,
`claude/post-merge-fixes`, accounted for **17** PR-triggered runs by itself. Run it before
claiming where the minutes go; the run counts for `eval-gate` and `verify` are nearly equal and
their costs are not, because one has six jobs.

## 2. Before you push

Work through this in order. Most of the saving is in the first two.

1. **Is the change set complete?** Push when the work is finished, not per commit. Several
   commits on one push cost the same as one. `concurrency` cancels a superseded PR run, but a
   cancelled run is still billed for the minutes it ran before the cancel landed.
2. **Does a PR need to exist yet?** If you are pushing to preserve work, or to let someone read
   the branch, do not open a PR. Say plainly that no CI has run, because a local gate is not CI.
3. **Has `scripts/gate/quick_gate.sh` passed on this exact tree?** It is free and it catches
   most of what CI would catch. It is not a substitute: a green quick gate does not imply
   `eval-gate` passes (GAP-GATE-04), and before GAP-GATE-07 it did not even imply the diff's own
   tests ran. Report it as what it is.
4. **If a PR must be open while you iterate, keep it a draft.** That removes `verify`'s six jobs
   until you mark it ready. Mark it ready once, when you believe it will pass.
5. **Say what the push will cost** when you tell the user you are pushing, if the budget is a
   live concern. "This dispatches eval-gate + verify, about 29 runner minutes" is one clause.

## 3. Things that burn minutes for nothing

Each of these has happened in this repository.

- **Re-running a job "to see if it passes."** If nothing changed, nothing will change. Read the
  failure instead. When the budget is gone, a re-run cannot acquire a runner at all.
- **Pushing an empty commit, or closing and reopening a PR, to kick CI.** Forbidden anyway for
  PRs you did not open, and it buys a full gate run.
- **Marking a PR ready before the local gate is green.** That is one wasted full `verify`.
- **Opening a PR to find out whether the branch compiles.** `python3 -m py_compile`,
  `ruff check --select E9,F63,F7,F82`, `npm run type-check` all answer that locally for free.
- **Letting dependabot PRs sit open.** Each one is a full `eval-gate` + `verify`, and on
  2026-12-13 one of them also started `claude-ai-review` five times, four of them cancelled.
  Merging or closing them promptly is cheaper than leaving them to be re-run on every rebase.

## 4. When CI fails in seconds: read this before debugging the code

An exhausted budget is indistinguishable from a broken build unless you know the signature
(M-36). Check these before spending any time on the diff:

- Every job fails in roughly 2-5 seconds.
- `runner_id: 0`, no `runner_name`, and **no steps recorded** on any job.
- The run's conclusion is `failure`, not `skipped` or `startup_failure`. Jobs that `needs:` the
  first one report `skipped`.
- The logs 404. There is nothing to read, because nothing ran.
- The same workflow is red on `master` too.

```bash
gh api repos/{owner}/{repo}/actions/runs/{run_id}/jobs \
  --jq '.jobs[] | {name, conclusion, runner_id, steps: (.steps | length), started: .started_at, completed: .completed_at}'
```

If that matches, the account's Actions budget is spent. Tell the user plainly: CI is not
running, no amount of re-running will help, and the fix is Settings → Billing → Budgets. Do not
report it as a code failure and do not start bisecting.

## 5. The one structural fix, which is a gate PR

`eval-gate`'s missing draft guard is the largest single saving available, and it is a sealed
file (R-G1), so it cannot be touched in a feature task. It needs its own PR on a
`claude/gate-` branch with written justification. What that PR would change, for whoever
writes it:

- `.github/workflows/eval-gate.yml`, the `gate` job, gains
  `if: github.event_name == 'push' || github.event.pull_request.draft == false`, matching what
  all six `verify` jobs already carry.
- The justification states that no pass/fail threshold moves and `promote.py` still requires
  every hard metric at 1.0 — the change is *when* the gate runs, never what it demands.
- It must account for GAP-LV-10. `safe_merge.py` requires every run per required check to
  conclude `success`, and a draft PR's `skipped` runs stay on the head SHA, so a PR marked ready
  with no later commit can never merge. That bug already fires with five "concluded skipped"
  problems, one per guarded `verify` job; `gate` is in `scripts/gate/required_checks.txt` too,
  so guarding it makes a sixth. Either fix GAP-LV-10 in the same gate PR, or have the guard
  produce a passing no-op job rather than a skipped one.

Raise it; do not quietly implement it. A gate change made inside a feature task is the thing
R-G1 exists to stop.

## 6. What this skill will not do

It will not weaken a gate to save minutes. Skipping tests, lowering a threshold, cutting the
test selection or narrowing `required_checks.txt` all make runs cheaper and the gate worthless
(R-G2). The saving here comes from running the same gate fewer times, on finished work.
