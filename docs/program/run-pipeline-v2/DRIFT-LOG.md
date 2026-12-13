# Run Pipeline v2 — DRIFT LOG

Every divergence between the owner's PLAN OF RECORD
(`docs/program/run-pipeline-v2/PLAN-OF-RECORD.md`) and what the fleet is actually building
(`docs/program/run-pipeline-v2/STEPS.yaml`). The owner asked for "one check on every Step are you
working according to main Plan not moving to a new Plan"; this is the register that check writes to.

Detected mechanically by `python3 scripts/program/check_plan_adherence.py` (exit 1 on any drift).
A finding is never resolved by an agent deciding what the owner meant (R-C1). It is resolved by the
owner answering, by the builder restoring the owner's words, or by the scope being dropped again.

## Format

| Column | Meaning |
|---|---|
| Date | When the drift was detected. |
| Step id | The phase or step id in STEPS.yaml, or the plan phase id when nothing is being built. |
| Drift class | `dropped-scope`, `invented-scope`, `silent-paraphrase` or `assumed-scope`. |
| What the plan says | The owner's requirement, quoted. |
| What was built | What STEPS.yaml or the code actually holds. |
| Who introduced it | The agent or PR that introduced it. |
| Resolution | `open`, `owner-answered`, `reverted`, or `accepted` with the owner's recorded approval. |

**Drift classes.** `dropped-scope`: the owner asked for it and nothing is building it.
`invented-scope`: it is being built and the owner never asked for it — this is the owner's "not
moving to a new Plan". `silent-paraphrase`: the phase's `owner_requirement` no longer carries the
owner's verbatim words, so the next reader builds against the paraphrase. `assumed-scope`: an
`ESCALATE TO OWNER` ambiguity has been answered without the owner answering it — the worst class,
because the project proceeds on a guess that is now indistinguishable from a decision.

---

## Open findings

Detected 2026-12-13 against `STEPS.yaml` as written by agent A1 (`program: run-pipeline-v2`,
`updated: 2026-12-13`, 870 lines, 15 phases `P0`–`P14`). Checker exit code 1, 15 findings:
1 invented-scope, 14 silent-paraphrase. No dropped-scope: every one of the owner's 14 phases has at
least one step. No assumed-scope: A1 recorded the open questions in `blocked_by` rather than
answering them, which is the behaviour this check exists to encourage.

| Date | Step id | Drift class | What the plan says | What was built | Who introduced it | Resolution |
|---|---|---|---|---|---|---|
| 2026-12-13 | `P0` | invented-scope | The owner asked for no foundation phase. His 14 phases start at "when I click on Run Pipeline ask to select a strategy". | `P0 "Foundation: make one orchestrator the single Run Pipeline seam"` — 3 steps, ~1,020 estimated lines, two new migrations (`0133_pipeline_run_record`, `0134_lead_evidence`) and a refactor of `pipeline_run.run` behind a new `PipelineStep` contract and registry. | agent A1, STEPS.yaml | **open** — this is a defensible enabler for G1 ("Behind Every Run Pipeline Button") and for the dated per-lead evidence that P5, P7 and P8 need, but it is ~1,020 lines the owner did not ask for and it is scheduled BEFORE anything he did ask for. Owner decides: build it first, fold it into P1, or drop it. An agent may not decide this (R-C1). |
| 2026-12-13 | `P1` | silent-paraphrase | `when I click on Run Pipeline ask to select a strategy` | `clicking Run Pipeline asks the user to select a strategy` | agent A1, STEPS.yaml | open — restore the verbatim words. |
| 2026-12-13 | `P2` | silent-paraphrase | `then it sends mails to owner and Manager with full Details what happen when happen ho do what will happen next what Manager or Owner do next steps for Them and Tell That Vectorae send them weekly Update for This Run` | `on start, email the Owner AND the Manager: what happened, when, who does what, what happens next, what the Owner/Manager must do next, and that Vectorae will send weekly updates for this run` | agent A1, STEPS.yaml | open — the paraphrase silently resolves `P2-A3` by reading `ho do` as "who does", and silently resolves `P2-A5` by turning the owner's "weekly Update for This Run" into "weekly updates for this run" (per-run becomes a stream). Both are `ESCALATE TO OWNER`. |
| 2026-12-13 | `P3` | silent-paraphrase | `then Vectorae Start Finding Leads it find 3x leads of leads target` | `source 3x the lead target` | agent A1, STEPS.yaml | open — "source" is already a reading of `P3-A1` (source 3x vs deliver 3x), the single most consequential unanswered question in the plan. |
| 2026-12-13 | `P4` | silent-paraphrase | `then it check Job Posts for every Lead` | `check job posts for every lead` | agent A1, STEPS.yaml | open — differs only in case; restore the owner's capitalisation. |
| 2026-12-13 | `P5` | silent-paraphrase | `find website Problem Detecting Problem solved or not solved status Detecting` | `find the website; detect a website problem; detect whether the problem is solved or unsolved` | agent A1, STEPS.yaml | open — the paraphrase adds "find the website", which is the owner's Phase 6, and so silently merges two phases (`P5-A3`, and G2 on ordering). |
| 2026-12-13 | `P6` | silent-paraphrase | `Then open every Website of those who have leads and search domain for those who don't have websites` | `open every website that exists; for leads with no website, search for a domain` | agent A1, STEPS.yaml | open — the paraphrase resolves `P6-A1` by reading "those who have leads" as "those who have websites". It is very probably the right reading; it is still the owner's to confirm. |
| 2026-12-13 | `P7` | silent-paraphrase | `then it check The Problem The Problems It get the Pain it found is that real time or not because many time AI find Pain in leads but those are 3 -5 years old and already fixed Vectorae do no this Vectorae move forward with those leads who have Pain not solved yet and have fresh leads` | `pain freshness: reject pain that is 3-5 years old and already fixed; proceed only with leads whose pain is fresh and unsolved` | agent A1, STEPS.yaml | open — the paraphrase reads "3 -5 years" as the threshold rather than as the owner's EXAMPLE of a bad case, which pre-answers `P7-A1` (what IS the freshness window?) at the most permissive value possible: a two-year-old pain would pass. |
| 2026-12-13 | `P8` | silent-paraphrase | `Then Leads go to deep enrichment state in it Agent check Social Media Profiles and activity of all leads all these things will be stored with Backup` | `deep enrichment: social media profiles and activity, stored with a backup` | agent A1, STEPS.yaml | open — drops the owner's "Agent" and "of all leads". |
| 2026-12-13 | `P9` | silent-paraphrase | `then these loads go to scoring gate where a rule based gate score every lead` | `a rule-based gate scores every lead` | agent A1, STEPS.yaml | open — restore the verbatim words. |
| 2026-12-13 | `P10` | silent-paraphrase | `then all leads go to AI That verify Gates work if any leads get any Problem an AI Agent Fix those verify which is right? AI or Gate` | `an AI verifies the gate's work and adjudicates AI-vs-gate disagreements, fixing mis-scored leads` | agent A1, STEPS.yaml | open — "fixing mis-scored leads" answers `P10-A2` (what does the AI fix — the data, the score, or the rules?) by choosing the score, and the owner's question mark ("which is right? AI or Gate") becomes a statement that the AI adjudicates, which leans on `P10-A1`. |
| 2026-12-13 | `P11` | silent-paraphrase | `then all leads which passed go to next phase then a AI set a scheduled time for every lead then every lead sent on that time` | `an AI sets a per-lead scheduled send time; each lead sends at that time` | agent A1, STEPS.yaml | open — restore the verbatim words; `P11-A2` (does this bypass the send-review queue?) remains unanswered either way. |
| 2026-12-13 | `P12` | silent-paraphrase | `if 22500 mails weekly is sending then Strategy is healthy and if mails are going less than 22500 a week then Strategy is un healthy it send a report to owner and Manager before sending mail very Ultra Advanced AI check why this happen is this affect more or less can this recover how to fix it for next week in how much is required to Fix` | `health rule: >=22,500 emails/week is healthy; below is unhealthy, which reports to Owner and Manager and triggers a deep root-cause analysis (why, blast radius, recoverability, next-week fix, cost to fix)` | agent A1, STEPS.yaml | open — the paraphrase turns the owner's "22500" into ">=22,500" (an inequality he did not state), reads "is this affect more or less" as "blast radius" (`P12-A5`), reads "in how much is required to Fix" as "cost to fix" (`P12-A6`), and DROPS "before sending mail", which is the clause that decides whether this phase is a send gate (`P12-A3`). |
| 2026-12-13 | `P13` | silent-paraphrase | `Vectorae check every Folder included Inbox Spam Junk and Sent folder and detect every mail related to that Strategy Get Details Then Draft reply looks Human written with no AI an AI check that score if reply passed it send reply` | `sweep Inbox, Spam, Junk and Sent for every mail related to the strategy, extract details, draft a human-sounding reply, have an AI score it, send if it passes` | agent A1, STEPS.yaml | open — "human-sounding" softens the owner's "looks Human written with no AI", which is the clause `P13-A3` (is any AI disclosure owed?) turns on. |
| 2026-12-13 | `P14` | silent-paraphrase | `a Very Strict Daily audit must run on every Strategy by minimum 7 Agents every Agent check every single thing in very detail and make very detailed easy to understand report and send to Manager only` | `a strict daily audit by at least 7 agents, each checking everything in detail, producing one detailed plain-language report to the Manager only` | agent A1, STEPS.yaml | open — drops the owner's "Very Strict" and "on every Strategy"; "producing one" pre-answers whether the seven agents produce one report or seven (`P14-A1`). |


## Re-run after A1's rework, 2026-12-13

`python3 scripts/program/check_plan_adherence.py` -> exit 1, **one finding**, down from 15.

| date | phase | class | owner's words | what the file says | found in | status |
|---|---|---|---|---|---|---|
| 2026-12-13 | `P0` | invented-scope | the owner asked for no such phase | `Foundation: one orchestrator seam, one run record, one evidence store`, status `blocked` | checker, STEPS.yaml | open — awaiting the owner's decision. ~1,490 estimated lines and two migrations (0133, 0134) the owner did not ask for. A1 kept the phase, set it and all five of its steps to `blocked`, gated it on `OWNER-DECISION-P0`, and placed it at item **0** rather than item 1 of the order of work. The finding stands regardless: a status an agent sets cannot clear the agent's own invented scope. |

The 14 `silent-paraphrase` findings above are **resolved**: a script compared the 14
`**Verbatim owner requirement:**` lines in PLAN-OF-RECORD.md byte-for-byte against
`owner_requirement` in STEPS.yaml -> 14 of 14 exact, 0 mismatches. Each reading now sits in a
separate `restatement` field opening "NOT AUTHORITATIVE". The owner's spelling and spacing are
preserved untouched (`ho do`, `3 -5 years`, `which is right? AI or Gate`, `these loads`, `22500`).

The `assumed-scope` findings are resolved by withdrawal, not by answer: P7's `3 -5 years` is
restored as the owner's EXAMPLE rather than a threshold, P12's `before sending mail` is restored
verbatim and re-escalated as possibly a send HOLD, P10's three readings of `an AI Agent Fix those`
are enumerated rather than one picked, and P5/P6 are restored as the owner's two separate phases.

### Checker defect found and fixed in the same pass

Every `invented-scope` finding read `STEPS.yaml : phase is being built`, a hard-coded string. P0
is `blocked`, so the checker was wrong about the one fact a reader would verify, and a finding that
misdescribes its subject gets dismissed. It now prints the phase's own status. The finding itself is
unchanged — blocked invented scope is still drift. Pinned by
`tests/test_plan_adherence.py::TestInventedScope::test_a_blocked_invented_phase_is_still_drift_and_is_reported_as_blocked`,
which fails on the tree before the fix (1 failed, 22 passed) and passes after (23 passed).



## Re-run after the owner's answers, 2026-12-13

`python3 scripts/program/check_plan_adherence.py` -> exit 1, **two findings, both the same
invented phase**, split in two when P0 was reduced.

| date | phase | class | owner's words | what the file says | found in | status |
|---|---|---|---|---|---|---|
| 2026-12-13 | `P0` | invented-scope | the owner asked for no such phase | `Foundation, reduced on the owner's approval of 2026-12-13: one run record, one evidence store`, status `not_started` | checker, STEPS.yaml | **open, and deliberately left open.** The owner answered "approve it if it is good", so 640 of the original ~1,490 lines were approved and the rest deferred. His approval does not retroactively make a 15th phase part of the 14 phases he asked for, so the finding must stay visible. |
| 2026-12-13 | `P0b` | invented-scope | the owner asked for no such phase | `Deferred foundation: the orchestrator seam, the contingent erasure gate PR, and the enrichment-merge rule`, status `blocked` | checker, STEPS.yaml | open. The deferred half is still invented scope and is still reported as such, which is the point of splitting rather than deleting. |

**Zero `silent-paraphrase` and zero `assumed-scope` findings.** The eight ambiguities the owner
himself settled are recorded in a top-level `owner_answers` block carrying `answered_by: owner`,
and the answer text was deliberately kept out of the phase bodies the checker scans, so no new
marker could be read as an agent's assumption. His 17 answers are also in PLAN-OF-RECORD.md's
PREAMBLE, after G4 and before `## Phase 1`, because the checker parses ambiguities per
`## Phase N` block and a preamble section cannot be misread as a phase's answer.

Verified independently rather than taken on report: 62 step ids identical to the previous
commit, **zero non-status fields changed anywhere** (title, files, tests, rules, acceptance,
acceptance_exit, estimate_lines, evidence, agent, completed all byte-identical), and `status`
changed on exactly two steps, `P0.2` and `P0.3`. So every acceptance command A1 measured still
stands as measured. All 14 `owner_requirement` fields re-compared byte-for-byte: 14 of 14.

### What the answers did NOT do

They unblocked **two** steps, not eleven. Before: 52 blocked, 10 not_started. After: 50 blocked,
12 not_started. Five escalated ambiguities were deleted and one narrowed, which is real progress
*inside* P2, P3, P7, P12 and P14 — but a step only unblocks when its phase's last blocker goes,
and in no phase but P0 did it. Every other phase retains a blocker the answers do not touch:
provider spend, R-C3 (a new paid dependency), R-L3 (LinkedIn), R-G1 (a sealed file), the owner's
own decision to defer the legal items, or an ambiguity he did not answer.


## Resolved findings

None yet.

## Notes on the detector

- A `silent-paraphrase` finding does not mean the paraphrase is WRONG. Several above are the
  likeliest reading. It means the owner's words are no longer in the file the builders read, so the
  next agent builds against the paraphrase and nobody can tell what was decided from what was
  assumed. The remedy is to quote the owner verbatim in `owner_requirement` and put the reading in a
  separate field.
- The checker allows context around a verbatim quote: `"<owner's exact words> (our reading: ...)"`
  passes. It matches on word boundaries, so tidying the owner's grammar — `what happen` to
  `what happened` — is still reported.
- `blocked_by` and `owner_requirement` are excluded when looking for an answered ambiguity:
  `blocked_by` is the correct place to record that something is NOT answered, and scanning it
  reported A1's refusal of automated LinkedIn reading (R-L3) as an assumption that LinkedIn would be
  used. Measured and fixed 2026-12-13.
