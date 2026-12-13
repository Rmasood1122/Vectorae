# Run Pipeline v2: the rule-based scoring gate

Phase P9 of `docs/program/run-pipeline-v2/STEPS.yaml`. The owner's words: "then these
loads go to scoring gate where a rule based gate score every lead then all leads go to AI
That verify Gates work". This change builds the rule-based gate only. The AI verifier is
P10 and is not built here.

## What it is

`app/services/scoring_gate.py` (score) gives a lead a total out of 100, a pass or fail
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
| `website` | 5 | `Lead.enrichment_json["website"]["status"]` | read 5 |

The pass threshold is 50. A problem is kind `pain` or `website_problem`; a timing signal is
`hiring_signal`, `funding` or `news`; `tech_stack` earns nothing. Fresh means observed 180
days before `now` or later.

**Every weight, the threshold and the 180 days are chosen, not measured.** No meeting has
been booked through this system (GAP-PRICE-04), so there is no outcome to fit them to. They
are named constants in `app/services/scoring_gate.py` (PASS_THRESHOLD).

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
{"version": 1, "lead_id": "...", "as_of": "<now, ISO>", "total": 78, "max_total": 100,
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
  behind their own switches. An unscored lead earns nothing from 40 of the 100 points.
- `industry_match` is 0.5 both when the lead has no industry and when the strategy
  declares none; the gate cannot tell the two apart.
- An open-data lead's asserted title "Owner" earns the full 15 points like a sourced one.
- At most the 200 newest live evidence rows are read
  (`app/services/lead_evidence.py` (live_for_lead)).
- Tests are offline on SQLite (`tests/test_scoring_gate.py`); the file is not sealed
  (GAP-GATE-06).

## Wiring, not done here

Register `scoring_gate_enabled` (default off) in the settings table, call `evaluate` for
each surviving lead after the existing scorers have run in the lead batch's finalize
stage, and add a JSON column for the breakdown through a new migration (R-C5). Whether a
failing lead is held, dropped or only reported is a product decision not taken here.
