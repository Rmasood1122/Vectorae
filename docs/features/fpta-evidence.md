# F-P-T-A: a floor is not a measurement

## What it does

Every F-P-T-A dimension now records whether its number rested on **evidence**
or on the dimension's **no-evidence floor**, and a run whose scores are
mostly floors says so in the log.

```python
lead.fpta_reasons_json["problem"]
# {"score": 25, "baseline": 25, "evidence": False,
#  "reason": "Problem evidence: No visible problem signal — scored on no
#             evidence, so this is the default floor, not a measurement.",
#  "signals": ["No visible problem signal"]}
```

## Why

GAP-LV-02: F-P-T-A coverage on the one active strategy was **1 lead in
542**, and that lead scored 38/weak with **problem 25 and timing 30** — the
floors, not findings. `WEIGHTS` puts 0.30 on Problem and 0.20 on Timing, so
for a registry lead half the score is a constant, and a wrong ICP produces
the same number as a right one. The ICP cannot be **falsified** by the
score.

Nothing recorded which numbers were measurements, so "38" read like a
weak-but-real assessment of a real prospect.

### A sharper finding, found while pinning the arithmetic

The diagnosis that opened this work said Fit caps at 50 without a title.
Executing it gives **66**, and the reason matters:

```python
# app/services/lead_scoring.py
return 0.3 if title else 0.4   # unknown title: slightly above a known junior one
```

An **absent** title scores 0.4; a **known junior** title scores 0.3. So a
lead with no person on file outranks a lead known to be junior, and 0.40 of
Fit is carried by a person who may not exist. That is pinned by a test now
(`test_an_absent_title_scores_as_an_average_one`), including the inequality
itself, so changing it is a deliberate product decision.

## The rules

- Each dimension emits one exact sentinel when it had nothing to go on:
  `NO_FIT_EVIDENCE`, `NO_PROBLEM_EVIDENCE`, `NO_TIMING_EVIDENCE`,
  `NO_ACCESS_EVIDENCE`. The string is defined once, written by the signal
  function and read by `has_evidence`, so the flag cannot drift from the
  signal.
- **Fit** reports `NO_FIT_EVIDENCE` only when title, industry **and**
  headcount are all absent. With no firmographics, the signals it used to
  emit were statements about absent data — "Industry is outside the ICP" is
  really about the company *name* — so they are replaced by one true
  sentence.
- `heuristic_reason` for an evidence-free dimension says it is the floor.
- A run where at least half the scored leads have no evidence on Fit,
  Problem **and** Timing logs a `WARNING`; a minority logs `INFO`; none logs
  nothing.

## What this does NOT change

**No score moves.** This is additive: the floors are still 25 and 30, Fit is
still 66 for a perfectly-matched titleless lead, and three tests pin those
numbers so a later change is deliberate. Changing what an unscoreable lead
*should* score would re-rank every lead in production and is a product
decision (R-C1).

## Reported, not fixed (R-C1)

- **`fit_signals` never reads location.** An ICP's `locations` criterion is
  not scored at all, and `_prospect_line` sends the model `industry` and
  `employees` but no city or state. So geography affects sourcing and
  compliance but not Fit.
- The dataset enrich payload therefore gained nothing from adding `state` /
  `postal_code`: no consumer reads `_org()["state"]`, so it would be dead
  data. The state the pipeline *does* need is in
  `enrichment_json["raw"]`, where `domain_lookup.lead_country` reads it
  (`docs/features/domain-geography.md`).
- A register correction: GAP-LV-02 says dataset rows carry "no title, city,
  state, country or employee count". City and country **are** passed
  (`dataset_lead_source.enrich`); title (until
  `docs/features/dataset-title.md`), state and headcount were the real gaps.

## Tests

`tests/test_fpta_evidence.py` (15 cases): `has_evidence` for all four
dimensions with and without evidence; the three pinned score values
including the absent-vs-junior title inequality; the flag reaching
`fpta_reasons_json`; the reason text for a floor and for real evidence; and
the batch log — a warning when every lead is unfalsifiable, silence when one
has real evidence.
