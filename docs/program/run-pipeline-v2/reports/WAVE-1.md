# WAVE-1 — Nineteen roles assigned, fifteen agents dispatched, planning only

**STATUS: NOT DONE**

Not a step of the product. No product code was written in this wave and no step
of Run Pipeline v2 was built. What exists is a plan, a step list, a tracker, a
register and this reporting mechanism. Planning is not progress; the owner
should read this as "nothing shipped yet, here is the machinery that will show
you when something does".

## Phase this step serves — the owner's own words (verbatim)

> one Agent Prepare report on every step

That is the whole of the owner's requirement this wave satisfies, and it is
satisfied only for the *mechanism*: the template, the generator and its tests
exist, so every future step has a report. No step has been reported complete,
because no step has been built.

Phase: `WAVE-1` — programme set-up (not a phase in `STEPS.yaml`)

## Step facts (this wave, not from STEPS.yaml)

- Branch: `claude/wonderful-cori-7s8s3s`
- HEAD at the time of writing: `badfd52a0ad4ae488fd60b8896bc130a2c4defd7`
- Agents dispatched concurrently: 15. Roles assigned: 19. Queued on dependency: 4.

### What each agent was asked for, and the files that should exist

The "on disk" column was read at **2026-12-13 16:09Z** with
`git ls-files --others --exclude-standard` and `ls docs/program/run-pipeline-v2/`.
Agents were still writing while this was read, so an entry marked PENDING may
have landed since — three had by 16:14Z and are corrected below. **I have not read the contents of any other agent's output
and I report none of their findings as mine.**

| Agent | Asked for | Expected output | On disk 16:09Z |
|---|---|---|---|
| R1 | Codebase inventory: what Run Pipeline does today | `R1-codebase-inventory.md` | PRESENT (not read) |
| R2 | Deliverability research for 22,500 sends | `R2-deliverability-22500.md` | PRESENT (not read) |
| R3 | Legal research (CAN-SPAM / GDPR / CASL / PDPA exposure of the new phases) | an `R3-*` research file | PENDING |
| R4 | Technical feasibility of the requested phases | `R4-technical-feasibility.md` | PRESENT (not read) |
| R5 | Prior art: what already exists in the repo or the market | `R5-prior-art.md` | PRESENT (not read) |
| A1 | Architecture plus the step list | `STEPS.yaml` (+ architecture notes) | PRESENT — 15 phases, 50 steps (counted, not reviewed) |
| A2 | Auto-updating tracker | `TRACKER.md`, `scripts/program/update_tracker.py`, `tests/test_run_pipeline_tracker.py` | PRESENT (not read) |
| E1 | Defect hunt on the existing Run Pipeline | a defect file feeding the error register | PENDING as a standalone file |
| REG | Error register | `ERROR-REGISTER.csv`, `ERROR-REGISTER.md`, `scripts/program/error_register.py`, `tests/test_error_register.py` | PRESENT (not read) |
| COST | Actions and token budget | `COST-LEDGER.csv` | PRESENT (not read); absent at 16:09Z, landed by 16:14Z |
| PLAN | Plan adherence | `PLAN-OF-RECORD.md`, `scripts/program/check_plan_adherence.py` | PRESENT (not read) |
| DOC | Documentation | `DOC-CONTRACT.md`, `DOC-DRIFT.md` | PRESENT (not read) |
| AGENTCHK | Agent QA | `AGENT-QA-RUBRIC.md`, `scripts/program/check_agent_output.py`, `tests/test_check_agent_output.py` | PRESENT (not read) |
| ORCH | Fleet orchestration | `AGENT-ROSTER.md`, `HOW-TO-KEEP-ME-ON-TRACK.md`, `ORCHESTRATION.md` | PRESENT (not read) |
| REP (me) | Reporting mechanism and the reports | `REPORT-TEMPLATE.md`, `reports/`, `scripts/program/step_report.py`, `tests/test_step_report.py` | PRESENT |

Four roles are **queued on dependency and have produced nothing yet, by design**:
three research verifiers (they have no research to verify until R3, R4 and R5
land) and the error fixer (it has no defects to fix until E1's hunt and the
error register are populated).

## Evidence package

Quoted verbatim from `CLAUDE.md`, "Evidence package every task returns":

> 1. Changed files (path + purpose). 2. Commands executed verbatim with exit
> codes. 3. Test output (counts, failures, runtime). 4. `promote.py` result.
> 5. Pre-fix failing state of new tests (or why it can't be shown).
> 6. Remaining failures / limitations. 7. Out-of-scope discoveries — **reported,
> not fixed**. 8. Commit SHA + CI run URL.
> Missing items ⇒ the work is NOT VERIFIED.

### 1. Changed files (path + purpose)

Mine only. I touched no file owned by another agent.

- `docs/program/run-pipeline-v2/REPORT-TEMPLATE.md` — the fixed shape of a step
  report, including the verbatim CLAUDE.md evidence package and the mandatory
  "WHAT I DID NOT DO" section.
- `docs/program/run-pipeline-v2/reports/WAVE-1.md` — this report.
- `docs/program/run-pipeline-v2/reports/P0.1.md` — a scaffold of the first real
  step, produced by the generator against A1's `STEPS.yaml` as proof it works on
  real data. Every evidence slot is still an unfilled marker; the step is `not_started`.
- `scripts/program/step_report.py` — scaffolds a report, `--check`s one, and
  rolls seven days of reports into a build-programme digest.
- `tests/test_step_report.py` — 27 offline tests over all three modes and every
  failure mode.

### 2. Commands executed verbatim with exit codes

```
python3 -c "import yaml; print('yaml', yaml.__version__)"                  # exit 0 -> yaml 6.0.3
ruff check --select E9,F63,F7,F82 scripts/program/step_report.py tests/test_step_report.py   # exit 0
python3 -m pytest tests/test_step_report.py -q                             # exit 0
python3 scripts/program/step_report.py --scaffold P0.1 --today 2026-12-13   # exit 0
python3 scripts/program/step_report.py --check P0.1                        # exit 0
python3 scripts/program/step_report.py --weekly --today 2026-12-13          # exit 0
python3 scripts/program/step_report.py --scaffold P0.1                      # exit 2 ("--today" required)
python3 scripts/program/step_report.py --scaffold S1 --today 2026-12-13     # exit 2 (no STEPS.yaml at the time)
```

### 3. Test output (counts, failures, runtime)

```
$ python3 -m pytest tests/test_step_report.py -q
...........................                                              [100%]
27 passed in 0.42s
```

27 passed, 0 failed, 0.42 s. Offline: no network, no sleeps, no system clock in
any assertion (every date is passed as `--today`, M-69).

### 4. `promote.py` result

NOT RUN. `python3 evals/run_evals.py` plus `promote.py` is the full-suite gate
(~15 minutes of runner time, M-51) and this wave changed no application code, no
prompt, no eval registry and no fixture — nothing `promote.py` grades. It must
be run before this branch is pushed as a PR, by whoever pushes, together with
`scripts/gate/quick_gate.sh`. Treating that as done on my say-so would be
exactly the "looks right is not evidence" failure CLAUDE.md names.

### 5. Pre-fix failing state of new tests (or why it can't be shown)

The tests are new tooling, not a fix, so there is no pre-fix failure to show.
What is shown instead is that the guarantee is load-bearing: with the `--check`
TODO gate disabled (`if must_be_clean and todos:` -> `if False and todos:`),
`tests/test_step_report.py` went red on exactly the test that pins it —

```
FAILED tests/test_step_report.py::test_check_fails_a_shipped_step_whose_report_still_has_todos
1 failed, 25 passed in 0.45s
```

— and green again when the gate was restored. Five of the tests also
failed on their first real run and found two genuine defects in the generator: a
`relative_to(REPO_ROOT)` that raised `ValueError` for a cost ledger outside the
repo, and a dead assertion of my own in the slot test.

### 6. Remaining failures / limitations

- `promote.py` and `quick_gate.sh` have not been run on this branch (item 4).
- `--weekly` dates a report by the `scaffolded=` stamp written at scaffold time,
  not by when it was last edited. A report scaffolded eight days ago and filled
  in today falls outside the window. File mtime was rejected deliberately: it is
  not deterministic and would have made the tests clock-dependent (M-69).
- `--check` proves a report has no unfilled markers and keeps its "WHAT I DID NOT
  DO" section. It cannot tell whether what was written there is true. A slot
  filled with the word "done" passes.
- The cost section of `--weekly` guesses at `COST-LEDGER.csv`'s columns (any
  header containing usd / cost / minute / token / credit, skipping per-unit
  rates) because agent COST owns its schema. Run against the real ledger it
  reads 5 rows and sums `cost_usd` to 119.556, but two of those rows break an
  earlier row down ("of which: rounding waste"), so the sum **double-counts**.
  The digest says so on its own line; the ledger itself is the real total. A
  smarter sum needs COST's schema, not mine.
- `STEPS.yaml` is being written while this runs. The 15 phases / 50 steps figure
  is what the file held at 16:09Z, counted mechanically. I did not review it.
- No agent's output has been read or verified by me.

### 7. Out-of-scope discoveries — reported, not fixed

- **The evidence package in `CLAUDE.md` has EIGHT numbered items, not seven.**
  My brief called it "the seven-item evidence package" while listing eight in its
  own parenthetical. The template carries all eight, quoted verbatim, and
  `tests/test_step_report.py::test_the_real_template_carries_the_claude_md_evidence_package_verbatim`
  asserts the quote matches `CLAUDE.md` line for line, so a later edit to
  `CLAUDE.md` turns that test red rather than letting the template drift.
  Not fixed: I did not edit `CLAUDE.md` or the brief (R-C1).
- `pyyaml` is **not** in `requirements.txt` or `pyproject.toml`. It is in
  `CLAUDE.md`'s documented install line and is imported by
  `evals/tools/registry_lint.py`, `evals/tools/promote.py` and the sealed
  `scripts/gate/quick_gate.py`, so relying on it adds no dependency (R-C3) — but
  a production image built from `pyproject.toml` alone does not have it. That is
  M-20's shape. Not fixed: changing either file is a dependency change needing
  approval (R-C3), and nothing on the send path imports it.
- `ERROR-REGISTER.csv`, `ERROR-REGISTER.md` and `R1-codebase-inventory.md`
  appeared under `ls` but not in the same minute's
  `git ls-files --others --exclude-standard`. Concurrent writes, almost
  certainly. Flagged rather than explained, because I did not investigate
  another agent's files.

### 8. Commit SHA + CI run URL

Commit SHA: none. Nothing in this wave is committed; HEAD is still
`badfd52a0ad4ae488fd60b8896bc130a2c4defd7` and all of it sits untracked in the
working tree.
CI run URL: none. No push, so no run. Both are owed before any step is reported
DONE.

## What this changed for the owner

Nothing in the product changed; from now on every step of this build comes with
a one-page report in a fixed shape, and a step cannot be ticked off while its
report still has blanks.

## What the owner must decide or do next

Two things, both small:

1. Confirm that a report per step, in this shape, is what "one Agent Prepare
   report on every step" meant. If the owner wants something different, it is
   cheaper to change now than after fifty reports exist.
2. Nothing else is needed from the owner for the reporting mechanism. The
   decisions that block actual building are in `STEPS.yaml`'s `blocked_by`
   fields — founder spend on 3x lead data, a new job-posting provider (R-C3),
   the P7 product rule, LinkedIn reading (R-L3), and the legal questions on P13
   — and `--weekly` lists them.

## Next step

`P0.1` — Extract the four existing run steps behind one `PipelineStep` contract
and a registry, with `pipeline_run.run` as the orchestrator. Its report is
already scaffolded at `reports/P0.1.md` with every slot still unfilled.

## WHAT I DID NOT DO

- **No product code.** Not one line of Run Pipeline v2 was built in this wave.
  The reporting mechanism reports on building; it does not build.
- **Did not run the release gate.** No `quick_gate.sh`, no `full_gate.sh`, no
  `run_evals.py`, no `promote.py`. Reason: ~29 runner minutes per push are
  billed and the Actions budget has been exhausted twice already (M-51, M-36),
  and this wave changed nothing those gates grade. Consequence: the branch is
  unproven against the full suite, and that must happen before a PR.
- **Did not commit or push.** R-G3 wants a gate run before a push, and R-S3/R-S4
  keep merging to the owner's explicit request.
- **Did not read or verify any other agent's output.** The table above reports
  only whether a file exists. Reason: this is a report, and reporting another
  agent's findings as read would be the exact dishonesty the report exists to
  prevent. Consequence: the wave's research and defect work is unverified by me;
  the three queued research verifiers and AGENTCHK own that.
- **Did not build the product's P2 weekly update.** `--weekly` is a digest of
  the build, read from this repository, sending nothing to anyone. The Owner-
  and-Manager weekly update promised by P2 is application code and is not built.
  Stated at the top of `REPORT-TEMPLATE.md` so nobody later mistakes one for the
  other.
- **Did not back-fill reports for anything built before this wave.** Reason: no
  step of Run Pipeline v2 pre-dates it; the existing Run Pipeline's defects are
  E1's and REG's register, not a step report.
- **Did not wire `--check` into any gate, hook or CI workflow.** Reason: those
  files are sealed (R-G1) and a gate change is its own PR. Consequence: the
  guarantee only holds when somebody runs `--check`; nothing forces it yet. That
  wiring is a gate PR somebody must still ask for.
- **Did not add a dependency.** `pyyaml` was verified as already present and
  already imported by repo tooling before being relied on (R-C3).

<!-- step-report: id=WAVE-1 scaffolded=2026-12-13 status=planning_only -->
