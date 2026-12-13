# Run Pipeline v2: the rule-based scoring gate

Phase P9 of `docs/program/run-pipeline-v2/STEPS.yaml`. The owner's words: "then these
loads go to scoring gate where a rule based gate score every lead then all leads go to AI
That verify Gates work". This change builds the rule-based gate only. The AI verifier is
P10 and is not built here.

## What it is

`app/services/scoring_gate.py` (score) gives a lead a total out of 95, a pass or fail
against a threshold, and one row per rule. It is deterministic: no model call, no network,
and no clock of its own (the caller passes `now`). It scores every lead it is given,
including one about which nothing is known.

It changes nothing. It does not move `Lead.status`, writes to no table, is not on the send
path (R-L1) and **is called by nothing yet**. The switch a future caller reads is named
`scoring_gate_enabled`, default off; it is not registered in the settings table by this
change, so `app/services/scoring_gate.py` (enabled) treats the unknown key as off.

## The rules

| Rule id | Max | Reads | Points |
|---|---|---|---|
| `email_verification` | 25 | `Lead.status`, whether `Lead.email` is set | verified 25, flagged 10, dropped 0 |
| `title` | 15 | `Lead.title` | owner or chief 15, director 12, manager 8, any other title 5 |
| `industry` | 15 | `Lead.ai_score_factors["industry_match"]` | industry match 15, company-words match 11, known mismatch 0 |
| `fpta` | 25 | `Lead.fpta_fit`, `fpta_problem`, `fpta_timing`, `fpta_access` and each dimension's evidence flag in `Lead.fpta_reasons_json` | 25 x the weighted sum of measured dimensions / 100, rounded down |
| `live_evidence` | 15 | unsolved `lead_evidence` rows: per kind, the last time it was seen unsolved | fresh problem 10, plus fresh timing signal 5; stale scores 0 |

The maximum is 95 and the pass threshold is 50. The maximum is not 100 because a sixth rule
worth 5 was removed (see "The owner's decisions" below) and the remaining weights were left
as chosen rather than re-scaled. A problem is kind `pain` or `website_problem`; a timing
signal is `hiring_signal`, `funding` or `news`; `tech_stack` earns nothing. Fresh means seen
unsolved strictly under 90 days before `now` -- the owner's window, read from
`app/services/pain_freshness.py` (FRESH_WINDOW_DAYS), not a number kept here.

**Every weight and the threshold are chosen, not measured.** No meeting has been booked
through this system (GAP-PRICE-04), so there is no outcome to fit them to. They are named
constants in `app/services/scoring_gate.py` (PASS_THRESHOLD). The 90 days is the owner's.

## The owner's decisions, 2026-12-13

Typed by the owner on 2026-12-13; neither is an agent's choice.

**1. Website findings count toward the score.** A problem found on a lead's site scores
through the `live_evidence` rule: `website_problem` is one of the problem kinds, worth 10
when fresh. It gets there **only** as a dated, sourced row in `lead_evidence`, written by
`app/services/website_problems.py` (reconcile). The gate does **not** read the website
reader's stored record (`enrichment_json["website"]`), and the reader's own guard test
(`tests/test_lead_website.py`, test_it_is_wired_into_no_prompt_and_no_score) still fails if
any scoring module names the reader; that test is unchanged. The first build of this gate
had a sixth rule that read the record's status (5 points); it stays removed, which is why
the maximum is 95. The path is pinned end to end by
`tests/test_run_pipeline_v2_cross_module.py`
(test_a_website_finding_counts_toward_the_score_through_its_evidence_row).

**2. An asserted title "Owner" keeps full title points.** Open-data sources carry no job
title, and `app/services/lead_source_catalog.py` (ASSUMED_OWNER_TITLE) writes "Owner" on a
row that names a contact. The `title` rule scores it as it scores a sourced owner: 15. The
gate cannot tell the two apart and, by this decision, is not asked to. Pinned by
`tests/test_run_pipeline_v2_cross_module.py`
(test_the_asserted_owner_title_keeps_full_title_points).

## One freshness rule, shared with the freshness reader

The gate has no window of its own. Whether an observation is fresh, stale or solved is
decided by `app/services/pain_freshness.py` (classify), which the gate imports and calls
twice: when it reads the rows (`app/services/scoring_gate.py` (inputs_from)) and when the
rule runs on its recorded inputs (`app/services/scoring_gate.py` (rule_live_evidence)).

| Question | Answer, for both modules |
|---|---|
| Fresh | seen unsolved **strictly under 90 days** before `now` (89 days fresh, 90 not) |
| Aged from | the last time it was seen unsolved (`detail_json["last_seen_at"]` when usable), else `observed_at` |
| Solved | `fixed_at` is set, **or** its source reports it closed (`detail_json["still_open"]` is false). Not live evidence; left out of `newest` and `live_count` |
| Stale | scores **nothing** (it scored 3 and 1 before) |

Before this the gate called 180 days fresh, scored a closed job post as a fresh timing
signal and gave stale evidence points, so a lead the freshness reader held back could be
scored as having a live problem. `VERSION` is 2 for this change.

**The kinds are one list.** `app/services/pain_freshness.py` (PAIN_KINDS) says what a pain
is; `app/services/scoring_gate.py` (PROBLEM_KINDS) is derived from it. One kind is
deliberately **both**: `hiring_signal` is a pain for the freshness reader (a fresh, open
vacancy moves a lead forward) and, for the gate's points, a timing signal worth 5 rather
than a problem worth 10. That overlap is named, `app/services/scoring_gate.py`
(PAIN_AND_TIMING_KINDS), and a test fails if either list changes without the other.
`funding` and `news` are timing signals and not pains; `tech_stack` is neither.

## How an unknown is treated

A rule with nothing to go on scores **zero**, the rule's minimum, with `evidence: false`
and a reason naming what was missing. So within every rule an unknown never outranks a
known-bad value.

This is deliberately not what the two existing scorers do, and neither is changed here:

- `app/services/lead_scoring.py` (seniority) answers 0.4 for a missing title and 0.3 for a
  known junior one (MEMORY M-53). The gate calls it only for a title that exists.
- `app/services/lead_scoring.py` (industry_match) answers 0.5 when it had nothing to
  compare and 0.15 for a known mismatch. The gate reads 0.5 as unknown (0 points, no
  evidence) and 0.15 as a known mismatch (0 points, evidence).
- `app/services/fpta_scoring.py` (NEUTRAL) puts a dimension with nothing on file at a
  floor. The gate counts a dimension only when its stored record says `evidence: true`;
  for a record stored before that flag existed it asks
  `app/services/fpta_scoring.py` (has_evidence) of the stored signals.

Two outcomes are zero points **with** evidence, because they are findings and not gaps: a
dropped lead, and an industry known not to be the strategy's.

## The breakdown, and what P10 can check

`GateResult.to_json()` returns:

```
{"version": 1, "lead_id": "...", "as_of": "<now, ISO>", "total": 73, "max_total": 95,
 "threshold": 50, "passed": true, "unknown_rules": ["..."],
 "rules": [{"rule_id": "...", "points": 25, "max_points": 25, "evidence": true,
            "reason": "...", "inputs": {...}}]}
```

`inputs` is everything the rule read, as plain JSON. Each rule is a pure function of that
dict, so `app/services/scoring_gate.py` (recompute) can run every rule again on a stored
breakdown and list whatever does not follow: a point value, an evidence flag, a reason, a
rule missing or invented, the total, the pass flag. It cannot tell whether the recorded
inputs were true of the lead; that is the verifier's question.

A breakdown holds a status, a job title, scores, dates and counts. It never holds an
address, a name, a phone number or an evidence row's text (R-S5).

## Tenancy

`app/services/scoring_gate.py` (load_inputs) and `score_lead` are the only functions that
read the database. Both find the lead through
`app/services/crm_service.py` (owned_leads_select), so another account's lead answers
`None`, the same as an id that does not exist, and none of its evidence rows is read
(R-C4). `inputs_from` and `evaluate` read no table; they take a lead and its live evidence
rows from a caller that already holds them.

## Limitations

- Nothing calls the gate and nothing stores its result.
- The weights and threshold are unproven. A verified owner with no score and no evidence
  totals 40 and fails.
- `email_verification` reads the current status. A lead past the verifier
  (`contacted`, `replied` and later) records no verification result in its status and
  scores zero there with `evidence: false`; the gate is meant to run before enrolment.
- `industry` and `fpta` need the lead to have been scored by the existing scorers, both
  behind their own switches. An unscored lead earns nothing from 40 of the 95 points.
- `industry_match` is 0.5 both when the lead has no industry and when the strategy
  declares none; the gate cannot tell the two apart.
- An open-data lead's asserted title "Owner" earns the full 15 points like a sourced one.
  That is the owner's decision of 2026-12-13 (above), not an oversight.
- A stored breakdown with `version` 1 was made by the 180-day rule and does not pass
  `recompute` under version 2. Nothing stores a breakdown yet.
- At most the 200 newest live evidence rows are read
  (`app/services/lead_evidence.py` (live_for_lead)).
- Tests are offline on SQLite (`tests/test_scoring_gate.py`); the file is not sealed
  (GAP-GATE-06).

## Wiring, not done here

`scoring_gate_enabled` was registered on 2026-12-13 in
`app/services/system_settings.py` (DEFAULTS), default False, pinned by
`tests/test_run_pipeline_v2_flags.py`. Still to do when this was written: call `evaluate` for
each surviving lead after the existing scorers have run in the lead batch's finalize
stage, and add a JSON column for the breakdown through a new migration (R-C5). Whether a
failing lead is held, dropped or only reported is a product decision not taken here.

## Wired 2026-12-13: a failing lead is DROPPED (still off)

`app/workers/lead_tasks.py` (apply_scoring_gate_impl) runs as an optional step
of the finalize stage, after the existing lead scoring and before the
`lead_sourced` webhook, only while `scoring_gate_enabled` is stored `true`.

* Each lead of the batch that is not already dropped is scored with
  `score_lead`; the breakdown is stored in `leads.scoring_gate_json`
  (migration `0135_run_pipeline_v2_wiring`).
* **Owner decision 2026-12-13: a lead that fails is dropped.** Status
  `dropped`, `enrichment_json["dropped_reason"] = "failed_scoring_gate"`, the
  status it held kept in `scoring_gate_dropped_from`, live enrolments stopped
  by `sequence_engine.stop_for_status`. `lead_recovery` classifies the reason
  as terminal: its recovery re-runs the email chain, which would pay the
  verifier again and undo the gate without asking it. Nothing re-gates a lead.
* **Dropped only from `verified` or `flagged`.** Three failing leads are
  recorded and left (`failed_not_dropped`): one whose email is not settled
  (`email_found`), a call-only lead, an imported customer.
* `summary_json["scoring_gate"]`: `evaluated`, `passed`, `failed`, `dropped`,
  `failed_not_dropped`, `threshold`, `verifier`. The owner's target is stated
  in leads PASSING the gate, so `passed` per batch is the number to add up.
  The threshold is the module's and was not changed.
* A gate that raises drops nobody and the batch stays finalized.

## Order of scoring (OPEN, owner decision)

F-P-T-A is scored at ENROLMENT (`app/services/sequence_engine.py`, through
`fpta_scoring.score_for_enrollment`). The gate runs in finalize, which is
BEFORE enrolment. So for a freshly sourced lead the gate's F-P-T-A rule has
nothing to read and gives 0 of its 25 points, every time. This is M-52's
shape: the evidence the gate asks for is produced one step later.

What that does to the pass rate, measured by running `score` on 2026-12-13
(VERSION 2, pass mark `PASS_THRESHOLD` = 50 of 95):

* **Maximum reachable at gate time: 70 of 95** (email 25 + title 15 +
  industry 15 + live evidence 15). The pass mark IS reachable.
* With no live evidence on record -- every lead while the website reader or
  website problems is off -- the maximum is **55**: a `verified` lead passes
  only with BOTH a full title score and a full industry match (25 + 15 + 15);
  losing either one leaves 40 and it is dropped.
* A `flagged` lead scores 10 for email, so its maximum is 40 without live
  evidence (always dropped) and 55 with it.

So with the gate ON as wired, the pass rate is set almost entirely by title,
industry match and whether the evidence stages are on, not by F-P-T-A. The
choices: move the gate to enrolment (after F-P-T-A exists), score F-P-T-A in
finalize before the gate (a model call per lead, paid at sourcing time), or
lower the pass mark for the finalize gate. None was taken here, and the
threshold was not changed. Until one is, the owner's 90,000 passing leads a
month should be read against `summary_json["scoring_gate"]["passed"]` with
this ceiling in mind.
