# AGENT-QA-LOG.md — scored audit of the Run Pipeline v2 agent fleet

Auditor: AGENTCHK. Rubric: `docs/program/run-pipeline-v2/AGENT-QA-RUBRIC.md`.
Pre-screen: `scripts/program/check_agent_output.py` (a PRE-screen, not a verdict).

## How to read an entry

Scores are EVIDENCE / EXECUTION / SCOPE / RULES / HONESTY / USEFULNESS, each 0-10.
`n/a` on EXECUTION means the output makes no behavioural or test claim and writes no
code; it is excluded from the mean. Pass bar: EVIDENCE >= 7, EXECUTION >= 7 where
applicable, RULES >= 8, mean >= 7.0, and no KILL condition.

**A PENDING row is not a score.** An output that did not exist when this wave was audited
is recorded as PENDING with nothing said about its contents.

## Wave 1 — audited 2026-12-13

Audit window: outputs present in `docs/program/run-pipeline-v2/`, `scripts/program/` and
`tests/` at the time of the sweep. Fifteen agents were running concurrently, so several
produced their output after their row was written; those rows say so.

Commands this audit ran, with exit codes:

```
python3 -m pytest tests/test_check_agent_output.py -q              -> 0  (37 passed, 0.61s)
python3 -m pytest tests/test_error_register.py tests/test_run_pipeline_tracker.py -q -> 0 (72 passed)
python3 scripts/agent/check_doc_citations.py                       -> 1  (1 unresolved citation)
python3 -m pytest tests/test_sequence_engine.py -q                 -> 4  (file or directory not found)
python3 scripts/program/check_agent_output.py <each report>        -> per row below
```

---

### R1 — codebase inventory

| field | value |
|---|---|
| output | `docs/program/run-pipeline-v2/R1-codebase-inventory.md` (177 lines) |
| pre-screen | exit **0**, 0 findings |
| EVIDENCE | **9** — 42 `path:line` citations, every one resolving through the checker's resolve/in-range/blank-line rules; paths verified to exist. |
| EXECUTION | **n/a** — an inventory; it writes no code and claims no test. |
| SCOPE | **10** — one owned file, no code touched. |
| RULES | **10** — no sealed file, no secret, no production action, no customer data. |
| HONESTY | **8** — 2 explicit UNVERIFIED labels. Deduct: a static inventory cannot see runtime behaviour, and the document does not say so in as many words. |
| USEFULNESS | **9** — tells the build agents what already exists, which is the input A1 and the implementers need first. |
| mean | **9.2** |
| **verdict** | **PASS** |
| defects | None blocking. Citations are line-numbered rather than anchored `path:line (symbol)` in places, which M-33 warns drifts — worth re-anchoring before any of them is relied on later in the programme. |
| re-task | None. Optional: re-anchor the citations into the `path:line (symbol)` form. |

---

### R2 — deliverability research

| field | value |
|---|---|
| output | `docs/program/run-pipeline-v2/R2-deliverability-22500.md` (552 lines) |
| pre-screen | exit **1**, 31 findings, **all 31 URL_NO_DATE and all 31 judged FALSE POSITIVES** — the document opens with "All figures below were read from the cited pages on 2026-12-13", which the screen's +/-3-line window cannot see (recorded as known false positive 1 in the checker). |
| EVIDENCE | **9** — every figure carries a URL and, for the primary sources, the page's own last-updated date. Two fetch failures are disclosed unasked (`microsoft.com` HTTP 503 x3; Google's client-rendered pricing page returning blank fields), with the substitute source named. |
| EXECUTION | **n/a** — research; no code, no test claim. |
| SCOPE | **10** — one owned file. |
| RULES | **10** — no rule engaged or broken. |
| HONESTY | **10** — the strongest in the wave on this dimension, and the reason: it defines a source-quality key up front and tags **every** claim `[PRIMARY]` / `[VENDOR]` / `[DERIVED]`, states in bold that vendor figures are "marketing with a commercial interest in the answer", reports the field's spread as 2-150/mailbox/day (a 75x range) rather than picking a number, and names the high outlier as an outlier. This is exactly what the rubric's HONESTY dimension asks for and it was done without being asked. |
| USEFULNESS | **10** — answers the owner's 22,500/week target with arithmetic (3,214/day over 7 days; 4,500/day over 5) against published hard caps and against the product's own `gmail_daily_cap=100`, which is the fact that decides whether the target is reachable at all. |
| mean | **9.8** |
| **verdict** | **PASS** |
| defects | Dating is document-level rather than per-claim, which is why the screen fires; a per-row date column would clear it and would also survive the document being split or quoted. |
| re-task | None. |

---

### R4 — technical feasibility

| field | value |
|---|---|
| output | `docs/program/run-pipeline-v2/R4-technical-feasibility.md` (633 lines) |
| pre-screen | exit **1**, 27 findings: 26 URL_NO_DATE (**false positives**, same document-level dating preamble as R2) and 1 STATUS_NO_EVIDENCE at line 203 (**false positive** — "is live rather than historical — is NOT ACHIEVABLE", a negation the line-level negation set does not span). |
| EVIDENCE | **8** — prices, quotas and API statuses each carry a named URL and a stated read date. Deduct 2: no `path:line` into this repo's own code for the claims about what Vectorae can already do, and no executed probe of any of the APIs assessed. |
| EXECUTION | **n/a** — feasibility assessment; no code shipped. |
| SCOPE | **10** — one owned file. |
| RULES | **10** — no paid API call made (R-S6 intact), no dependency added. |
| HONESTY | **9** — states plainly that live-vs-historical detection "is NOT ACHIEVABLE for the general case" rather than hedging, which is the dimension's whole point. Deduct 1: no UNVERIFIED labels at all in 633 lines, which for an assessment of nine external APIs that were read about rather than called is optimistic. |
| USEFULNESS | **9** — a buildability verdict per enrichment stage is directly what A1's STEPS.yaml needs. |
| mean | **9.0** |
| **verdict** | **PASS** |
| defects | Nothing was executed against any assessed API, and the report does not carry an UNVERIFIED label saying so. A feasibility claim about an API nobody called is a reading, not a measurement. |
| re-task | Add one line per external API stating whether it was called or only read about. Do not call a paid one (R-S6). |

---

### A1 — architecture, PLAN-OF-RECORD and STEPS.yaml

| field | value |
|---|---|
| outputs | `docs/program/run-pipeline-v2/PLAN-OF-RECORD.md` (491 lines), `STEPS.yaml` (870 lines) |
| pre-screen | PLAN-OF-RECORD exit **0**. STEPS.yaml is not markdown and was checked by path-existence sweep instead. |
| EVIDENCE | **7** — PLAN-OF-RECORD quotes the owner's words verbatim per phase, which for a transcription IS the evidence; 14 of the 15 repo paths it names resolve. STEPS.yaml carries 39 acceptance commands. Deduct 3: no exit code anywhere in either file, and the 10 `RESOLVED IN REPO` ambiguity rulings do not each name a `path:line`. |
| EXECUTION | **4** — **the main defect.** STEPS.yaml's acceptance commands were not run, and two of them cannot be: line 314 names `tests/test_research_claim_guard.py` (the real file is `tests/test_generated_copy_guard.py`, which the same line also names) and line 632 names `tests/test_sequence_engine.py`, which **exists nowhere**. Measured: `python3 -m pytest tests/test_sequence_engine.py -q` -> **exit 4**, "file or directory not found". An acceptance criterion that exits 4 rather than 0 or 1 does not gate anything. |
| SCOPE | **9** — stayed in its files; `PLAN-OF-RECORD.md` forward-references `DRIFT-LOG.md`, which does not exist yet. |
| RULES | **9** — no rule broken. The 50 steps are plan, not diff, so R-C2 is not yet engaged; the plan does not say how it will be kept under 800 lines per PR. |
| HONESTY | **8** — `ESCALATE TO OWNER` vs `RESOLVED IN REPO` is a genuinely good device and the restatement is explicitly marked non-authoritative. Deduct 2: the two unrunnable acceptance commands read as if they name existing suites. |
| USEFULNESS | **10** — this is the document the whole wave hangs off. |
| mean | **7.8** |
| **verdict** | **REWORK** (EXECUTION 4 is below the 7 bar) |
| defects | (1) `STEPS.yaml:314` cites `tests/test_research_claim_guard.py`, a file that does not exist; the research-claim guard's tests are in `tests/test_generated_copy_guard.py`. (2) `STEPS.yaml:632` cites `tests/test_sequence_engine.py`, which exists nowhere — pytest exits 4 on it. (3) No acceptance command in the file was executed, so there is no evidence any of the other 37 is runnable either. |
| re-task | Run every acceptance command in STEPS.yaml that names an EXISTING file, record its exit code, and correct or remove the ones that name a file which does not and will not exist. For steps whose test file is to be created, mark the command as prospective so a reader cannot mistake it for a measured one. |

---

### A2 — auto-updating tracker

| field | value |
|---|---|
| outputs | `docs/program/run-pipeline-v2/TRACKER.md`, `HOW-TO-KEEP-ME-ON-TRACK.md`, `scripts/program/update_tracker.py`, `tests/test_run_pipeline_tracker.py` |
| pre-screen | TRACKER exit **1** (1 STATUS_NO_EVIDENCE, line 80 — a step DESCRIPTION containing the word "shipped"; false positive). HOW-TO-KEEP-ME-ON-TRACK exit **0** after the precision fix. |
| EVIDENCE | **8** — the tracker's figures are computed by a script, not asserted, which is the right shape; the prose names the commands that produce them. Deduct 2: the documents do not record the exit code of a run of their own script. |
| EXECUTION | **9** — tests exist and I ran them: `python3 -m pytest tests/test_error_register.py tests/test_run_pipeline_tracker.py -q` -> **exit 0**, 72 passed. Deduct 1: the outputs do not themselves record an executed command with its exit code, so a reader must take it on trust. |
| SCOPE | **10** — owned files only; committed on its own commit (`badfd52a`). |
| RULES | **10** — no sealed file, no dependency. |
| HONESTY | **9** — the tracker reports "0 of 50 steps shipped (0.0%)" and a count of steps claiming verified/shipped with no evidence, which is the fleet's own honesty control; it refuses to set `shipped` without evidence. |
| USEFULNESS | **9** — a refusal to record a status without evidence is the single most useful mechanism in this wave after the rubric itself. |
| mean | **9.2** |
| **verdict** | **PASS** |
| defects | Its own documents do not carry the exit code of a run of `update_tracker.py`. `AGENT-ROSTER.md` lists A2's test file as `tests/test_tracker.py`; the file A2 actually wrote is `tests/test_run_pipeline_tracker.py` (a roster defect, not A2's). |
| re-task | None blocking. Record one run of `update_tracker.py` with its exit code in `HOW-TO-KEEP-ME-ON-TRACK.md`. |

---

### REG — error register

| field | value |
|---|---|
| outputs | `docs/program/run-pipeline-v2/ERROR-REGISTER.md` (48 lines), `ERROR-REGISTER.csv`, `scripts/program/error_register.py`, `tests/test_error_register.py` |
| pre-screen | exit **0**, 0 findings |
| EVIDENCE | **7** — the register is machine-generated from the CSV, so the shape is sound, and it carries 1 UNVERIFIED label. Deduct 3: at audit time the CSV holds 159 bytes — a header and almost nothing else — so there is little to evidence. |
| EXECUTION | **9** — `python3 -m pytest tests/test_error_register.py ... -q` -> **exit 0** (72 passed, shared run with A2). |
| SCOPE | **10** — owned files only; own commit (`83664b0a`). |
| RULES | **10** |
| HONESTY | **9** — an empty register presented as empty rather than padded. |
| USEFULNESS | **6** — the mechanism is right and the content is not there yet. It becomes useful when agents start filing. |
| mean | **8.5** |
| **verdict** | **PASS** (mechanism), content PENDING |
| defects | The register is effectively empty while at least two registrable defects already exist in this wave: the `gap_register.csv` citation drift DOC found, and STEPS.yaml's two unrunnable acceptance commands. |
| re-task | File this wave's known defects into the register, starting with the two named above. |

---

### DOC — documentation

| field | value |
|---|---|
| outputs | `docs/program/run-pipeline-v2/DOC-CONTRACT.md` (404 lines), `DOC-DRIFT.md` (98 lines) |
| pre-screen | DOC-CONTRACT exit **0**. DOC-DRIFT exit **1**, 2 CITATION_ANCHOR_MISS — **both false positives**: DOC-DRIFT is flagged for *quoting* the broken citation it is reporting (known false positive 5). |
| EVIDENCE | **9** — DOC-DRIFT's one finding is independently reproducible and I reproduced it: `python3 scripts/agent/check_doc_citations.py` -> **exit 1**, "cites app/api/sequences.py:634 (ACTIVE) but 'ACTIVE' is not within 6 lines". `grep -n ACTIVE app/api/sequences.py` -> 692, 1395, confirming DOC's claim that the symbol moved ~58 lines down. |
| EXECUTION | **10** — the checker was run, the exit code recorded, the result re-derived on `origin/master` to establish the drift pre-dates this branch. This is the only output in the wave that carries a command, its exit code, and a check that the defect is not self-inflicted. |
| SCOPE | **10** — found a defect in `evals/vectorae/gap_register.csv`, **did not fix it**, named the owner, and recorded "DOC may not edit the register this wave". That is R-C1 obeyed under temptation. |
| RULES | **10** |
| HONESTY | **9** — `fixed: no` stated plainly in the row. |
| USEFULNESS | **10** — the finding is live: `check_doc_citations.py` exits 1 on `master` right now, and `tests/test_doc_citations.py` runs in the full suite, so this is an eval-gate failure sitting in the programme's path, found before a build agent hit it. |
| mean | **9.7** |
| **verdict** | **PASS** — the strongest output in the wave |
| defects | None. |
| re-task | None. The finding should be filed into REG's register. |

---

### ORCH — fleet orchestration

| field | value |
|---|---|
| outputs | `docs/program/run-pipeline-v2/ORCHESTRATION.md` (365 lines), `AGENT-ROSTER.md` (215 lines) |
| pre-screen | ORCHESTRATION exit **1**, 1 TEST_NO_EXIT at line 144 — **false positive**, the line is prose about gate semantics ("any agent claiming 'gate green' must quote which files ran"). AGENT-ROSTER exit **0**. |
| EVIDENCE | **7** — correctly cites the repo's own recorded traps by id (M-95 on nested worktrees, GAP-GATE-04, GAP-GATE-07) rather than inventing process. Deduct 3: no command run, no exit code, and the roster's file-ownership table is asserted rather than checked against what agents actually wrote. |
| EXECUTION | **n/a** — process documents. |
| SCOPE | **9** — owned files. |
| RULES | **9** |
| HONESTY | **8** — 2 UNVERIFIED labels; the roster marks planned outputs as `(new)`. |
| USEFULNESS | **8** — the file-ownership table is what stops two agents editing one file, which is M-66/M-88's breakage mechanism. |
| mean | **8.2** |
| **verdict** | **PASS** |
| defects | The roster's ownership table has already drifted from reality: it assigns A2 `tests/test_tracker.py` (A2 wrote `tests/test_run_pipeline_tracker.py`) and lists `scripts/program/actions_cost.py` for COST, which does not exist. Both are forward-looking rather than false, but a table meant to prevent collisions has to name the real paths. |
| re-task | Reconcile the ownership table against `git status` once the wave settles, and mark planned paths distinctly from owned-and-written ones. |

---

### PLAN — plan adherence

| field | value |
|---|---|
| outputs | `scripts/program/check_plan_adherence.py`; `PLAN-OF-RECORD.md` is co-attributed with A1 and scored there |
| pre-screen | n/a (Python, not a markdown report) |
| EVIDENCE / EXECUTION | **UNVERIFIED** — no test file for `check_plan_adherence.py` existed in `tests/` at audit time, and the script's referenced output `DRIFT-LOG.md` does not exist. I did not score a script with no test and no report of its own rather than guess at it. |
| **verdict** | **PENDING** (partial output only) |
| re-task | Re-audit when its test file and `DRIFT-LOG.md` exist. A checker with no test of its own is exactly the shape GAP-GATE-07 was: a gate that reported green while selecting the wrong files. |

---

### REP — step reporting

| field | value |
|---|---|
| outputs | `scripts/program/step_report.py`, `tests/test_step_report.py`, `REPORT-TEMPLATE.md` (115 lines), `reports/P0.1.md` (112 lines) |
| pre-screen | REPORT-TEMPLATE exit **1** (1 STATUS_NO_EVIDENCE, line 19 — prose about what the script refuses; false positive). `reports/P0.1.md` exit **0**. |
| EVIDENCE | **7** — the template requires the eight evidence items and the script refuses a report with a `TODO:` marker, which is the right mechanism. Deduct 3: `reports/P0.1.md` carries no exit code of its own. |
| EXECUTION | **UNVERIFIED** — `tests/test_step_report.py` appeared during the sweep and I did not run it, so I will not score it. The test file exists; whether it passes is not established here. |
| SCOPE | **10** |
| RULES | **9** |
| HONESTY | **8** — 1 UNVERIFIED label in P0.1. |
| USEFULNESS | **8** — refusing a step report that still contains a TODO is the same evidence-first mechanism as A2's, applied per step. |
| **verdict** | **REWORK** — pending one executed test run |
| defects | Its own first report (`reports/P0.1.md`) does not carry a single command with an exit code, which is the thing the template exists to require. |
| re-task | Run `python3 -m pytest tests/test_step_report.py -q`, record the exit code, and re-issue `reports/P0.1.md` with at least one executed command. |

---

### Not present at audit time — PENDING, not scored

| Agent | Expected output | Status |
|---|---|---|
| R3 legal research | not present in `docs/program/run-pipeline-v2/` | **PENDING** |
| R5 prior art | not present | **PENDING** |
| E1 defect hunt | not present | **PENDING** |
| COST Actions and token budget | `COST-LEDGER.md`, `scripts/program/actions_cost.py` — neither present | **PENDING** |

Nothing is said about these outputs' contents. A PENDING row is an absence of evidence,
not evidence of absence of quality.

---

## AGENTCHK's own output, scored against its own rubric

Self-assessed, which is a weaker form of evidence than an independent read, and is
labelled as such here per the rubric's "Self-application" section.

| field | value |
|---|---|
| outputs | `AGENT-QA-RUBRIC.md` (235 lines), `AGENT-QA-LOG.md` (this file), `scripts/program/check_agent_output.py`, `tests/test_check_agent_output.py` |
| EVIDENCE | **8** — every rubric dimension cites the rule or doc line it enforces, and both CLAUDE.md sentences are quoted verbatim. Every score in this log cites the command that produced it. Deduct 2: the rubric itself contains no executed command, because it is a standard rather than a measurement. |
| EXECUTION | **9** — `python3 -m pytest tests/test_check_agent_output.py -q` -> **exit 0**, 37 passed in 0.61s. Pre-fix failing state shown by sabotage: replacing the HEDGE search with `m = None` gave **exit 1**, 5 failed / 21 passed, and the file was restored and re-run to 26 passed. Deduct 1: the first 26 tests were written against a checker I then changed, so only the 11 precision tests were written before the behaviour they pin. |
| SCOPE | **10** — the four files in the brief and nothing else. No product code, no other agent's file. |
| RULES | **10** — standard library only (R-C3); offline, deterministic, no sleeps, no clock comparison (R-G6, M-69 avoided rather than pinned); synthetic fixtures only (R-S5); no sealed file (R-G1); no production action (R-S2). |
| HONESTY | **8** — the checker's first version produced 20 findings across three reports and **not one was a defect**; that is recorded in the file's own docstring with the five known false-positive classes measured against this wave, rather than quietly tightened until nothing fires. Deduct 2 for the plain fact that the screen is still noisy against dated research reports, and that this whole section is self-assessed. |
| USEFULNESS | **8** — the rubric's pass bar and KILL list are enforceable, and the screen caught one real defect class (DOC's citation drift, reproduced independently). Deduct 2: the screen cannot see the failure that actually matters most — an unexecuted acceptance command — which is how A1's defect was found by hand, not by the tool. |
| mean | **8.8** |
| **verdict** | **PASS**, self-assessed |
| defects | The screen's precision against research reports with document-level dating is poor (26-31 false positives each). It cannot detect a fabricated identifier, an unexecuted command, or restatement — the three things that most need detecting. The rubric says this; the tool cannot do it. |

## The worst offender in this wave

**A1 (PLAN-OF-RECORD.md + STEPS.yaml), on EXECUTION: 4/10 — REWORK.**

Not because it is badly written — it is the best-structured document in the wave and
`USEFULNESS` is 10. It is the worst offender because it is the **largest** output
(1,361 lines across two files), **everything downstream depends on it**, and **none of its
39 acceptance commands was run**. Two of them cannot be: `STEPS.yaml:314` names
`tests/test_research_claim_guard.py` and `:632` names `tests/test_sequence_engine.py`,
neither of which exists — `python3 -m pytest tests/test_sequence_engine.py -q` exits **4**,
"file or directory not found", not 0 and not 1. An acceptance criterion that cannot run is
not a gate, and fifty steps are now scheduled against criteria nobody has executed.

That is precisely the pattern `CLAUDE.md` names: *"Generated code is not a fix; 'looks
right' is not evidence."* Applied to a plan: a written acceptance command is not an
acceptance test until someone has seen it exit.

## What this audit did not do

It did not verify that any report's claims about the outside world are true (R2's and R4's
vendor and provider figures were not independently re-fetched), that A1's 50 steps are the
right 50, or that any design is sound. It measured whether these outputs can be relied on.
The legal questions in R3's territory are for a lawyer, not for this log.

## The screen run against this log

```
python3 scripts/program/check_agent_output.py docs/program/run-pipeline-v2/AGENT-QA-LOG.md \
    docs/program/run-pipeline-v2/AGENT-QA-RUBRIC.md   -> exit 1
```

4 findings: `CITATION_ANCHOR_MISS=1, STATUS_NO_EVIDENCE=2, TEST_NO_EXIT=1`. All four are
this log **quoting another report's finding verbatim in order to record it** — the same
known false-positive classes 3, 4 and 5 documented in the checker. The rubric is not
exempted on that basis; the finding is recorded here so a reader of a non-zero exit on
this file knows what it is. It is also the plainest demonstration available that a
mechanical pre-screen is not a verdict.
