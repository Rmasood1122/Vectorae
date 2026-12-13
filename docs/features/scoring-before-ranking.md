# Lead scoring happens before the ranking it drives

## The defect

`outreach_segment._rank` orders candidates by `lead.fpta_overall`, NULL last:

```python
return (fpta is None, -(fpta or 0), likelihood is None, -(likelihood or 0), index)
```

The only automatic scorer is `fpta_scoring.score_for_enrollment`, called from
`sequence_engine.enroll_leads` (`app/services/sequence_engine.py:433`) — **after**
the segment has been chosen. Its own docstring says so: *"the enrollment has
already been decided by the time this runs"*. And `grep fpta
app/workers/lead_tasks.py` returns nothing, so the lead pipeline never scores.

So on every sweep the ranker read `None` for every candidate, all of them tied,
the order fell through to `index` (arrival order), and the score was written to
the leads that had already been picked arbitrarily. The 3-per-employer and
50-per-sweep caps (GAP-OUT-01) were therefore applied to an unranked list: the
numbers chose *how many*, never *which*. Same shape as GAP-UI-01 — a working
mechanism with no caller.

## The fix

`outreach_segment.score_for_ranking(session, leads)` scores the whole candidate
pool before `select_for` ranks it, from the two places that actually enrol:
`autopilot.advance` and `standing_enrollment`.

**`use_model=False` is the point.** Widening scoring from "the 50 we picked" to
"every candidate" must not multiply model spend, so the ranking pass computes
the deterministic baseline (`fpta_scoring.baselines`) only: no model call,
nothing to meter, nothing a spend cap can refuse.

The model pass still happens, at enrollment. `score_for_enrollment` previously
took only leads with `fpta_scored_at IS NULL`; it now also takes leads whose
stored `fpta_method` is `"heuristic"`. A heuristic-only score is either this
ranking pass's automatic baseline or a model attempt that failed, and both
should be refined once the lead is really enrolled. A score the model reached
is `"model"` or `"mixed"` and is never touched, so the rule that a score a
person has read is not silently overwritten still holds.

It is deliberately **not** called from `select_for`: `explain()` runs that to
preview a sweep for the UI and the launch record, and promises it does not
write. Callers score, then select.

`score_for_ranking` never raises — ranking is an improvement, not a gate.

## Not changed (R-C1)

* No score value, weight or threshold moved. `seniority`'s 0.4-for-unknown
  above 0.3-for-junior (M-53) is untouched, so an unscoreable lead still
  outranks a known-junior one — now visibly, on a real number.
* `min_qualification_score` is still 0 (reported separately).
* Nothing scores during the lead pipeline; leads are still scored no earlier
  than the first sweep that considers them.

## Tests

`tests/test_fpta_ranking_order.py` — every candidate scored, no model call in
the ranking pass, the ranking then follows the score, a score a person has seen
is not overwritten, failure is swallowed, and enrollment still upgrades a
baseline-only score. Five tests, all red before the change.
