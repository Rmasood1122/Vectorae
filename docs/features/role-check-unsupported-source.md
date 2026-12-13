# A role check is not spent on a source that cannot answer it

## The defect

`champion_tracker.reverify` re-verifies a lead's role by enriching it through
the lead source and comparing the person it returns:

* `read_person` returns `None` unless `enrichment["person"]` is a non-empty dict.
* `DatasetLeadSource.enrich` returns `EnrichedLead.from_raw(lead, {"organization": {...}})`
  — **no `person` key**. A business-registry row names a company, not a human.
* `compare(lead, None)` returns `not_found`.

Since #399 made sourcing dataset-only, that is **every lead**: one budget unit
(`ROLE_CHECK_UNITS`) and one `EnrichmentAttempt` ledger row per lead, retried on
the `RETRY_AFTER_NOT_FOUND` 7-day schedule for ever, for an answer that cannot
exist.

It is also a **false signal**, not only waste: `not_found` is indistinguishable
from "we looked and this person is gone", which is what the outcome means for a
source that can answer.

Worth noting: `read_person`'s field mapping is Apollo's, imported from
`app/integrations/apollo.py`, and its own docstring marks it `UNVERIFIED`. It
was written for a provider this product no longer sources from.

## The fix

A source declares whether it has person records. `DatasetLeadSource` sets
`provides_person = False`; `reverify` reads
`getattr(source, "provides_person", True)` and, when it is false:

* spends nothing and calls `enrich` not at all,
* writes no ledger row,
* records the outcome `unsupported_source`, its own value rather than `not_found`,
* schedules **no retry** (`retry_after=None`) — the limit is structural, so
  re-asking weekly can never change the answer.

The check runs before the budget check and before `enrich`. The default of
`True` means every existing adapter is untouched; none of them declares the
attribute.

## Not changed (R-C1)

* `compare()`, the 7-day retry for a genuine `not_found`, and every other
  outcome are untouched.
* Nothing is unblocked by this: a `not_found` was never a send gate, so no
  message was held by it. This removes waste and a false signal, not a blocker.
* `read_person`'s unverified Apollo field mapping is reported, not rewritten.
* No source gains person data. Whether decision-maker data should be bought for
  dataset leads at all is a product decision.

## Tests

`tests/test_role_check_unsupported_source.py` — the source is never called, the
outcome is not `not_found`, no ledger row, no 7-day retry, and a person-capable
source (declared or undeclared) is unaffected. Six tests, all red before the
change. `tests/test_champion_tracker.py` is sealed (R-G1) and passes unchanged.
