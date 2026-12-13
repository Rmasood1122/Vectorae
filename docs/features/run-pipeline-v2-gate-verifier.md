# Run Pipeline v2: an AI checks the scoring gate (P10)

Owner requirement, verbatim: "then all leads go to AI That verify Gates work if any leads
get any Problem an AI Agent Fix those verify which is right? AI or Gate then all leads
which passed go to next phase".

Status: built, called by nothing, switched off. No lead is checked by it today.

## What it does

`app/services/gate_verifier.py` (review) takes one stored gate breakdown, the output of
`app/services/scoring_gate.py` (GateResult), and works in this order.

1. **Re-check, no model.** `app/services/scoring_gate.py` (recompute) runs every rule
   again on the inputs the breakdown records. Anything that does not follow is a gate
   bug: outcome `gate_wrong`, `decided_by: gate_bug`, the rule id in `gate_bug_rules`
   (`breakdown` for the total, the threshold, the pass flag or an unknown rule). The model
   is not asked. The final result is the rules run again on the recorded inputs.
2. **Model check.** One call per lead. The model is shown, per rule, our description of
   how the rule scores, the recorded inputs and the gate's points, evidence flag and
   reason. It answers `agree` or `disagree` per rule, with a reason and the one input it
   relied on, by name and value.
3. **Who is right** is decided by code in `app/services/gate_verifier.py` (arbitrate),
   never by a model. An objection is accepted only when all three hold: the input and
   value it cites are in the recorded inputs; a correction from the closed list below
   changes that value; the rule run again on the corrected inputs gives different points
   or a different evidence flag. Otherwise the gate stands.
4. **The fix** is that correction and nothing more. It is applied to a copy; the gate's
   own breakdown is never edited. Each one is recorded with the rule id, the correction
   type, the input, before and after, the points before and after, and `right: ai`.

The gate it re-checks is `scoring_gate.VERSION` 2: the `live_evidence` rule takes fresh,
stale and solved from `app/services/pain_freshness.py` (classify) and scores stale evidence
0. The verifier's own description of that rule is built from the gate's constants
(`app/services/gate_verifier.py` (_HOW)), so it cannot state a window the gate does not use.
A real gate result over real evidence rows is passed through `review` in
`tests/test_run_pipeline_v2_cross_module.py`.

## The AI cannot raise a lead from fail to pass on its opinion

The model's words never become points. Every number in the final breakdown comes from
`app/services/gate_verifier.py` (_rebuild), which runs the gate's own rules and takes no
argument that carries a model's text. So the final breakdown always passes `recompute`,
and `passed` is always the total against `PASS_THRESHOLD`. A fail can become a pass only
through a listed correction. The model's part is to point at where to look.

That has a consequence worth stating: the listed corrections could be run on every lead
with no model at all, for nothing. The model call adds a second reader, not a second
authority.

## The closed list of corrections

`app/services/gate_verifier.py` (correction_for) is the whole list. An input or a
misreading it does not name cannot be corrected.

| Type | What it undoes | Inputs it applies to |
|---|---|---|
| `case_whitespace` | a status that is a known value once trimmed and lower-cased | email `status` |
| `boolean_as_text` | the text `true` / `false` where the rule wants a boolean | `has_email`, `dimensions.<name>.evidence` |
| `number_as_text` | a plain decimal stored as text | `industry_match`, `dimensions.<name>.score` |
| `timestamp_whitespace` | an ISO timestamp with spaces around it | `as_of`, `newest.<kind>` |
| `title_abbreviation` | C.E.O., V.P., G.M., SVP, EVP, Sr, Mgr, Dir, Pres written out | `title` |

Read from the code, not measured on live data: `app/services/scoring_gate.py`
(inputs_from) produces typed values today (an enum's value, a boolean, numbers, its own
timestamps), so on a breakdown it built, only `title_abbreviation` can find anything.
The other four guard a breakdown written by another route or changed in storage.

`title_abbreviation` changes who can pass: "V.P. Operations" scores 5 as written and 12
written out. The table is deliberately short. "MD" is left out (managing director or a
physician), and so is every synonym that is a judgement ("Proprietor" for owner).

## Outcomes

| Outcome | Meaning | `decided_by` |
|---|---|---|
| `disabled` | flag off; breakdown returned untouched, not even re-checked | `gate` |
| `gate_wrong` | the breakdown does not follow from its inputs | `gate_bug` |
| `agreed` | the model agreed with every rule | `gate` |
| `gate_upheld` | the model objected; no listed correction supports it | `gate` |
| `corrected` | at least one objection was supported and applied to a copy | `ai_correction` |
| `model_unsupported` | the answer brought in something not recorded; discarded whole | `gate` |
| `not_verified` | the call failed, the answer was the wrong shape, or the run cap was reached | `gate` |

An answer is discarded whole when any entry cites an input that is not recorded, a value
that is not the recorded one, objects without citing an input, or gives a reason holding
a number that appears nowhere in what the model was shown. One invented item is enough.

`app/services/gate_verifier.py` (verify_many) returns the per-lead results and counts:
`agreed`, `corrected`, `gate_bugs`, `not_verified`, `model_unsupported`, `gate_upheld`,
`disabled`, `passed`, `failed`, `model_calls`, `leads`.

## The prompt (R-L5, R-S5)

`app/services/gate_verifier.py` (build_prompt). Every recorded string and every gate
reason goes through `app/services/prompt_safety.py` (inline), under its `NOTICE`.
Anything shaped like an email address or a phone number inside a string is replaced
first. The lead's id is not sent. A breakdown holds no name, address or phone number.
Because `inline` folds spaces, a value recorded with extra spaces is marked as such in
our own words, or the model could not see the cause.

## Cost and limits

- One call per lead, at most `MAX_MODEL_CALLS` (50) per `verify_many` call; the rest
  keep the gate's result as `not_verified` with note `run_cap_reached`. A gate bug uses
  no call.
- Metered under the existing `lead_scoring` purpose, which the account's daily cap
  already stops (`app/services/usage_meter.py` (ACCOUNT_CAPPED_PURPOSES)). A refused
  call is a failed call: the gate stands.
- Unmeasured estimate: the prompt is about 4,000 characters with the system text
  (about 1,200 input tokens) and the answer about 300 output tokens. At 3 and 15 US
  dollars per million tokens that is about 0.008 dollars a lead, 8 dollars per 1,000
  leads, 0.40 dollars for a capped run. No real call has been made; the token counts
  are character counts divided by a guessed ratio.

## The flag

`gate_verifier_enabled`, off. Registered on 2026-12-13 in
`app/services/system_settings.py` (DEFAULTS) with a default of False, pinned by
`tests/test_run_pipeline_v2_flags.py`; `app/services/gate_verifier.py` (enabled) still
reads an unknown key, an unreadable table and any value but the bool True as off.

## Limitations

- **This is a new AI touchpoint with no inventory entry and no golden set.** Those files
  (`tests/ai-golden-cases/MANIFEST.md`, `evals/`) are gate-side and were not edited
  (R-G1). The prompt's quality is unmeasured: no real model has read it, and how often a
  model objects, objects correctly, or adds a number is unknown.
- It cannot tell whether a recorded input was true of the lead. It only reads what the
  gate recorded.
- The "fact not in the inputs" check is structural: a cited input, its value, and digits
  in the reason. An invented fact written in words with no number passes that check; it
  still cannot change a score, because only a listed correction can.
- The number check is by digits. Small numbers that appear in a timestamp (hours, days)
  are in the prompt and so are allowed in a reason.
- The model's reason is stored in `disagreements` with address and phone shapes removed.
  It is model text derived from untrusted input and must be wrapped again before it
  reaches any prompt.
- One input per rule per answer. Two misread inputs in one rule take two runs.
- A gate bug's final result trusts the recorded inputs and re-runs the rules on them.
- Tests are offline with the fake model (`tests/test_gate_verifier.py`); the file is not
  sealed (GAP-GATE-06).

## Wiring, not done here

Register `gate_verifier_enabled` (default off) in the settings table. In the lead
batch's finalize stage, right after the scoring gate has produced each surviving lead's
breakdown, call `verify_many(db, breakdowns, user_id=<owner>)` once per batch. Store
`Verification.to_json()` beside the gate's breakdown in a new JSON column through a new
migration (R-C5), and the counts on the batch summary. Note that the usage meter commits
the session when it records a real call. What a failing lead then does (held, dropped,
reported) is the same open product decision as the gate's.

## Wired 2026-12-13 (still off)

`app/workers/lead_tasks.py` (apply_scoring_gate_impl) calls `verify_many` ONCE
per batch, only while BOTH `scoring_gate_enabled` and `gate_verifier_enabled`
are stored `true`; the verifier's flag alone does nothing. Every breakdown is
committed before the call (the usage meter commits the session). The failing
breakdowns are handed over first, so the per-run cap on model calls is spent
on the leads about to be dropped. Each `Verification.to_json()` is stored in
`leads.gate_verification_json`, and its `passed` is the final answer the drop
follows. The batch's `verifier_counts` are in `summary_json["scoring_gate"]`.
