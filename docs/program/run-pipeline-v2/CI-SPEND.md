# CI-SPEND — measured GitHub Actions spend and the ranked way to cut it

Agent COST-FIX, 2026-12-13. Branch `claude/wonderful-cori-7s8s3s`.

The owner's own words: **"it is already set to $150 and $110 of this month is
already wasted"**, then **"fix that"**, and **"i will merge every PR manualy"**.
So the budget is $150/month, ~$110 is gone, ~$40 remains.

Every number below was read from the GitHub REST API in this session, or from
the workflow files themselves. Nothing is estimated unless the line says so.
`.github/workflows/*` is **sealed (R-G1)**, so **no workflow file was edited
here**; the exact diffs are in section 6, ready for a `claude/gate-` PR.

This file does not replace `BUDGET.md` (written the same day by agent COST over
a wider window). Section 7 records the two places where this measurement
**disagrees** with it.

---

## 1. Commands run, with exit codes

| Command | Exit |
|---|---|
| `gh api "repos/Rmasood1122/Vectorae/actions/runs?per_page=100&page=N"` for N = 1..15 | 0 (1,500 unique runs, newest 2026-12-13T15:59Z, oldest 2026-11-15T05:51Z) |
| `gh api "repos/Rmasood1122/Vectorae/actions/runs/{id}/jobs?per_page=100"` for 82 sampled runs | 0 (249 + 109 job records) |
| `gh api "repos/Rmasood1122/Vectorae/actions/runs/{id}/timing"` for 21 runs | 0, **but unusable** — `billable.UBUNTU.total_ms` is `0` and every `job_runs[].duration_ms` is `0` on this repo, while `run_duration_ms` is populated. Billed minutes are therefore computed from each job's `started_at`/`completed_at`, rounded **up** per job, which is how GitHub bills. |
| `gh api "users/Rmasood1122/settings/billing/actions"` | **403** — "sessions are bound to their configured repositories". The account-level billing figure cannot be read from here; the $150/$110 come from the owner. |
| `gh api "repos/Rmasood1122/Vectorae/actions/variables"` | **403** — "Access to this GitHub Actions path is not permitted through this proxy." So whether `GATE_RUNNER` is set could not be checked; every sampled job reported `labels: ["ubuntu-latest"]`, `runner_group_name: "GitHub Actions"`, so in practice the gate runs on GitHub's hosted runner. |
| `python3 scripts/program/cost_ledger.py --help` | 0 |
| `python3 scripts/program/cost_ledger.py add ...` (3 rows) | 0 |

**Rate.** GitHub bills a private repo's `ubuntu-latest` (Linux 2-core) per
job-minute, rounding each job up to the whole minute. This file prices at
**$0.008/min**, because 13,968 measured billed minutes × $0.008 = **$111.75**,
which matches the owner's own "$110 this month" almost exactly. `BUDGET.md`
prices the same minutes at $0.006; see section 7.

---

## 2. What each workflow is, from the files

| Workflow | Trigger (`on:`) | Draft condition | `concurrency` / cancel-in-progress | `timeout-minutes` |
|---|---|---|---|---|
| `eval-gate` / job `gate` | `push: [master]`, `pull_request` (no `types:`, so opened+synchronize+reopened) | **NONE — a push to a draft PR pays the full gate** (M-51) | `eval-gate-${PR number || sha}`, cancel on `pull_request` only | 45 |
| `verify` / `verify-backend-postgres` | `pull_request: [opened, synchronize, reopened, ready_for_review]`, `push: [master]` | `push \|\| draft == false` | `verify-${PR number \|\| sha}`, cancel on `pull_request` only | 25 |
| `verify` / `verify-frontend` | same | `push \|\| draft == false` | same | 20 |
| `verify` / `verify-status-page` | same | `push \|\| draft == false` | same | 15 |
| `verify` / `verify-image` | same | `push \|\| draft == false` | same | 20 |
| `verify` / `verify-native-agents` | same | `push \|\| draft == false` | same | 20 |
| `verify` / `verify-doc-sync` | same | `push \|\| draft == false` | same | 10 |
| `verify` / `verify-security` | same | **NONE — a draft PR still pays it** | same | 15 |
| `claude-ai-review` | `pull_request` (paths-filtered) | `draft == false` (+ fork, label guards) | `claude-ai-review-${PR number}`, cancel always | 20 |
| `post-merge-alarm` / `master-alarm` | `workflow_run` | n/a (`if: event == 'push'`) | none | 5 |
| `android-release` | `push: [main]`, tags, dispatch | n/a | none | 30 |
| `pypi-release` (4 jobs) | `push: ['release/sdk-v*']` | n/a | none | — |

Three facts worth stating plainly:

* **`verify` has seven jobs, not six.** `CLAUDE.md` says six. The seventh is
  `verify-security`, and it is the one with **no draft guard**.
* **Cancel-in-progress is already configured** on both expensive workflows. The
  biggest single structural saving is therefore already taken; 72 of the 1,500
  runs in the window concluded `cancelled`. Do not propose it again.
* **`verify` is already diff-scoped** ("skip but succeed"): each job runs a
  cheap `Scope` step and exits successfully when the PR touches nothing in its
  area. That is why `verify` costs 13.5 billed minutes and not 25. `eval-gate`
  has **no scope check at all**.

---

## 3. The measured table

Window: **2026-11-13 → 2026-12-13** (30 days, 1,500 runs read). `mean billed
min/run` is measured from 82 sampled runs' job timings, each job rounded up.

| Workflow | Job | Trigger | Median job sec | Mean billed min/job | Runs, 30 d | Billed min, 30 d | $ @ 0.008 | Share |
|---|---|---|---|---|---|---|---|---|
| `eval-gate` | `gate` | push(master) + PR | 976 | **15.20** | 441 | **6,703** | **$53.63** | **48.0%** |
| `verify` | `verify-backend-postgres` | push(master) + PR | 292 | 4.71 | 493 | 2,322 | $18.58 | 16.6% |
| `verify` | `verify-frontend` | " | 168 | 3.14 | 493 | 1,548 | $12.39 | 11.1% |
| `verify` | `verify-image` | " | 106 | 2.11 | 493 | 1,040 | $8.32 | 7.4% |
| `verify` | `verify-native-agents` | " | 10 | 1.54 | 493 | 759 | $6.07 | 5.4% |
| `verify` | `verify-security` | " | 27 | 1.00 | 493 | 493 | $3.94 | 3.5% |
| `verify` | `verify-doc-sync` | " | 36 | 1.00 | 493 | 493 | $3.94 | 3.5% |
| `verify` | `verify-status-page` | " | 9 | 1.00 | 493 | 493 | $3.94 | 3.5% |
| | **`verify` total** | | | **13.5/run** | **493** | **6,672** | **$53.38** | **47.8%** |
| `post-merge-alarm` | `master-alarm` | `workflow_run` | 5 | 1.00 | 326 | 326 | $2.61 | 2.3% |
| `claude-ai-review` | `claude-ai-review` | PR | 58 | 1.38 | 193 | 267 | $2.14 | 1.9% |
| | **TOTAL** | | | | **1,453** | **13,968** | **$111.75** | 100% |

Month-to-date (2026-12-01 → 12-13, 13 days): `verify` 239 runs / 3,234 min,
`eval-gate` 206 / 3,131, `post-merge-alarm` 156 / 156, `claude-ai-review`
100 / 138 — **6,660 billed min = $53.28**, i.e. the burn is steady at about
**$4.10/day**. At that rate **$40 lasts about 9.7 days** and runs out around
**2026-12-23**.

### What one push and one merge cost (measured)

| Event | Jobs that run | Billed min | $ |
|---|---|---|---|
| Push to a **ready** PR | `gate` 15.2 + `verify` 13.5 + `claude-ai-review` 1.4 | **30.1** | **$0.241** |
| Push to a **draft** PR | `gate` 15.2 + `verify-security` 1.0 (other six skipped) | **16.2** | **$0.130** |
| **Merge to master** | `gate` 15.2 + `verify` 13.5 + 2 × `post-merge-alarm` 1.0 | **30.7** | **$0.246** |
| One PR, disciplined (1 ready push + merge) | | 60.8 | **$0.487** |
| One PR, at the observed 2.71 pushes/branch | | 112.3 | **$0.898** |
| One PR at the worst observed branch (19 pushes) | | 602.6 | **$4.82** |

`post-merge-alarm` fires once per completed `master` workflow run, so twice per
merge: 326 runs against 325 master pushes of `eval-gate` + `verify`.

### Where the waste actually is

| Waste | Measurement | Billed min, 30 d | $ |
|---|---|---|---|
| **Repeat pushes to the same branch** | 178 `eval-gate` + 229 `verify` PR runs beyond the first per branch; 45 of 101 branches pushed more than once; worst branches 19, 18, 14, 11, 11 `eval-gate` runs | **5,798** | **$46.38** |
| **Re-running everything on `master` after merge** | 162 `eval-gate` + 163 `verify` push runs — the `pull_request` run already tested the merge result | **4,662** | **$37.30** |
| **`eval-gate` on draft PRs** | 45 of 155 PR runs whose paired `claude-ai-review` concluded `skipped` (its job `if` starts with `draft == false`) → 29% of 279 PR runs | **1,231** (estimated from that 29%) | **$9.85** |
| **`verify-security` on draft PRs** | no draft guard; 1 billed min each | ~46 | ~$0.37 |

---

## 4. The two or three changes that save the most

**1 — Stop pushing per commit. $46/30 d of headroom, no file change, available
right now.** 41.5% of the spend is repeat pushes to a branch that already ran.
Cancel-in-progress only helps when the second push lands while the first run is
still going; these 407 repeat runs are sequential, so it did not. `MEMORY.md`
M-51 and `CONTRIBUTING.ai.md` §3 already say "push when the change set is
complete, not per commit" — the measurement says it is not being followed.
Bringing the mean from 2.71 pushes/branch to 1.5 recovers about **$21/30 d**;
to 1.0, about **$46**. This is the only lever that needs no gate PR and no
owner approval, and it is the largest.

**2 — Stop re-running the whole gate on `master` after a merge. $37/30 d.**
The `pull_request` event already builds and tests the **merge result**, so the
`master` push run re-tests a tree that has just passed, on the same code, minutes
later. Dropping only `verify`'s `master` push saves **$17.60/30 d** and keeps
`eval-gate` + `post-merge-alarm` as the broken-master alarm; dropping both saves
$37.30 and removes that alarm. **This is a product decision, not a cost one** —
`post-merge-alarm` (`on: workflow_run`, `if: event == 'push'`) is what opens the
`master-broken` issue `STATUS.md`'s release checklist relies on, and `master`
has been red from a merge three times on record (GAP-OPS-03, GAP-OUT-08,
GAP-LV-24). Recommended split: **drop `verify` on `master`, keep `eval-gate`.**
Sealed → gate PR (diff in 6.1).

**3 — Give `eval-gate` the draft guard it never had. $9.85/30 d.** M-51 names
this exactly: `eval-gate` has no draft condition, so a push to a draft PR pays
the full 15-minute gate while six of `verify`'s seven jobs correctly skip.
**This change is unsafe on its own.** `gate` is the first line of
`scripts/gate/required_checks.txt`, and `safe_merge.py:189-199` requires *every*
run of a required check on the head SHA to conclude exactly `success` —
`skipped` is not in `PASSING_CONCLUSIONS` for required checks (it is only
accepted for non-required ones, line 62). Adding a draft `if` to `gate` makes
`gate` produce `skipped` runs on draft PRs and so extends **GAP-LV-10** from
`verify` to the gate itself. **It must ship in the same gate PR as GAP-LV-10's
fix**, or it is a saving that makes the documented merge route impossible
(diffs 6.2 and 6.3).

Honourable mention, **measured and rejected**: a `paths-ignore` on `eval-gate`
for docs-only pushes. Sampled 25 December `eval-gate` PR runs and read each head
commit's file list: **1 was markdown-only, 21 touched code, 3 unreadable** — so
the ceiling is about 4% of PR runs, ~$4/30 d. And it would be **unsafe**: the
full suite contains `tests/test_doc_citations.py` and `verify-doc-sync` runs
`check_doc_sync.py`, so a docs-only change genuinely can turn `master` red
(M-33, GAP-GATE-04, and the `tests/test_docs_migration_claims.py` guard). Small
and dangerous: do not do it.

---

## 5. Every candidate, with the file and whether it is sealed

| # | Change | File | Sealed? | Route | $/30 d |
|---|---|---|---|---|---|
| 1 | Push once per complete change set, not per commit | behaviour; `CONTRIBUTING.ai.md` §3 already says it | no | none needed | **$46** (to $0 pushes/branch = 1.0) |
| 2 | Drop `verify` on `push: [master]` | `.github/workflows/verify.yml` | **yes, R-G1** | gate PR, diff 6.1 | **$17.60** |
| 2b | Also drop `eval-gate` on `push: [master]` (loses the broken-master alarm) | `.github/workflows/eval-gate.yml` | **yes** | gate PR | $19.70 |
| 3 | Draft guard on `gate` — **only together with 4** | `.github/workflows/eval-gate.yml` | **yes** | gate PR, diff 6.2 | **$9.85** |
| 4 | GAP-LV-10: take the latest run per required check name | `scripts/gate/safe_merge.py` | sealed by **convention** (M-79: the hook does not guard `scripts/gate/`, `CLAUDE.md` routes it to a gate PR anyway) | gate PR, diff 6.3 | $0 directly; **prerequisite of 3**, and it stops the "push an empty commit to clear the skipped runs" workaround, which costs a full $0.241 each time (mechanism observed in the file, frequency not measured) |
| 5 | Draft guard on `verify-security` | `.github/workflows/verify.yml` | **yes** | gate PR, diff 6.4 | $0.37 — correctness, not money |
| 6 | `paths-ignore` for docs-only pushes | both | **yes** | **do not do it** — measured at ~4% and unsafe (section 4) | ~$4 |
| 7 | `-n auto` instead of `-n 2` on the candidate run; `-n` on the sabotage sub-runs too | `.github/workflows/eval-gate.yml` | **yes** | gate PR, **unmeasured** — the hosted runner has 2 cores, so `auto` is probably already 2; the sabotage sub-runs are deliberately single-process and `evals/baseline.json`'s `suite_runtime_s` band would have to be re-measured (R-G7). Report only. | unknown |
| 8 | Anything in `scripts/gate/*.sh` that makes a local run catch what CI catches | `quick_gate.sh`, `full_gate.sh` | sealed by **convention** (M-79) | gate PR. **Not touched here.** The honest note is that GAP-GATE-04 is still open: a green `quick_gate` does not imply `eval-gate` passes, so a local run cannot yet replace a CI run, and GAP-GATE-07 (fixed) shows the selection has been wrong before. Closing GAP-GATE-04 is the real saving here, because it is what makes a developer stop using CI as the test runner. | unquantified |

---

## 6. The exact diffs for the gate PR

**Do not apply these on a feature branch.** `.claude/hooks/protect_sealed.py`
guards `.github/workflows/` and will refuse the edit (R-G1). They belong on a
`claude/gate-` branch with a written justification.

### 6.1 Drop `verify` on pushes to `master`

```diff
--- a/.github/workflows/verify.yml
+++ b/.github/workflows/verify.yml
@@
 on:
   pull_request:
     types: [opened, synchronize, reopened, ready_for_review]
-  push:
-    branches: [master]
+  # push: [master] removed 2026-12-__ (CI-SPEND.md section 4, change 2).
+  # The pull_request event already builds and tests the MERGE RESULT, so the
+  # master run re-tested a tree that had passed minutes earlier: 163 runs and
+  # 2,200 billed minutes ($17.60) in the 30 days to 2026-12-13. eval-gate still
+  # runs on master, so post-merge-alarm still opens a master-broken issue.
+  # Cost of this: a direct push to master (not via a PR) is no longer verified.
+  workflow_dispatch:
```

Then every `if:` and `Scope` step in the file that branches on
`github.event_name == 'push'` becomes dead on the `pull_request` path only —
leave them, they still serve `workflow_dispatch`. Also note the `concurrency`
group's `|| github.sha` fallback stays needed for `workflow_dispatch`.

### 6.2 Draft guard on `eval-gate` — **only with 6.3**

```diff
--- a/.github/workflows/eval-gate.yml
+++ b/.github/workflows/eval-gate.yml
@@
 jobs:
   gate:
+    # Draft guard added 2026-12-__ (M-51, CI-SPEND.md section 4, change 3).
+    # Before this, a push to a DRAFT PR paid the full 15-minute gate while six
+    # of verify's seven jobs correctly skipped: 45 of 155 measured PR runs,
+    # ~1,231 billed minutes ($9.85) per 30 days.
+    # This line makes `gate` conclude `skipped` on a draft PR, and `gate` is a
+    # REQUIRED check, so it MUST ship with the safe_merge.py change in 6.3 —
+    # safe_merge requires every run of a required check to be `success`, and
+    # `skipped` is not. Without 6.3 this line makes every drafted PR unmergeable
+    # by the documented route (GAP-LV-10).
+    if: github.event_name == 'push' || github.event.pull_request.draft == false
     runs-on: ${{ vars.GATE_RUNNER || 'ubuntu-latest' }}
```

### 6.3 GAP-LV-10 — latest run per required check

```diff
--- a/scripts/gate/safe_merge.py
+++ b/scripts/gate/safe_merge.py
@@
     for name in required:
         name_runs = by_name.get(name, [])
         if not name_runs:
             ev.problems.append(f"Required check '{name}' has not run on {head_sha[:7]}.")
             continue
-        for run in name_runs:
-            if run.get("status") != "completed":
-                ev.problems.append(f"Required check '{name}' is still {run.get('status')}.")
-            elif run.get("conclusion") != "success":
-                ev.problems.append(
-                    f"Required check '{name}' concluded '{run.get('conclusion')}': "
-                    f"{run.get('html_url', '')}".rstrip(": "))
+        # GAP-LV-10: take the LATEST run per check name, not every run. A PR
+        # that was a draft leaves `skipped` runs on the same head SHA; `skipped`
+        # is not `success`, so marking the PR ready with no later commit left it
+        # permanently unmergeable, refusing with "concluded skipped" lines that
+        # read like CI failures (hit on #270). A failure/cancelled/timed_out on
+        # the latest run is still refused.
+        run = max(name_runs, key=lambda r: (r.get("completed_at") or "",
+                                            r.get("started_at") or "",
+                                            r.get("id") or 0))
+        if run.get("status") != "completed":
+            ev.problems.append(f"Required check '{name}' is still {run.get('status')}.")
+        elif run.get("conclusion") != "success":
+            ev.problems.append(
+                f"Required check '{name}' concluded '{run.get('conclusion')}': "
+                f"{run.get('html_url', '')}".rstrip(": "))
```

A test belongs in the same PR: two check runs of the name `gate` on one head
SHA, the earlier `skipped` and the later `success`, must merge; the earlier
`success` and the later `failure` must refuse.

### 6.4 Draft guard on `verify-security`

```diff
--- a/.github/workflows/verify.yml
+++ b/.github/workflows/verify.yml
@@
   verify-security:
+    # The only one of verify's seven jobs with no draft guard, so a draft PR
+    # paid it ~46 times in the 30 days to 2026-12-13. $0.37 — this is for
+    # consistency with the other six, not for the money. Like 6.2 it produces a
+    # `skipped` required check, so it needs 6.3 first.
+    if: github.event_name == 'push' || github.event.pull_request.draft == false
     runs-on: ubuntu-latest
     timeout-minutes: 15
```

---

## 7. Where this disagrees with `BUDGET.md`

`BUDGET.md` (agent COST, same day) measured a wider window and more runs. Two
differences matter and are **not** corrected there, because that file is not
this agent's to edit (R-C1):

1. **The rate.** `BUDGET.md` prices Linux 2-core at **$0.006/min**, citing
   docs.github.com read 2026-12-13, and lands on $74.39 for 12,399 minutes. At
   $0.006 this file's 13,968 minutes would be **$83.81**; at $0.008 they are
   **$111.75**, which is what the owner says he has spent. One of the two is
   wrong and only **Settings → Billing** settles it — a founder-side check. The
   conclusions do not change either way: the ranking of the savings is identical
   because it is a ranking of minutes.

2. **The M-36 count.** `BUDGET.md` says "325 of the 1,609 runs show the M-36
   signature — no runner, no steps — between 2026-11-15 and 2026-12-13", and
   treats its total as a floor on that basis. **The date distribution is the
   part that matters and is missing.** See section 8: the signature is real, but
   every occurrence is on or before 2026-11-30, and `runner_id: 0` with
   `steps: 0` is *also* what a correctly `skipped` draft job looks like — twelve
   of them are in this session's sample, all with `conclusion: "skipped"`, not
   `failure`. A count that does not filter on `conclusion == "failure"` mixes
   the two.

---

## 8. Budget exhaustion: has the M-36 signature started again?

**No — not in December. It happened 288 times in November and stopped on
2026-11-30.**

Scanned all 1,500 runs in the window for the run-level proxy (conclusion
`failure`, run duration under 60 s) and confirmed two of them at job level:

```
gh api repos/Rmasood1122/Vectorae/actions/runs/46490729478/jobs
  gate | failure | runner=0 | runner_name= | steps=0
gh api repos/Rmasood1122/Vectorae/actions/runs/46479978666/jobs
  gate | failure | runner=0 | runner_name= | steps=0
```

That is M-36 exactly: `failure`, no runner id, no runner name, zero steps, 3-5
seconds.

| | |
|---|---|
| Matching runs, 2026-11-15 → 2026-12-13 | **288** |
| First | 2026-11-16T08:47Z |
| **Last** | **2026-11-30T19:01Z** |
| In December (2026-12-01 → 12-13) | **0** of 545 runs of the three main workflows |

The last 13 days are clean: every December failure inspected has a real
`runner_id`, a `runner_name` and recorded steps, including the ones on
`master` — e.g. run `49101241743` (`gate`, failure, runner 1000014223, 12 steps,
44m17s) and run `49126410542` (`verify`, three jobs failed with 7-13 steps
each). **Those are code failures, not budget failures.** `master` being red
right now is a real defect, not an unreadable CI.

So the $40 has not run out. It is also not far away: at the measured $4.10/day
the budget is exhausted around **2026-12-23**, and when it is, CI becomes
unreadable again and a re-run cannot acquire a runner. **Change 1 (push
discipline) is the only one of the three that takes effect without waiting for
a gate PR**, which is why it is ranked first.

---

## 9. GAP-LV-10 now that the owner merges every PR by hand

**Mostly harmless to him, still live for everyone and everything else, and it
has a cost of its own.**

Harmless to him, because GAP-LV-10 lives in `scripts/gate/safe_merge.py`. A
merge made in the GitHub web UI never runs that code. `skipped` is not a failing
conclusion to GitHub, and M-13 records that whether branch protection or a
required-status-check ruleset is actually configured on this private repo is
**UNVERIFIED** — so nothing on GitHub's side blocks his button either.

Still biting, in three ways:

1. **R-S4 and MERGE-B say `safe_merge.sh` is the only merge route.** Every agent
   in this repo is instructed to use it and told never to use `gh pr merge` or
   the web UI. So GAP-LV-10 blocks the documented route for every PR that was
   ever a draft, and the owner merging by hand is a *workaround for a bug*, not
   a decision — which is exactly the state M-2/MERGE-B exists to prevent (INC-43
   and INC-44/45 were merges from the web UI).
2. **It costs money.** The way a person clears "concluded skipped" is to push an
   empty or trivial commit so the checks re-run green — $0.241 each at the
   measured rate. The mechanism is in the code (`safe_merge.py:189-199` plus
   `PASSING_CONCLUSIONS` at line 62 excluding `skipped` for required names); how
   often it was actually done is **not measured** here.
3. **It blocks change 3.** The $9.85/30 d draft guard on `eval-gate` cannot ship
   until GAP-LV-10 is fixed, because it would add `gate` to the list of required
   checks that conclude `skipped` on a draft PR.

`safe_merge.py` was **not changed** (sealed by convention, M-79). Diff 6.3 is
written out above for the gate PR.

---

## 10. Out-of-scope discoveries (R-C1 — reported, not fixed)

* `CLAUDE.md`'s verified-stack table says `verify` has **6 jobs**. It has
  **seven**. `verify-security` is the seventh and the only one without a draft
  guard.
* `gh api .../timing` returns `billable.UBUNTU.total_ms: 0` on this repo, so any
  future measurement that trusts that endpoint will read zero spend and conclude
  CI is free. Measure from job `started_at`/`completed_at` instead.
* `gh api .../actions/variables` is **403 through this session's proxy**, so an
  agent cannot verify whether `GATE_RUNNER` points at a self-hosted runner. If
  it is ever set to a label no online runner carries, `eval-gate` queues for 45
  minutes and blocks every merge, and no agent can see why.
* One December run shows `conclusion: startup_failure`.
* `eval-gate`'s worst sampled run billed **29 minutes** against a
  `timeout-minutes: 45`. GAP-GATE-05 raised that limit from 30 because a real
  run took 29m39s. The suite is now within 65% of a limit that already had to be
  raised once; the next baseline growth hits it again, and a timed-out job bills
  all 45 minutes and returns neither PROMOTE nor BLOCK.
