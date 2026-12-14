# AGENT-ROSTER.md — Run Pipeline v2 fleet

Owner of this file: **ORCH** (fleet orchestrator). No other agent writes it.
Last verified: 2026-12-13. Branch: `claude/wonderful-cori-7s8s3s`.

This file extends, and does not replace, `AGENTS.md` (the repo's standing roles) and
`CONTRIBUTING.ai.md` (the human+AI workflow). Where a role here matches a repo role, the
repo role's `.claude/agents/<name>.md` definition and its enforced `tools:` line still
govern. Rules are cited by ID from `.claude/rules/*.md`.

---

## 0. The distinction that decides whether this programme produces anything

There are **two fleets** in this document and they are not the same kind of thing.

| | **BUILD fleet** (sections 1–4) | **RUNTIME daily audit** (section 5) |
|---|---|---|
| What it is | Claude Code sessions, running now, on a branch | A **software feature to be built**: Celery beat job + services + a report email |
| Where it lives | `.claude/agents/`, agent briefs, this document | `app/services/strategy_audit/`, `app/workers/`, a migration, tests |
| Who "runs" it | A person starting agents | `celery beat`, once a day, per strategy, with no human present |
| What it produces | Code, docs, a register, reports to the owner | A rendered audit report mailed to the account manager |
| Cost | Tokens and Actions minutes | AI spend against `max_ai_spend_usd_per_day` (M-49) and the account's plan |
| Fails how | A brief is vague and an agent returns confident noise | It silently stops like every other beat job has (M-38, GAP-LV-07) |

**Conflating them is the single easiest way for this programme to produce nothing.** The
owner's phrase "a Very Strict Daily audit must run on every Strategy by minimum 7 Agents"
describes a **product feature**. It is not satisfied by starting seven Claude sessions. If
seven Claude sessions audit the strategies once, the owner has a one-off report and no
feature; the next day there is nothing. Section 5 specifies it as a feature with a spec file
(R-C6), a migration, and tests — the same as any other Vectorae feature — and the BUILD
fleet is what constructs it.

A second, blunter point: the runtime "agents" are **passes over the data**, not model calls
per strategy per check unless a check genuinely needs judgment. Seven model-calling agents
per strategy per day is the fastest way to pin an account to its daily spend cap and have
the audit itself stop the product from working. Deterministic checks are code; only the
narrative report needs a model.

---

## 1. BUILD fleet — the roster

21 roles, all permanently assigned. Scheduling by dependency wave is `ORCHESTRATION.md` §1.

| id | Role | Maps to repo role | Owns (the judgment) | Input | Output | Hands off to | How its own work is checked |
|---|---|---|---|---|---|---|---|
| **ORCH** | Fleet orchestrator | — (new) | Wave scheduling, brief contracts, kill decisions, what reaches the owner | Every agent's evidence package | Briefs; owner escalations; step-completion sign-off | Owner | REP cross-reads ORCH's step reports against REG and TRACKER; a discrepancy is an ORCH defect |
| **A1** | Architect / plan of record | `planner` | The 14 phases **verbatim**, step decomposition, dependencies, acceptance criteria | Owner's plan text; R1 inventory | `STEPS.yaml` | A2, PLAN, REP, all implementers | PLAN diffs STEPS.yaml against the owner's verbatim text; any paraphrase is an A1 defect |
| **A2** | Tracker automation | `implementer` | The generator that turns STEPS.yaml into a tracker; never the content | `STEPS.yaml` | `update_tracker.py`, `TRACKER.md` (generated), its tests | REP, DOC | `--check` must exit 0 on a clean tree; its own tests run in the offline suite (R-G6) |
| **PLAN** | Plan-adherence auditor | `reviewer` | "Is the fleet still building the owner's plan, or a plan it invented?" | `STEPS.yaml`, every agent's output, owner's verbatim text | `PLAN-ADHERENCE.md` | ORCH (escalation) | AGENTCHK re-reads one PLAN verdict per wave against the same source text |
| **DOC** | Documentation keeper | `docs-keeper` | Spec files, `STATUS.md` rollup lines, doc-citation health | Merged changes; REP reports | `docs/features/run-pipeline-v2*.md`; STATUS.md edits | ORCH | `scripts/agent/check_doc_citations.py` + `check_doc_sync.py` green, output quoted |
| **E1** | Defect hunter | `reviewer` | Finding candidate defects in the existing Run Pipeline — **candidates only** | `app/services/pipeline_run.py`, `app/api/*run*`, `app/workers/lead_tasks.py`, `outreach_tasks.py` | Rows appended to the register via REG's CLI | V1 (via REG) | V1 rejects any row with no reproduction; E1's precision ratio (confirmed / filed) is reported each wave |
| **V1** | Defect verifier & prioritiser | `reviewer` | Is it real, is it still unfixed on `origin/master` today, what does it cost, which first | E1 rows + the code | `severity`, `confidence`, `proof`, priority rank written to register fields | FIX (via REG) | FIX rejects a row whose `proof` does not reproduce; a non-reproducing row is a V1 defect, not a FIX excuse |
| **FIX** | Error fixer | `implementer` | The code change, test-first, one defect per commit | Register rows `status=confirmed`, ranked | Code + tests + 8-item evidence package | `reviewer`/`security-reviewer` per AGENTS.md, then human merge (R-S4) | Pre-fix failing output is mandatory (evidence item 5); no red-to-green proof ⇒ rejected |
| **AGENTCHK** | Agent QA | `reviewer` | "Is each agent doing its actual job, or producing plausible output?" | Every agent's output + its brief | `AGENT-QA.md` | ORCH | ORCH samples one AGENTCHK verdict per wave and re-derives it; AGENTCHK does not audit itself |
| **REP** | Step reporter | — (new) | One report per completed step, owner-readable | `TRACKER.md`, register, agent evidence | `reports/step-<NN>-<slug>.md` | ORCH → owner | Every claim must cite a command and exit code; ORCH rejects a report that summarises without citing |
| **REG** | Error registrar | — (new) | The record: who found what, when, severity, who introduced it, fixed or not, re-assignment | E1, V1, FIX, AGENTCHK writes | `ERROR-REGISTER.csv`, `ERROR-REGISTER.md`, `error_register.py` | V1, FIX, REP | Its own tests; CSV must round-trip; an open row older than one wave is escalated by REG itself |
| **R1** | Researcher: codebase inventory | — (new) | What exists in this repo today for Run Pipeline — facts from files, not memory | The repo | `research/R1-inventory.md` | A1, E1, RV1–RV3 | Every claim carries `path:line`; a claim with no path is struck |
| **R2** | Researcher: deliverability | — (new) | External deliverability facts (SPF/DKIM/DMARC, ramp rates, provider limits) | Primary sources only | `research/R2-deliverability.md` | A1, RV1–RV3 | Rubric ≥ 9/10 from 3 verifiers; a secondary-source-only claim fails |
| **R3** | Researcher: legal | — (new) | CAN-SPAM / GDPR / CASL / PDPA facts bearing on the plan | Statute and regulator text | `research/R3-legal.md` | A1, RV1–RV3, owner escalation | Same rubric; **R3 never states a legal conclusion** — it states sources and the open question for the lawyer |
| **R4** | Researcher: technical feasibility | — (new) | Can this stack do it; what it costs; what breaks | Repo + vendor docs | `research/R4-feasibility.md` | A1, RV1–RV3 | Same rubric; a cost figure needs the vendor's own page, dated |
| **R5** | Researcher: prior art | — (new) | How this is already solved, in this repo and outside | Repo history + external | `research/R5-prior-art.md` | A1, RV1–RV3 | Same rubric; "nobody does this" requires the searches that found nothing |
| **RV1** | Research verifier (sources) | `reviewer` | Does every cited source exist and say what is claimed | R1–R5 output | `research/verdicts/RV1-<target>.md` | ORCH | RV2/RV3 independently score the same target; a 3-point spread is an ORCH investigation |
| **RV2** | Research verifier (rubric) | `reviewer` | Rubric scoring, 0–10, per `ORCHESTRATION.md` §7 | R1–R5 output | `research/verdicts/RV2-<target>.md` | ORCH | as above |
| **RV3** | Research verifier (SWOT + adversary) | `reviewer` | SWOT and the strongest case **against** the research | R1–R5 output | `research/verdicts/RV3-<target>.md` | ORCH | as above |
| **COST** | Actions-spend researcher | — (new) | GitHub Actions minutes: what this fleet spends and how to spend less | `gh api` run data; M-36, M-51 | `COST-LEDGER.md`, `scripts/program/actions_cost.py` | ORCH | Every figure re-derivable from a quoted `gh api` command |
| **TOK** | Token optimisation | — (new) | Token spend per agent per wave; brief and context diet; the previous-work ledger | Agent transcripts' own reported usage; prior waves | `TOKEN-LEDGER.md` | ORCH | A recommendation must name the wave it was learned from and the measured delta |

**Count: 21 BUILD roles** (ORCH, A1, A2, PLAN, DOC, E1, V1, FIX, AGENTCHK, REP, REG,
R1–R5, RV1–RV3, COST, TOK). That satisfies "minimum 19 Agents" as **roles permanently
assigned**, not as 19 processes burning tokens at every instant. See `ORCHESTRATION.md` §1
and §8 for why, with numbers.

### 1a. COST and TOK are two roles, not one

The owner asked for "one Agent Research and save GitHub actions money" **and** "one Token
Optimization Agent", and said both must "keep record of Previous work and according to that
improve next work". The current wave gave both jobs to one agent, `COST`. That is
defensible — the ledgers are both "what did we burn" — but they measure different, unrelated
budgets: Actions minutes are billed by GitHub per push (M-51: ~29 runner minutes a push,
twice at merge) and are what exhausted the budget twice (M-36); tokens are billed per agent
turn and are what "19 at a time" spends. One agent holding both ledgers will optimise the one
it measured most recently. They stay separate roles with separate ledger files.

---

## 2. File-ownership matrix — exclusive, collision-free

Two agents writing one file is the failure mode that wastes the most tokens and causes the
most rework. Every path below has **exactly one** writer. Anything not listed is written by
nobody in this fleet without an ORCH brief amendment.

| Path | Sole writer | Everyone else |
|---|---|---|
| `docs/program/run-pipeline-v2/AGENT-ROSTER.md` | ORCH | read-only |
| `docs/program/run-pipeline-v2/ORCHESTRATION.md` | ORCH | read-only |
| `docs/program/run-pipeline-v2/STEPS.yaml` — **structure** (phases, steps, deps, verbatim owner text, acceptance criteria) | A1 | read-only |
| `docs/program/run-pipeline-v2/STEPS.yaml` — the `status:` field of a step | **A2's `update_tracker.py --set` only** | nobody hand-edits it |
| *(STEPS.yaml appears twice above on purpose: ownership is split by field, not by file — the only such split in this fleet. Every other path has one writer for the whole file.)* | | |
| `docs/program/run-pipeline-v2/TRACKER.md` | A2's generator (generated; never hand-edited) | read-only |
| `scripts/program/update_tracker.py` | A2 | read-only |
| `tests/test_tracker.py` | A2 | read-only |
| `docs/program/run-pipeline-v2/ERROR-REGISTER.csv` | REG's CLI only (`error_register.py`) | E1/V1/FIX write **through the CLI**, never with an editor |
| `docs/program/run-pipeline-v2/ERROR-REGISTER.md` | REG's generator (generated) | read-only |
| `scripts/program/error_register.py` | REG | read-only |
| `tests/test_error_register.py` | REG | read-only |
| `docs/program/run-pipeline-v2/PLAN-OF-RECORD.md` | PLAN | read-only |
| `docs/program/run-pipeline-v2/DRIFT-LOG.md` | PLAN | read-only |
| `docs/program/run-pipeline-v2/HOW-TO-KEEP-ME-ON-TRACK.md` | PLAN | read-only |
| `scripts/program/check_plan_adherence.py` | PLAN | read-only |
| `docs/program/run-pipeline-v2/AGENT-QA-RUBRIC.md` | AGENTCHK | read-only |
| `docs/program/run-pipeline-v2/AGENT-QA-LOG.md` | AGENTCHK | read-only |
| `scripts/program/check_agent_output.py`, `tests/test_check_agent_output.py` | AGENTCHK | read-only |
| `docs/program/run-pipeline-v2/COST-LEDGER.md`, `scripts/program/actions_cost.py` | COST | read-only |
| `docs/program/run-pipeline-v2/TOKEN-LEDGER.md` | TOK | read-only |
| `docs/program/run-pipeline-v2/reports/*.md` | REP (one file per step; never rewrites a published one) | read-only |
| `docs/program/run-pipeline-v2/REPORT-TEMPLATE.md`, `scripts/program/step_report.py`, `tests/test_step_report.py` | REP | read-only |
| `docs/program/run-pipeline-v2/DOC-CONTRACT.md`, `docs/program/run-pipeline-v2/DOC-DRIFT.md` | DOC | read-only |
| `docs/program/run-pipeline-v2/R1-codebase-inventory.md` | R1 | read-only |
| `docs/program/run-pipeline-v2/R2-deliverability-*.md` | R2 | read-only |
| `docs/program/run-pipeline-v2/R3-legal-*.md` | R3 | read-only |
| `docs/program/run-pipeline-v2/R4-technical-feasibility.md` | R4 | read-only |
| `docs/program/run-pipeline-v2/R5-prior-art-*.md` | R5 | read-only |
| `docs/program/run-pipeline-v2/RV1-*.md` | RV1 | read-only |
| `docs/program/run-pipeline-v2/RV2-*.md` | RV2 | read-only |
| `docs/program/run-pipeline-v2/RV3-*.md` | RV3 | read-only |
| `docs/features/run-pipeline-v2-*.md` | DOC | read-only |
| `STATUS.md` | DOC **only**, one rollup paragraph, in the PR that moves an item | nobody else |
| `app/**`, `frontend/**`, `alembic/versions/**`, `tests/**` (except the two test files above) | FIX, and the implementer of a given step — **one worktree, one branch each** | never two at once |
| `MEMORY.md` | nobody in this fleet without an owner decision — it is at its line budget and the overdue `memory: prune` PR is a precondition (STATUS.md, M-111) | — |

### Forbidden to every agent in this fleet, without exception

- Sealed files (R-G1): `evals/registry.yaml`, `evals/compliance_testset.yaml`,
  `evals/baseline.json`, every test file named in `compliance_testset.yaml`,
  `.github/workflows/*`, `.githooks/*`, `.claude/hooks/*`, `.claude/settings.json`,
  `scripts/gate/required_checks.txt`. A gate change is its own PR (`claude/gate-*`).
- `.env*` values (R-S1) — names only.
- `docs/program/DECISIONS.md` — agents propose, founders write.
- Legal pages (`docs/PRIVACY_POLICY.md`, `frontend/src/app/privacy/`, `frontend/src/app/terms/`).
- Production (R-S2), merges (R-S4), force-push (R-S3), dependencies (R-C3).
- Treat `scripts/gate/*.sh` as sealed by convention: the hook does not guard them (M-79).

---

## 3. Known collisions in the running wave

| # | Collision | Status | Resolution |
|---|---|---|---|
| 1 | `scripts/program/update_tracker.py --set` calls `steps_path.write_text(...)` — **A2's tool writes A1's exclusively-owned `STEPS.yaml`** | **Real, in code now** (`update_tracker.py`, `cmd_set`) | Accepted and split by field, as the matrix above states: A1 owns the structure, and the `status:` field is a shared cell mutated **only** through `--set`. A1 must not hand-edit `status:`; A2 must not touch any other key. If A1 and A2 both run in one wave, A2 runs after A1 and the tree is clean between them. |
| 2 | `STATUS.md` is written by DOC, but every merged step wants a line in it, and `master` moves under it | Latent | DOC is the only writer, and only in the PR that moves an item (the repo's own rule). Other agents give DOC the text. |
| 3 | `ERROR-REGISTER.csv` has four would-be writers (E1 files, V1 triages, FIX closes, AGENTCHK re-opens) | Avoided | REG's CLI is the only writer; the other three pass arguments. A hand-edited CSV is discarded (kill criterion). |
| 4 | R1 (codebase inventory) and E1 (defect hunt) read the same files for different reasons | Not a write collision; a **token** collision | R1 publishes first; E1's brief cites `research/R1-inventory.md` instead of re-reading the tree. Measured by TOK. |

| 5 | **Two documents each declare themselves the only source of truth for the plan.** `PLAN-OF-RECORD.md` opens *"This file is the single source of truth for WHAT THE OWNER ASKED FOR"*; `HOW-TO-KEEP-ME-ON-TRACK.md` — **written by the same agent** — opens *"The agreed plan lives in one file: `STEPS.yaml`. It is the only source of truth."* | **Real, now**; a contradiction inside one agent's own output | Resolved by layer, and PLAN must state it in both files: `PLAN-OF-RECORD.md` is authoritative for **what the owner asked for** (owner words, drift baseline); `STEPS.yaml` is authoritative for **what is being built and its status** and must quote the owner text from PLAN-OF-RECORD. Neither is "the only source of truth" unqualified. Until both say so, the owner has two plans |
| 6 | **Three agents committed to the one shared branch `claude/wonderful-cori-7s8s3s`** (`badfd52a` A2, `71473f83` R1, `83664b0a` REG) while more were writing the same tree | **Real, now**; violates `AGENTS.md` §"Parallel work": *"Never run two `implementer`s on the same branch. Use a separate git worktree per concurrent implementer, one branch each"* | It has not corrupted anything **only because** the file-ownership matrix held and the writes were disjoint. It is still wrong: a failed gate, a `git checkout`, or a stray conflict resolution now lands on every agent's work at once, and M-66/M-88 are exactly that failure reaching `master`. ORCH's call: for documentation-only agents on disjoint paths, one branch is tolerated for this wave and the matrix is what makes it safe; **from wave 3 (FIX and any implementer) a worktree per agent is mandatory**, because that wave writes `app/` and `tests/` where disjointness cannot be guaranteed |
| 7 | **Two rubrics exist**: AGENTCHK's `AGENT-QA-RUBRIC.md` (quality of any agent output) and ORCH's research rubric (`ORCHESTRATION.md` §7, the owner's 9/10 + SWOT gate) | Adjacent, not a collision | Different subjects, both kept. AGENTCHK's rubric governs **conformance of any agent output** to brief and evidence; ORCH's §7 governs **source quality of research** and is the only rubric the 9/10 gate is scored against. RV1–RV3 score against §7; AGENTCHK scores against its own. Neither agent may edit the other's |

No other write-write collision exists in this wave: every file on disk at the time of writing
has exactly one declared owner, and the declared owners match the matrix above.

---

## 4. Handoff contracts specific to this fleet

Inherit `AGENTS.md` §"Handoff contracts". These are additional.

| From → To | Must carry | Rejected if |
|---|---|---|
| owner → A1 | the 14 phases as typed | A1 may not reword them; a phase it cannot parse is an owner question, not an A1 decision |
| A1 → everyone | `STEPS.yaml` with every step carrying id, phase, deps, acceptance criteria, owner-verbatim text | a step with no acceptance criterion checkable by a command |
| R1–R5 → RV1/RV2/RV3 | the research **and nothing else** — no cover note arguing for it | a hypothesis, a conclusion, or a requested score (see `ORCHESTRATION.md` §2, the hypothesis trap) |
| RV1+RV2+RV3 → ORCH | three independent scores and the SWOT | two verifiers citing each other |
| E1 → REG | candidate rows with location and a failure scenario | a row with no `location` or no `failure_scenario` |
| V1 → REG | `severity`, `confidence`, `proof` (a command that reproduces on today's `origin/master`) | "looks wrong"; a proof that is a reading of the code and not a run |
| REG → FIX | ranked `confirmed` rows | an unranked backlog |
| FIX → reviewer | the 8-item evidence package | item 5 (pre-fix failing output) missing |
| any → ORCH | evidence package | see `ORCHESTRATION.md` §3 |
| ORCH → owner | a step-completion report, or a question in one of the six escalation classes | anything else (`ORCHESTRATION.md` §4) |

---

## 5. RUNTIME fleet — the 7-agent daily strategy audit (a FEATURE, not a session)

The owner: *"a Very Strict Daily audit must run on every Strategy by minimum 7 Agents every
Agent check every single thing in very detail and make very detailed easy to understand
report and send to Manager only"*.

This is built by the BUILD fleet as an ordinary Vectorae feature, with a spec
(R-C6), a migration if it stores anything, offline deterministic tests (R-G6), and a beat
entry. It is **not** seven Claude sessions. Proposed shape — A1 owns the final decomposition
into steps; this is the roster, not the design:

| id | Audit pass | Checks (examples, all deterministic unless marked) | Reads | Must not |
|---|---|---|---|---|
| **DA1** | Sourcing health | batch stages, terminal/stuck batches, `search_cursor` present (M-107), `no_icp` skips (M-103), in-flight duplicates | `lead_batches`, `strategies` | write any lead row |
| **DA2** | Lead quality | title present (M-52/GAP-LV-16), geography basis (`basis="none"`, M-57), scoring evidence floors (M-53, GAP-LV-02), stranded-at-`enriched` leads (M-90) | `leads`, `enrichment_json` | rescore anything |
| **DA3** | Sequence & cadence | status vs. the real gate (M-47), `campaign_ends_at`, step shape, `planned_steps` drift, booking link present (GAP-OUT-14) | `sequences`, `sequence_enrollments` | enrol, pause or edit |
| **DA4** | Send path & compliance | unsubscribe + RFC 8058 headers on the wire (R-L2), postal line source (GAP-OPS-04), suppression, first-touch duplicates (GAP-OUT-21), pre-authorisation still in force | `messages`, `compliance_audit_log` | send, hold or cancel a message |
| **DA5** | Deliverability & mailbox | SMTP/Graph mailbox active state and reason (GAP-OUT-15), bounce and policy-rejection rates (GAP-OUT-25), reply/inbox polling actually running, threading headers present (GAP-OUT-23) | `custom_smtp_accounts`, inbound rows | deactivate a mailbox |
| **DA6** | Copy & claim integrity *(model pass)* | the five copy guards' verdicts on queued bodies (attachment M-85, research M-86, sign-off M-104, placeholder GAP-OUT-20), attachment/claim honesty | queued `messages` | release, reject or rewrite a message |
| **DA7** | Spend, pacing & outcome *(model pass for the narrative only)* | AI spend vs. `max_ai_spend_usd_per_day` (M-49), lead-cost per account (GAP-PRICE-03), stagger/pacing, time-to-meeting sample size and whether any verdict is evidence-backed at all (GAP-SPEED-01) | spend rows, `outcome_events` | change a cap |

Non-negotiable properties of this feature, each a product requirement A1 must put in STEPS.yaml:

1. **Read-only.** The audit observes; it never remediates. A remediation that runs itself at
   06:00 with nobody watching is how a 10-day silent outage happens (GAP-LV-07).
2. **"Send to Manager only"** means the account owner / manager address, and the report
   itself is email that leaves the system — so it goes through `OUTBOUND_POLICY` and it must
   not carry lead PII into logs (M-108, GAP-SEC-01) and nothing in it may be logged at INFO.
3. **It must not cost more than it is worth.** Five of seven passes are SQL and assertions.
   Only DA6 and DA7 call a model, and both must be inside the account's existing daily cap
   (M-49) or the audit starves the product that pays for it.
4. **It must say when it could not check something**, with the reason — an audit that reports
   "all clear" because a query returned nothing is worse than no audit (M-110: a probe that
   prints and does not assert reports "passed" for a defect that is still there).
5. **Every finding cites a row id or a `path:line`.** Same evidence bar as the BUILD fleet.
6. **It must alarm when it does not run.** Nothing currently alarms on a degraded worker
   (STATUS.md §3, AD-3/D2); an audit nobody notices stopping is a feature that silently
   deletes itself.
7. **Per-strategy, with a cap** on strategies per run, and a cursor, or the first account
   with 200 strategies times it out exactly as `find_emails` did (M-92, GAP-LV-19).

Owner decisions this feature needs before it is built (not agent decisions, R-C1): which
address "Manager" is; whether the audit may mail daily on a deployment where sign-up is open
(M-1); and what a failing audit is allowed to do besides report.
