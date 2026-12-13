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
| `live_evidence` | 15 | un-fixed `lead_evidence` rows, newest `observed_at` per kind | problem fresh 10 or stale 3, plus timing signal fresh 5 or stale 1 |

The maximum is 95 and the pass threshold is 50. The maximum is not 100 because a sixth rule
worth 5 was removed (see "Owner decision" below) and the remaining weights were left as
chosen rather than re-scaled. A problem is kind `pain` or `website_problem`; a timing signal is
`hiring_signal`, `funding` or `news`; `tech_stack` earns nothing. Fresh means observed 180
days before `now` or later.

**Every weight, the threshold and the 180 days are chosen, not measured.** No meeting has
been booked through this system (GAP-PRICE-04), so there is no outcome to fit them to. They
are named constants in `app/services/scoring_gate.py` (PASS_THRESHOLD).

## Owner decision: the company's own site and scoring

A standing decision is that the reader's stored record of a company's site feeds **no
score and no prompt** (`docs/features/lead-website-reader.md`,
`docs/features/run-pipeline-v2-website-stage.md`). It is pinned by
`tests/test_lead_website.py::TestPromptContext::test_it_is_wired_into_no_prompt_and_no_score`,
which fails when any module in `app/` other than the reader and its two workers names the
reader. The first build of this gate had a `website` rule (5 points when the site had been
read). It broke that decision and was removed; the gate now reads nothing from that record
(`tests/test_scoring_gate.py`, test_the_stored_site_record_feeds_no_rule).

Using the site's read status, or what the reader found, in a score is the owner's call:

1. **Keep the decision.** The gate stays at five rules and 95 points. Nothing to do.
2. **Reverse it.** Restore a rule that reads the record and consciously change that guard
   test in the same change, naming the requirement that changed (R-G2, M-62).

**One path already reaches the gate, and the guard does not cover it.** The `live_evidence`
rule reads un-fixed `lead_evidence` rows, and one of the kinds it scores as a problem is
`website_problem` (up to 10 points when fresh). That is a dated, sourced observation in its
own table, not the reader's record, so the guard test stays green. Nothing in `app/` writes
a `website_problem` row today as far as this change checked, so the path is open and
unused. If the owner's decision is meant to cover it too, remove `website_problem` from
`app/services/scoring_gate.py` (PROBLEM_KINDS).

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

**Open, and it decides what ON does:** F-P-T-A is scored at ENROLMENT
(`sequence_engine`), which is after finalize, so at this point the gate's
F-P-T-A rule (25 of 95 points) has nothing to read for a freshly sourced lead.
A verified owner with an industry match still passes; a flagged lead cannot.
Either the gate moves to enrolment or F-P-T-A is scored earlier -- an owner
decision, not taken here (M-52's shape: the evidence the gate asks for is
produced one step later).
