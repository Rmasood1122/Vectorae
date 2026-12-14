# BUDGET — Run Pipeline v2

Owner: co-founders. Written by agent COST, 2026-12-13.
Every dollar below carries either a `gh api` command whose output was read, or a
pricing-page URL with a date. Estimates are labelled.

**One agent, not two.** The owner asked for a CI-savings agent and a token
agent. They are one optimisation: both are "what does one more run of the loop
cost, and was it worth it". Splitting them would need two agents to read the
same workflows, the same `MEMORY.md` and the same run history — the duplicated
work is itself the thing being optimised. So this is one file.

---

## 1. WHAT WE SPEND NOW

Measured over **2026-11-13 → 2026-12-13**:

```
gh api repos/Rmasood1122/Vectorae/actions/runs?per_page=100&page=N   (pages 1..17)
gh api repos/Rmasood1122/Vectorae/actions/runs/{id}/jobs             (1,609 runs)
```

| | |
|---|---|
| Runs | 1,609 |
| Billed jobs | 4,065 |
| **Billed job-minutes** | **12,399** |
| Actual runtime | 9,747 min |
| Runner OS | `ubuntu-latest` on every one of 4,065 jobs |

Price: **$0.006/min**, Linux 2-core x64, and GitHub "rounds the minutes and
partial minutes each job uses up to the nearest whole minute" —
<https://docs.github.com/en/billing/reference/actions-runner-pricing>, read
2026-12-13. The repo is billed: `gh api repos/Rmasood1122/Vectorae` returns
`"private": true`.

> **12,399 min × $0.006 = $74.39 per 30 days.**

Included compute on GitHub Pro is **$18/month** —
<https://docs.github.com/en/billing/concepts/product-billing/github-actions>,
read 2026-12-13 — i.e. **3,000 Linux 2-core minutes**. (M-13 records this
account on Pro.)

> **We are running at 4.1× the allowance. About $56/month is overage.**

**12,399 is a floor, not the demand.** 325 of the 1,609 runs show the M-36
signature — no runner, no steps — between 2026-11-15 and 2026-12-13. Those are
runs the account asked for and did not get. The true demand is higher by
whatever they would have cost.

The account-level billing endpoint is blocked in this session
(`/users/{u}/settings/billing/actions` → HTTP 403, repo-scoped token), so the
run/job API is the only measurement available. Checking the figure against
Settings → Billing is a founder-side job.

### Where the minutes go

| Workflow | Runs | Jobs | Billed min |
|---|---|---|---|
| `eval-gate` | 480 | 480 | 6,124 |
| `verify` | 531 | 3,037 | 5,607 |
| `post-merge-alarm` | 352 | 352 | 352 |
| `claude-ai-review` | 198 | 148 | 258 |
| dependabot / code-scanning | 48 | 48 | 58 |

`verify` has **7 jobs, not 6** (the skill says 6) — and `verify-security`
carries **no draft guard**, so a draft PR still pays it. Healthy-run means:

| Event | Billed min | $ |
|---|---|---|
| Push to a **ready** PR | 14.7 + 11.2 = **25.9** | $0.16 |
| Push to a **draft** PR | 14.7 + 0.9 = **15.6** | $0.09 |
| **Merge to master** | 16.1 + 16.4 + 1.0 = **33.5** | $0.20 |

Observed pushes while a PR is open: **mean 2.71, median 1** over 112 branches.
The distribution has a long tail — 19, 18, 14, 11, 11, 9, 9, 9, 8, 8, 8.

| A pull request costs | Billed min | $ |
|---|---|---|
| Disciplined — one ready push + merge | 59.4 | **$0.36** |
| **At the observed 2.71 pushes** | **103.7** | **$0.62** |
| At the worst observed branch (19 pushes) | 525.6 | **$3.15** |

---

## 2. WHAT THIS PROGRAMME WILL COST

**The PR count is now derived, not guessed.** A1 wrote
`docs/program/run-pipeline-v2/STEPS.yaml` on 2026-12-13: **15 phases (P0–P14),
62 steps, 14,180 estimated changed lines**, each step carrying its own files,
tests and acceptance command. So:

- **Upper bound 62 PRs** — one per step, the natural unit, since each step has
  its own acceptance command.
- **Lower bound 33 PRs** — pairing the sub-400-line steps within their phase.
  R-C2 caps a PR at 800 lines and no single step exceeds it (the largest is
  430); three steps are over 400 and need a "Why one PR" paragraph.

Unit costs are **measured**. The 33–62 range is derived from STEPS.yaml's own
`estimate_lines`, which are themselves estimates, so every total inherits that.

| Route | 33 PRs | 62 PRs |
|---|---|---|
| **Disciplined** (push once, draft until ready) | 1,960 min · **$12** | 3,683 min · **$22** |
| **At today's observed rate** (2.71 pushes/PR) | 3,422 min · **$21** | 6,429 min · **$39** |
| **Expensive** (push per commit, as the worst branches did) | 17,345 min · **$104** | 32,587 min · **$196** |

The three heaviest phases are **P14 (1,540 lines), P12 (1,530)** and
**P13 (1,190)** — over a quarter of the programme sits in the last three
phases, i.e. the minutes arrive when the budget is most likely already thin.

**The dollars are not the problem. The allowance is.** 3,000 min/month is the
binding constraint, and the expensive route is **5.8 to 10.9 months of
allowance**. When it runs out, CI stops for every PR in the repository and the
failure is indistinguishable from a broken build (M-36 — that has already cost
a full diagnosis cycle, twice). The cost of the expensive route is not $196; it
is $196 **plus the programme stopping**.

Run Pipeline v2 also lands on a repo that already burns 4.1× its allowance on
other work. The programme's minutes are **on top of** that, not instead of it.

---

## 3. SAVINGS, RANKED BY MINUTES PER UNIT OF RISK

| # | Change | Min/30d | Gate PR? | Risk |
|---|---|---|---|---|
| 1 | **Push once per complete change set** | **4,120** | no | none |
| 2 | Merge `verify`'s 4 sub-minute jobs into one | 835 | **yes** | medium |
| 3 | Draft guard on `eval-gate` | 755 | **yes** | medium |
| 4 | Batch doc-only changes | ~838 | no | none |
| 5 | Close dependabot PRs promptly | ~58 | no | none |
| — | *Dependency caching* | *~0* | — | *rejected, measured* |

### 1. Push once per complete change set — 4,120 min/30d, free

The single biggest number here, and it changes no file.

> 112 PR branches made **303** pushes. 191 of those were superseded by a later
> push on the same branch. Those 191 pushes cost **4,120 billed minutes
> ($24.72)** in `eval-gate` + `verify`.

That is a third of the whole bill, spent on commits nobody ever reviewed.
`concurrency: cancel-in-progress` is already set on both workflows and does not
save this: 52 `eval-gate` and 21 `verify` runs were cancelled in the window and
still billed **663 minutes** for what they ran before the cancel landed.

This is `CONTRIBUTING.ai.md` §3 and M-51, already written down and not
followed. It needs no PR, only the discipline — which for this programme means
the fleet's rules in §4, since the fleet is what will be pushing.

### 2. Merge `verify`'s four sub-minute jobs — 835 min/30d, gate PR

The rounding tax is the hidden line item:

> **2,628 of 4,065 jobs (65%) ran under 60 seconds and were each billed a full
> minute.** Billed 12,399 min against 9,747 actual: **2,652 minutes (21.4%) is
> pure rounding.**

Four `verify` jobs are almost entirely rounding:

| Job | Runs | Billed | Actual | Waste |
|---|---|---|---|---|
| `verify-native-agents` | 463 | 611 | 259 | 352 |
| `verify-status-page` | 463 | 464 | 131 | 333 |
| `verify-security` | 527 | 528 | 217 | 311 |
| `verify-doc-sync` | 195 | 196 | 101 | 95 |

Billed as four jobs: **1,799 min**. Billed as one: **964 min**. Saving **835
min/30d ($5.01)**.

**Risk, and why it is a gate PR.** All four are in
`scripts/gate/required_checks.txt`, which is sealed (R-G1). Merging them
changes the check names, so `required_checks.txt` changes too — one gate PR
touching `.github/workflows/verify.yml` and that file together. The merged job
must keep every scope check it replaces; collapsing four checks into one also
collapses four failure signals into one, which is the real cost.

### 3. Draft guard on `eval-gate` — 755 min/30d, gate PR

M-51 and the skill both name this. Now measured:

> Of 253 PR head-SHAs with a healthy `verify` run, **48 were drafts**
> (identified by `verify` running ≤2 of its 7 jobs). `eval-gate` charged
> **755 minutes ($4.53)** on those 48 draft pushes. `verify`'s own guard already
> avoided ~538 min on the same pushes — it cost 46 min instead.

`eval-gate` has no draft condition; `verify`'s six guarded jobs do. The fix is
`if: github.event_name == 'push' || github.event.pull_request.draft == false`
on the `gate` job.

**This is proposed, not applied** (R-G1): `.github/workflows/eval-gate.yml` is
sealed. It needs its own PR on a `claude/gate-` branch stating that no
pass/fail threshold moves and `promote.py` still requires every hard metric at
1.0 — only *when* the gate runs changes, never what it demands.

**It must also fix GAP-LV-10 in the same PR.** `safe_merge.py` requires every
run per required check to conclude `success`, and a draft PR's `skipped` runs
stay on the head SHA. `gate` is in `required_checks.txt`, so guarding it makes
a **sixth** "concluded skipped" problem and a PR marked ready with no later
commit can never merge. Either fix GAP-LV-10 alongside, or have the guard
produce a passing no-op job rather than a skipped one.

Note the saving is smaller than §1 and carries more risk. Rank accordingly.

### 4. Batch doc-only changes — ~838 min/30d, free

> **25 of 289 master commits (8.7%) in the window touched only `.md`, `.csv` or
> `docs/`.** Each still paid the full master gate: 33.5 min. ~838 min/30d.

**Path filters are the wrong fix and would break merging.** `verify.yml`'s own
header states the "skip but succeed" rule: a job whose area the PR does not
touch *still runs* and reports success after a cheap scope check, precisely so
a required check is never left `skipped`. Adding `paths:` to `on:` would make
those runs `skipped`, which `safe_merge` refuses — GAP-LV-10 again. The scope
checks already inside the jobs are the correct design; they just can't dodge
the one billed minute each, which is what §2 addresses.

So the saving here is behavioural: fold doc updates into the code PR they
describe (R-C6 requires the spec and code in one PR anyway), rather than
shipping a separate doc commit.

### Rejected after measuring: dependency caching

`eval-gate` has no `cache: pip` and it looked like an easy win. Step timings
from run 49095634674 (`gh api .../runs/49095634674/jobs`):

```
  18s  pip install -r requirements.txt ...
 795s  Produce candidate (the offline suite)
 140s  Live-fire sabotage re-run
```

Caching would save **at most 18s of a 956s job** — under 2%, and a cache
restore costs time of its own. Across 480 runs that is ~144 min, but it cannot
cross a rounding boundary on a 16-minute job, so the realised saving is
**approximately zero**. Not worth a gate PR. The cost in `eval-gate` is the
suite itself, already split across two cores with `pytest-xdist`, and the
sabotage re-run — neither can be cut without weakening the gate (R-G2).

### Not recommended

**Matrix reduction** — there is no matrix to reduce; all 4,065 jobs are
`ubuntu-latest`. **Splitting `verify`** — it is already seven jobs; the problem
is that seven jobs bill seven rounded minutes, so the direction of travel is
*fewer* jobs (§2), not more. **Cutting the suite, lowering a threshold or
narrowing `required_checks.txt`** — all make runs cheaper and the gate
worthless (R-G2); the saving in this file comes from running the same gate
fewer times, on finished work.

---

## 4. TOKEN RULES FOR THE FLEET

This programme is built by subagents, and that is the larger cost line.
Anthropic's own measurements, from
<https://www.anthropic.com/engineering/multi-agent-research-system> (read
2026-12-13):

- "agents typically use about 4× more tokens than chat interactions"
- "multi-agent systems use about **15× more tokens** than chats"
- "token usage by itself explains **80% of the variance**" in performance
- multi-agent "require[s] tasks where the value of the task is high enough to
  pay for the increased performance"

No dollar figure is given for tokens here, deliberately. A session cannot read
its own token spend, and quoting a model price from memory would break this
file's own evidence rule. Record real figures in the ledger as `kind=agent`
when the orchestrator can read them.

### What a context load costs

`repomix.config.json` packs **49 files** into the map. Raw, those files are
**1,354 KiB ≈ 347k tokens**; `compress: true` brings the pack to the **165k
tokens** CLAUDE.md records (2026-11-30). Either way:

> **One full-map load costs more tokens than most agents' entire job.**

The five biggest files in it are `app/db/models.py` (~91k), the gap register
(~55k), `STATUS.md` (~31k), `tests/conftest.py` (~22k) and `app/config.py`
(~17k). An agent asked to change one route reads all of it.

Against that: `CLAUDE.md` is 12 KiB. `CLAUDE.md` + `MEMORY.md` + `STATUS.md`
are auto-loaded already — **~53k tokens before an agent reads anything**. The
map is an *additional* 165k on top.

**Rule: never load the full map.** Use the area pack CLAUDE.md documents:
`npx --yes repomix@1 --config repomix.config.json --include "app/api/crm.py,app/services/crm_*.py" -o .repomix/crm.xml`.
Brief the agent with the three files it needs by path. An agent that is told
*where* to look does not need a map to find it.

### When to spawn, and when not to

Anthropic's scaling guidance: "Simple fact-finding requires just 1 agent with
3-10 tool calls"; "direct comparisons might need 2-4 subagents"; complex
research "more than 10 subagents with clearly divided responsibilities".

| Do it inline | Spawn an agent |
|---|---|
| You know which file to change | The area is unknown and must be searched |
| Under ~3 files, under ~10 tool calls | Independent work with its own file set |
| You need the result in your own context anyway | The result is a verdict, not a working set |

A spawn costs the agent's whole context build-up — system prompt, auto-loaded
`CLAUDE.md`/`MEMORY.md`/`STATUS.md` (~53k before it does anything), plus every
file it opens. Below roughly ten tool calls, inline is cheaper than the
briefing.

Anthropic is explicit that tasks which "require all agents to share the same
context or involve many dependencies between agents are not a good fit", and
that "LLM agents are not yet great at coordinating and delegating to other
agents in real time". Phases with a shared data model are that shape. Run them
in one agent.

### Why handing an agent your hypothesis gets it confirmed

If the brief says "find where the draft guard is missing", the agent searches
for a missing draft guard, finds one, and reports it — whether or not it is the
expensive thing. It cannot tell you that you asked the wrong question, because
the question defined its search. The brief should name the **measurement**, not
the conclusion:

- Bad: "confirm `eval-gate` has no draft condition."
- Good: "report billed job-minutes per workflow for the last 30 days, and
  which conditions each job carries."

The second one is what found that `verify` has seven jobs and that caching is
worthless. The first would have returned one already-known fact and a bill.
Anthropic's post makes the same point from the other side: "Without detailed
task descriptions, agents duplicate work, leave gaps, or fail to find necessary
information."

### Concurrency is a burst, not a saving

"the lead agent spins up 3-5 subagents in parallel rather than serially" cuts
*time* "by up to 90%", not tokens. Five concurrent agents each build their own
~53k baseline at once. Parallelism buys latency with tokens. Spend it where
latency matters — it rarely does on a 14-phase programme — and run serially
otherwise. The same post warns that the lead "can't steer subagents" mid-flight
and that "the entire system can be blocked while waiting for a single
subagent".

### The four standing rules

1. **Exclusive file ownership.** Every agent owns named files and no other
   agent writes them. Two agents on one file both read it, both reason about
   it, and one loses — three payments for one result. This document's own
   brief did that correctly.
2. **Brief with paths, not with the map.** Name the files, the rule IDs
   (`R-G1`, `R-C4`) and the `MEMORY.md` entries that already answer the
   question. "Read M-51 and M-36 rather than rediscovering them" saved this
   agent an entire measurement pass.
3. **Re-address a finished agent; never respawn.** A finished agent still
   holds its context. A fresh one re-reads everything to reach the same place.
   A follow-up question to a live agent is nearly free; the same question to a
   new agent costs its whole build-up again.
4. **Write findings down where the next agent will read them.** `MEMORY.md`
   exists so the next agent does not pay to rediscover. It is at its line
   budget, which is itself a cost: the overdue `memory: prune` PR is blocking
   new entries (M-111 and GAP-SPEED-01 are both stranded in PR bodies).

---

## 5. THE LEDGER

`scripts/program/cost_ledger.py` over `COST-LEDGER.csv`, so each step is
planned from what the last one actually cost.

```bash
python3 scripts/program/cost_ledger.py report
python3 scripts/program/cost_ledger.py advise P3
python3 scripts/program/cost_ledger.py add --step-id P3 --kind ci \
  --what "PR #440: 3 pushes + merge" --units 111.2 --unit-cost 0.006 \
  --source measured --notes "gh api .../actions/runs?branch=..."
```

Standard library `csv` only (R-C3). `source` is mandatory and is either
`measured` or `estimated`; `report` prints the split and refuses to call a
total measured when any row is a guess — **including a guess priced at $0.00**,
which is an estimate, not a zero. `cost_usd` is recomputed from
`units × unit_cost_usd` on every read and a stored figure that disagrees with
its own arithmetic is reported as a data error. A missing CSV gives one line
saying how to start one, not a traceback.

`advise <step>` prints what comparable earlier steps cost, the mean, the
cheapest and dearest achieved, and the cheapest route for the kind that
dominates. With no history it says so rather than inventing a number.

Tests: `tests/test_cost_ledger.py`, offline and deterministic (R-G6), clock
pinned through `cost_ledger.today` (M-69).

```
python3 -m pytest tests/test_cost_ledger.py -q   →  32 passed, exit 0
```

Three sabotages, each red on the right test: trusting the stored `cost_usd`
(1 failed), keying the estimated warning on cost instead of row count
(1 failed), and letting a missing ledger raise (13 failed).

---

## 6. WHAT THIS PROGRAMME WILL COST

**$12 to $39 if run with discipline. $104 to $196 if run the way the worst
branches in this repo were run.** The CI half is small money and a hard
ceiling: 3,000 minutes a month, already exceeded 4.1× by other work, and when
it runs out the programme stops dead and looks like a broken build. At the
observed rate the programme alone is **1.1 to 2.1 months** of the entire
allowance, on a repo already spending 4.1× of it.

Assumptions, all of them load-bearing:

- **33–62 PRs**, derived from `STEPS.yaml` (62 steps, 14,180 estimated lines,
  R-C2's 800-line cap). The step count is firm; the line estimates behind the
  33-PR floor are not, so the totals inherit that error.
- Unit costs (25.9 / 15.6 / 33.5 billed min) are **measured** over 1,609 runs,
  and are means — the p90 `eval-gate` run is 21 min, not 14.7.
- $0.006/min and the $18 allowance are **quoted** from GitHub's pricing pages,
  read 2026-12-13. Both are policy and can change.
- 12,399 min/30d is a **floor**: 325 runs got no runner, so some demand is
  invisible.
- **Token cost is not in these figures at all.** On Anthropic's own 15×
  multiplier it is likely the larger line, and this session cannot measure it.
  Treat the CI numbers as the part we can see, not as the bill.

The cheapest thing available is also the only one needing no PR and carrying no
risk: **push once, when the change set is finished.** 4,120 minutes in 30 days
went on pushes that were superseded before anyone read them.
