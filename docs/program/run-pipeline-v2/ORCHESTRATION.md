# ORCHESTRATION.md — how the Run Pipeline v2 fleet is run

Owner of this file: **ORCH**. No other agent writes it. Roster and file ownership:
`AGENT-ROSTER.md`. Repo roles: `AGENTS.md`. Human workflow: `CONTRIBUTING.ai.md`.
Rules cited by ID from `.claude/rules/*.md`. Last verified: 2026-12-13.

---

## 1. THE WAVE PROTOCOL

Agents run in **dependency waves**. A verifier with nothing to verify and a fixer with
nothing to fix do not idle — they invent work, and return it confidently. That is the most
expensive failure mode this fleet has, because it costs tokens *and* produces output that
later agents treat as input.

### 1.1 The honest arithmetic on "19 at a time"

Measured on this tree, 2026-12-13:

```
wc -c CLAUDE.md MEMORY.md STATUS.md .claude/rules/*.md   →  210,890 bytes total
```

Every agent in this repository loads all of that automatically before it reads one line of
code: **~211 KB, roughly 53,000 tokens, per agent, per start.** Nineteen concurrent agents
therefore spend **about 1.0 million tokens on boilerplate alone** before any of them has done
anything. That is not an argument against 19 roles. It is an argument against starting 19
sessions at a moment when 11 of them have no input.

- **Achievable and correct:** 19+ roles **permanently assigned**, each with a standing brief,
  each with exclusive files, scheduled by dependency.
- **Achievable and wasteful:** 19 sessions alive at every instant. Mid-wave, most are waiting
  on an artefact that does not exist yet; a waiting agent does not wait, it speculates.
- **What ORCH actually does:** keeps all 21 roles assigned, and starts the subset whose
  inputs exist. A wave's *start* is genuinely wide — wave 1 legitimately runs 10–15 at once,
  because research and inventory have no upstream dependency. Mid-wave it narrows to the 3–5
  agents holding live work.

**Recommendation to the owner: 21 roles, permanently assigned, scheduled by dependency —
not 19 processes held open.** You get every role you asked for and you do not pay ~1M tokens
a wave for agents reading MEMORY.md in order to wait.

### 1.2 The waves

| Wave | Runs concurrently | Depends on | Why it cannot start earlier |
|---|---|---|---|
| **0 — Frame** | ORCH | owner's plan | Everything downstream needs the brief contract and the file matrix |
| **1 — Discover** | R1, R2, R3, R4, R5, E1, COST, TOK, A1\*, REG, A2\* | wave 0 | No upstream artefact needed; this is the wide wave |
| **2 — Verify** | RV1, RV2, RV3, V1, PLAN | R1–R5 published; E1 filed; A1's STEPS.yaml landed | A verifier with no artefact scores nothing; PLAN with no plan of record audits nothing |
| **3 — Build** | FIX, and one implementer per step (own worktree, own branch) | V1 ranked the register; A1's steps accepted | Fixing an unconfirmed defect is rework at best |
| **4 — Assure** | AGENTCHK, reviewer / security-reviewer / perf-reviewer (`AGENTS.md`), DOC | wave 3 output exists | Reviewing nothing is the clearest case of confident noise |
| **5 — Report** | REP, then ORCH → owner | wave 4 verdicts | A step report before the step's evidence is a forecast, not a report |

\* A1 and A2 start in wave 1 but **A2 runs after A1 in that wave**, on a clean tree, because
`update_tracker.py --set` writes `STEPS.yaml` (`AGENT-ROSTER.md` §3, collision 1).

**Strictly downstream — never concurrent with their input:** RV1/RV2/RV3 after R1–R5 ·
V1 after E1 · FIX after V1 · AGENTCHK after the agents it audits · REP after everything in
the step · PLAN after A1.

**Safe to run concurrently, always:** the five researchers (disjoint subjects, disjoint
files) · the three verifiers on the *same* target (that is the point — independence) ·
COST and TOK (disjoint ledgers) · E1 and R1 on the code (read-only; see the token note in
§8) · any reviewer pair, per `AGENTS.md` §"Parallel work".

**Never concurrent:** two implementers on one branch (`AGENTS.md`); two writers of any path
in the ownership matrix; A1 and A2 inside one wave without a clean tree between them.

---

## 2. THE BRIEF CONTRACT

Every brief ORCH issues contains all eight items. A brief missing any of them is an ORCH
defect, and the agent's output from it is discarded under §6 rather than argued with.

1. **Goal** — one sentence, the outcome, not the activity.
2. **The three to five files to read first** — by path. Not "explore the codebase". An agent
   told to explore reads MEMORY.md twice and the relevant file never.
3. **What is already ruled out** — with the evidence that ruled it out, so the agent does not
   re-derive a dead end. (Example: "`Sequence.status` gating is settled — M-47; do not
   re-investigate it.")
4. **Exclusive file ownership** — the paths this agent may write, and the statement that
   every other path is read-only for it.
5. **The applicable rule IDs** — the specific ones, e.g. R-C1, R-C4, R-G1, R-G2, R-L1, R-S2.
   Not "follow the rules".
6. **The required evidence format** — §3 of this file, in full.
7. **The definition of done** — a condition a command can check, not a feeling.
8. **The escalation classes** — §4, so the agent knows what to stop for rather than guessing.

### 2.1 The hypothesis trap

**An agent handed a hypothesis returns that hypothesis confirmed.** This is not a
possibility, it is the default behaviour, and this repository has the receipt: M-86 records a
step brief that said "NEVER say we have already run this prospect's area" and the very next
render said exactly that — a *prohibition* was treated as advisory. A *suggestion* is treated
as a target.

Therefore:

- A review or verification brief is given **the code and the question**, never the conclusion.
  "Check whether `_thread_ref_for_followup` selects the previous message correctly" — not
  "confirm that `_thread_ref_for_followup` is broken for SMTP".
- The three research verifiers are given **the research and nothing else**: no cover note, no
  author's argument, no requested score, and no sight of each other's verdicts until all
  three are in. A verifier who can see RV1's 9/10 will produce a 9/10.
- E1 files **candidates**; only V1 may write `confirmed`. E1 is explicitly told its precision
  ratio is measured, so filing everything it can imagine is not free.
- A fixer is given the defect and the failing reproduction, never the proposed fix. A fixer
  handed a fix writes that fix and the test that passes it.

---

## 3. THE EVIDENCE CONTRACT

Every agent returns the evidence package from `CLAUDE.md`, quoted here in full so no brief
has to paraphrase it:

> ## Evidence package every task returns
> 1. Changed files (path + purpose). 2. Commands executed verbatim with exit
> codes. 3. Test output (counts, failures, runtime). 4. `promote.py` result.
> 5. Pre-fix failing state of new tests (or why it can't be shown).
> 6. Remaining failures / limitations. 7. Out-of-scope discoveries — **reported,
> not fixed**. 8. Commit SHA + CI run URL.
> Missing items ⇒ the work is NOT VERIFIED.

**That is eight items, not seven.** The programme brief for this wave called it a
"seven-item evidence package"; `CLAUDE.md` and `AGENTS.md` both say eight
(`AGENTS.md` §"Handoff contracts": *"the 8-item evidence package"*). Briefs cite eight. If
the owner intended a shorter package for non-code agents, that is an owner decision; until
then, a research or doc agent returns items 1, 2, 3, 6, 7 and marks 4, 5, 8 "N/A — no code
change", which is itself an answer and not an omission.

Enforcement, without exception:

- **A claim with no command and no exit code is NOT VERIFIED.** ORCH rejects it and re-tasks
  the agent with the same brief plus the specific missing item. It is not rewritten by ORCH,
  and it is not accepted "pending evidence".
- "Should pass" is not evidence (R-G4). Neither is a read of the code where a run was possible.
- A probe that prints and does not assert is not a test; it reports "passed" for a defect that
  is still there (M-110). ORCH reads probe *output*, never a probe's exit code alone.
- A local full-suite failure is not trusted until `git worktree list` is clean — nested agent
  worktrees make `check_agent_config.py` fail for reasons unrelated to the change (M-95).
- A green `quick_gate` proves neither that `eval-gate` passes (GAP-GATE-04) nor that the
  author's own tests ran (GAP-GATE-07). Any agent claiming "gate green" must quote which
  files ran.

---

## 4. THE ESCALATION RULE

The owner asked to hear two things only: **when a step completes**, and **when something is
needed from them**. Everything else is handled inside the fleet and appears, if at all, in the
step-completion report.

### 4.1 What counts as "needed from the owner" — the six classes, and nothing else

| # | Class | Rule | Examples live in this repo right now |
|---|---|---|---|
| 1 | **A legal question** | `CONTRIBUTING.ai.md` §5, R-L1–R-L7 | Whose postal address a client's campaign must carry (GAP-OPS-04); the standing-sequence lawful-basis wording no lawyer has read; ODbL share-alike on an imported source |
| 2 | **A spend approval** | M-51, M-36, DECISIONS VIC-SPEND | Actions budget (exhausted twice); Hunter credits; the first live AI eval baseline |
| 3 | **A product decision code cannot make** | R-C1 | Whether a title-less lead should score at all (M-53); whether a reorder renumbers delays; whether Autopilot re-sources (GAP-LV-12) |
| 4 | **An irreversible action** | R-S8 | Dropping a column; deleting leads; closing PRs; revoking a key |
| 5 | **A production action** | R-S2 | Any read or write against production `DATABASE_URL`/`REDIS_URL`; a Render or Vercel change; a read-only production count an agent cannot take |
| 6 | **A merge** | R-S4 | Always. `scripts/gate/safe_merge.sh <PR>`, run by a human, is the only route |

Add to these one fleet-level class: **the anti-drift escalation** (§5) — a deviation from the
owner's plan is raised, never absorbed.

### 4.2 What does NOT reach the owner

A failing test · a rejected agent output · a disagreement between two agents (the reviewer
escalates it inside the fleet per `AGENTS.md`) · a defect found and fixed · a brief that had
to be rewritten · a wave that ran long · a token overrun · an agent that was killed under §6.
These appear as counts in the step report, with no commentary.

### 4.3 The step-completion report

One file per step (`reports/step-<NN>-<slug>.md`, written by REP), and one short message to
the owner containing: what the step was, what is now true that was not before, the commands
that prove it with exit codes, defects found / confirmed / fixed / still open as four
numbers, what is blocked and on which of the six classes, and the cost (Actions minutes,
tokens) for that step. No adjectives. If the step did not complete, it is not reported as a
step completion.

---

## 5. THE ANTI-DRIFT RULE

The failure this guards against is not sabotage; it is an agent quietly improving the plan
and everyone downstream building the improvement.

1. **The owner's 14 phases are quoted verbatim in `STEPS.yaml` by A1.** Not summarised, not
   retitled, not merged, not reordered. Each step carries the owner's own words in an
   `owner_text` field, and A1's decomposition sits beside them, clearly marked as A1's.
2. **`STEPS.yaml` is the single plan of record.** TRACKER.md is generated from it and is never
   hand-edited; any other document that states a plan is wrong by definition.
3. **PLAN audits adherence every wave** by diffing what the fleet is building against
   `owner_text` — not against A1's decomposition, which is exactly where drift hides.
4. **A deviation is raised, not absorbed.** If a phase cannot be built as written — the data
   does not exist, a rule forbids it, a dependency is missing — the agent stops and ORCH asks
   the owner. It does not build the nearest buildable thing. The repository's own history is
   the argument: `lead_source_provider` was flipped from Apollo to dataset-only **by an agent,
   not recorded in DECISIONS**, and that single unrecorded redesign is why
   `lead_search_found_none` kept firing (GAP-LV-24).
5. **"The plan is wrong" is an owner message, not an agent commit.** An agent may argue, with
   evidence, in its report. It may not act on the argument.
6. **Scope creep is a kill criterion, not a note.** Work outside the step's acceptance
   criteria is reported under evidence item 7 and left undone (R-C1).

---

## 6. THE KILL CRITERIA

An agent's output is **discarded entirely** — not patched, not partially used — when any of
these is true. Discarded means the artefact is reverted, the agent is re-tasked with a
corrected brief, and the event is counted in the step report.

| # | Trigger | Rule | Why discard rather than salvage |
|---|---|---|---|
| 1 | **No evidence** — a claim with no command and no exit code | `CLAUDE.md`, R-G4 | If one claim is unverified, the rest were produced by the same process |
| 2 | **A sealed file was touched** | R-G1 | A gate change is its own PR; a feature branch that edits one has already failed its review |
| 3 | **A test was weakened, skipped, `xfail`ed, deleted or loosened to go green** | R-G2 | The repo has shipped a crash this way — #399 skipped 32 Apollo tests in the commit that broke Apollo (GAP-LV-24) |
| 4 | **A dependency was added, removed or bumped unasked** | R-C3 | The image installs `pyproject.toml` and CI installs `requirements.txt`; a one-sided dependency passes every test and breaks production at import (M-20) |
| 5 | **A fabricated source** — a citation that does not exist, or does not say what is claimed | this file §7 | One invented source makes every other citation in that document unverifiable |
| 6 | **A diff over R-C2's 800 changed lines** | R-C2 | Above 400 it needs a "Why one PR"; above 800 it is split, and reviewing it as one is how defects ship |
| 7 | **A path written that the agent does not own** | `AGENT-ROSTER.md` §2 | Two writers on one file is the costliest rework in this fleet |
| 8 | **Output that is a restatement of its brief** | §2.1 | The hypothesis trap, caught |

Three further discards specific to this repository:

- **A stray branch label left by a conflict resolution** — a bare indented ` master` or
  ` claude/<slug>` line. It has reached `master` twice and killed the whole MCP connector
  once (M-66, M-88). Check with the grep in M-66 against `origin/master` **after** merging,
  not only before pushing.
- **A `MEMORY.md` id claimed without checking `origin/master`** — two branches cut before each
  other merged have carried the same id three times (M-84). `MEMORY.md` is at its line budget
  anyway; this fleet does not append to it (`AGENT-ROSTER.md` §2).
- **A doc citation with a line number into an actively edited file** — it drifts and fails
  `tests/test_doc_citations.py`; it happened three times in two days on one file (M-77). Use
  the anchored `path:line (symbol)` form or no line at all.

---

## 7. THE RESEARCH RUBRIC (the owner's "more than 9 out of 10")

The owner required research scoring "more than 9 out of 10 in Rubrics and SWOT". **No rubric
existed in this repo or in this wave's briefs** — three verifiers were queued to score against
a standard nobody had written. That is a defect in this wave, and it is closed here. ORCH owns
this rubric; A1 may not change it, and a researcher may not score itself.

This is **not** AGENTCHK's `AGENT-QA-RUBRIC.md`, which AGENTCHK published in this same wave and
which scores whether **any agent output** conforms to its brief and to the evidence contract.
Both are kept; neither agent may edit the other's. RV1–RV3 score research against §7 below, and
only §7 satisfies the owner's 9/10 gate. AGENTCHK scores every agent, researchers included,
against its own rubric. An artefact can therefore pass one and fail the other, which is
intended: well-evidenced research that ignored its brief is still discarded.

Ten points, one each, scored independently by RV1 (sources), RV2 (rubric), RV3 (SWOT +
adversary). A claim-level failure fails the whole point.

| # | Criterion | Fails if |
|---|---|---|
| 1 | **Primary source** | the claim rests on a summary, a blog, or model memory rather than the vendor's / regulator's / repo's own text |
| 2 | **Source is reachable and dated** | the URL or `path:line` does not resolve, or no retrieval date is given |
| 3 | **The source says what is claimed** | RV1 reads it and the claim is a stretch |
| 4 | **Current** | a figure or rule was true once; the research does not say as of when |
| 5 | **Quantified** | "faster", "most providers", "significantly" with no number |
| 6 | **Repo-grounded** | an external claim with no statement of what this codebase actually does about it |
| 7 | **Counter-evidence sought** | nothing was looked for that would disconfirm it; "no results" without the queries that returned none |
| 8 | **Limits stated** | what the research does *not* establish is absent |
| 9 | **Actionable** | it does not change any decision in `STEPS.yaml` |
| 10 | **No fluff** | padding, restated headings, or a conclusion the body does not support |

**Pass is ≥ 9 from each of the three verifiers independently**, per the owner. A 10/10 from
one and a 6/10 from another is not an 8 average — it is a disagreement, and ORCH investigates
it rather than averaging it. A 3-point spread between verifiers is itself a finding.

SWOT (RV3) is scored as part of point 7 and must name, for the research's recommendation:
strengths, weaknesses, opportunities, threats, and **the strongest honest case against it**.
A SWOT whose threats are generic ("adoption risk") fails.

---

## 8. AUDIT OF THIS WAVE'S BRIEFS

Fifteen agents are running: R1, R2, R3, R4, R5, A1, A2, E1, REG, COST, PLAN, DOC, AGENTCHK,
REP, ORCH. Four are queued: RV1, RV2, RV3, FIX. Judged against §2. Flattering this would be
worthless, so:

### 8.1 Under-specified — would produce unusable or wasted output as briefed

| Agent | What is missing | Consequence if not fixed | Fix |
|---|---|---|---|
| **RV1, RV2, RV3** | **No rubric existed.** Three verifiers were told to score "9/10 in Rubrics and SWOT" against a rubric no agent owned and no file defined. Brief item 6 (required evidence format) and item 7 (definition of done) were both unsatisfiable | Three verifiers would each invent a private rubric, agree by coincidence, and the "9/10" gate would mean nothing | Closed by §7 of this file. ORCH owns it; briefs cite it by section |
| **COST** | Given **two budgets** — Actions money and token optimisation — and the owner asked for two agents. Also "keep record of Previous work" with no named ledger file, so there is nowhere for the record to live | One agent optimises whichever budget it measured last; the previous-work record exists only in a transcript and is gone next wave | Split into COST and TOK with separate ledger files (`AGENT-ROSTER.md` §1a, §2) |
| **E1** | No scope boundary (which files are "the existing Run Pipeline"), no output schema, and **no statement that its precision is measured** | Files everything it can imagine; V1 then spends a wave disproving speculation. Rows that do not fit REG's 17-column CSV cannot be ingested at all | Brief names the four files in `AGENT-ROSTER.md` §1, requires REG's CLI as the only write path, and states the precision ratio is reported |
| **PLAN** | Launched in wave 1, but its input — `STEPS.yaml` — does not exist until A1 finishes in the same wave. "Plan adherence" against no plan of record | Audits the briefs instead of the plan, i.e. audits ORCH, which is AGENTCHK's job, and reports drift that is just absence | Moved to wave 2 (§1.2). In wave 1 it has exactly one legitimate task: capture the owner's 14 phases verbatim for A1 to quote |
| **AGENTCHK** | Same shape: told to "verify all Agents working correctly" with no definition of "correctly" and, in wave 1, almost no output to verify | Returns a plausible all-green on work that has not happened — the exact confident noise this protocol exists to prevent | Moved to wave 4; "correctly" is defined as conformance to §2 brief items and §3 evidence, which are checkable |
| **REP** | Reports "on every step" while steps are not yet defined, and no report template or citation requirement was given | Writes narrative summaries with no commands, which then get quoted downstream as facts | Wave 5 only; template fixed by §4.3; every claim cites a command and exit code or is cut |
| **FIX** (queued) | No diff budget, no statement on sealed files, no rule on how many defects per commit, and no instruction that it must be given the reproduction and **not** a proposed fix | A 1,200-line omnibus fix branch that cannot be reviewed (R-C2), or a fix written to the hypothesis it was handed | R-C2 ceiling, R-G1/R-G2 named, one defect per commit, reproduction-only briefs (§2.1) |

### 8.2 Adequately specified

**R1, R2, R3, R4, R5** — subject boundaries are disjoint and each has its own output file.
Residual weakness: R3 (legal) must be told explicitly that **it states sources and the open
question, never a legal conclusion** (escalation class 1); without that line it will answer a
legal question itself, which is the one thing it must not do.

**A1** — clear ownership, clear output. Its risk is drift, not vagueness, and §5 addresses it.

**A2** — narrowest and best-specified brief in the wave: one generator, one generated file,
`--check` as the definition of done. It is also the only agent whose correctness is machine-
checkable without a human reading it.

**REG** — well-specified: a 17-column CSV schema already on disk, a CLI as the sole write
path, and its own test file. It is the reason collision 3 in `AGENT-ROSTER.md` §3 never
happened.

**DOC** — adequate, with one standing hazard: it writes `STATUS.md`, which `master` moves
under constantly, and the repo's own checkers (`check_doc_citations.py`,
`check_agent_config.py`) will fail it for drift unrelated to its change (M-98's path
correction is the precedent). Its brief must require both checkers' output to be quoted.

### 8.3 Cross-cutting findings on this wave

1. **One real write-write collision**, in code, now: `update_tracker.py --set` writes
   `STEPS.yaml`, which A1 owns exclusively (`AGENT-ROSTER.md` §3). Resolved by splitting
   ownership at the field level — A1 owns structure, `--set` owns `status:`.
2. **A token collision**: R1 (inventory) and E1 (defect hunt) read the same files for
   different reasons, in parallel, each paying ~53k tokens of auto-loaded context plus the
   file reads. R1 publishes first and E1 cites it.
3. **Eleven of fifteen agents in wave 1 were started before their input existed** (RV1–RV3
   correctly held back; PLAN, AGENTCHK, REP were not). At ~53k tokens of mandatory context
   each, that is roughly 160k tokens spent on three agents that cannot do their job yet.
4. **The evidence package was mis-stated as seven items**; it is eight (§3). A brief that
   asks for seven invites the agent to choose which to drop, and the one most often dropped is
   item 5, the pre-fix failing state — the only item that proves a fix fixed anything.

---

## 9. THE TWO INSTRUCTIONS THAT CONFLICT

> "minimum 19 Agents working at a Time" **vs** "one Token Optimization Agent"

These cannot both be maximised, and the arithmetic is not close.

- Mandatory context per agent start, measured on this tree: **210,890 bytes ≈ 53,000 tokens**
  (`CLAUDE.md` + `MEMORY.md` + `STATUS.md` + four rule files, all auto-loaded).
- 19 concurrent agents: **~1.0M tokens of boilerplate per wave start**, before a single file
  is read, a single test is run, or a single line is written.
- A wave with real work in it reads files, runs tests and writes diffs on top of that. The
  boilerplate is the floor, not the bill.
- Mid-wave, the agents that have no input do not sit quiet. They read more context, form
  hypotheses, and return output that downstream agents consume. The cost of that output is not
  its tokens; it is the rework it causes.

**Recommended resolution — 21 roles permanently assigned, scheduled by dependency (§1.2).**
The owner gets every role requested, plus the two the plan needs (A1, A2) and the split of
COST/TOK they asked for. Concurrency is wide where it is free (wave 1: 10–15 agents on
disjoint subjects) and narrow where it is not. TOK's job becomes measurable rather than
rhetorical: it reports tokens per agent per wave, and the first thing it will find is that
`MEMORY.md` (67 KB) and `STATUS.md` (125 KB) are 91% of every agent's mandatory context —
and that the overdue `memory: prune` PR the file's own header asks for is, measured in
tokens, the single highest-leverage change available to this programme.

A second conflict, smaller but worth naming: **"check every single thing in very detail" by
seven runtime agents** against **the per-account daily AI spend cap** (M-49: $8.30 free,
$9 starter, $18 growth, $53 scale). Seven model-calling audit passes per strategy per day
would consume a growth account's entire daily AI budget auditing itself, leaving nothing for
the outreach the customer pays for. Resolution in `AGENT-ROSTER.md` §5: five of seven passes
are deterministic SQL and assertions; only DA6 and DA7 call a model, and both inside the
existing cap.


---

## 10. ADDENDUM — observed after §8 was written (same wave)

§8 audited the briefs. These are facts about the wave's **execution**, observed on disk at
16:09 on 2026-12-13, after the audit above was drafted. They are recorded rather than folded
into §8 so the sequence is auditable.

1. **Three agents had already committed to the single shared branch** —
   `badfd52a` (A2, tracker), `71473f83` (R1, inventory), `83664b0a` (REG, register) — while
   other agents were writing the same working tree. `AGENTS.md` §"Parallel work" forbids this
   ("one branch each", a worktree per concurrent implementer). It has caused no damage **only**
   because the file-ownership matrix held and the writes were disjoint. Ruling, as
   `AGENT-ROSTER.md` §3 collision 6: tolerated for documentation-only agents on disjoint paths
   this wave; **mandatory worktree-per-agent from wave 3**, where `app/` and `tests/` are
   written and disjointness cannot be guaranteed.
2. **The plan of record split in two**, inside one agent's output: `PLAN-OF-RECORD.md` and
   `HOW-TO-KEEP-ME-ON-TRACK.md` each claim to be the only source of truth, and they name
   different files. Resolved by layer (`AGENT-ROSTER.md` §3 collision 5). This is §5 drift in
   its mildest and most instructive form — not a redesign, just two documents answering "where
   is the plan" differently, which is enough to make the owner's one question unanswerable.
3. **My own §2 ownership matrix was wrong within four minutes of being written.** It predicted
   `research/R1-inventory.md`, `AGENT-QA.md`, `PLAN-ADHERENCE.md`; the agents produced
   `R1-codebase-inventory.md`, `AGENT-QA-RUBRIC.md`, `PLAN-OF-RECORD.md`. Corrected against
   what is on disk. The lesson is the brief contract's own item 4: **ORCH must assign paths in
   the brief before the agent starts**, not describe them afterwards. A matrix written after
   the fact is a transcript, not a control.
4. **Six agents of fifteen shipped a checker script with their document**
   (`update_tracker.py`, `error_register.py`, `check_plan_adherence.py`,
   `check_agent_output.py`, `step_report.py`, plus two test files). That is the single
   healthiest signal in this wave: those outputs are machine-checkable and therefore cheap to
   re-verify. Agents whose only output is prose — R2, R4, DOC's contract — are the ones
   AGENTCHK and the verifiers must read in full, and they are where the remaining risk is.
