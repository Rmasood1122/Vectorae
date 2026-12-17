# A human-set ICP that actually steers sourcing (`icp_override`)

## The defect, measured live

On 2026-12-11, against this account's own strategies:

```
source_dataset_leads(a45c0562-…) ->
  "No leads found. Add industries, keywords, or locations to your search
   criteria. Update the ICP with update_icp and try again."

update_icp(a45c0562-…) ->
  "No autopilot record for this strategy — run the pipeline first."
```

Two separate defects, and together they left dataset sourcing unsteerable:

1. **The escape hatch was locked.** The refusal named `update_icp`, which
   404'd for a strategy that had never run autopilot — exactly the strategy it
   was refusing. The M-76 shape: a refusal whose stated remedy is unreachable
   in the state that produced it.

2. **Even unlocked it would not have helped.** `source_dataset_leads` calls
   `extract_icp_criteria`, which makes a **fresh model call** on the
   strategy's phase 2/3 research on every run and never read the cached ICP
   `update_icp` writes to `AutopilotLaunch.icp_json`. So the value went
   somewhere nothing on the sourcing path looked.

## The fix

An explicit ICP stored at `strategy.pattern_inputs_json["icp_override"]`.
No migration: that column already exists and already holds the auto-extracted
ICP under `"icp"`.

- `icp_extraction.icp_override(strategy)` — the override, or `None`
- `icp_extraction.set_icp_override(session, strategy, criteria)`
- `icp_extraction.clear_icp_override(session, strategy)`
- `extract_icp_criteria` returns the override when set, **before any model
  call** — so setting one also stops paying for extraction on every run
- `update_icp` no longer 404s without an autopilot record; it always writes
  the override, and updates the autopilot row only when one exists

## Decisions worth keeping

**The key is `icp_override`, not `icp`.** `ensure_pattern_key` owns `"icp"`
and rewrites it on every sourcing run, so an override stored there would be
silently clobbered by the next call — the failure would look like "my ICP
reverted by itself".

**An all-empty override is not an override.** Storing `{}` or all-empty lists
would make `business_dataset.can_filter` return False for ever and sourcing
would refuse with nothing saying why. Such a value reads as `None` and
extraction decides again.

**The override is used exactly as set.** `local_business.apply_to_criteria`
is deliberately NOT applied to it. That function narrows criteria to the
service area, and narrowing a choice a person made by hand is precisely how
an override stops meaning what it says. A local-business account that wants
the narrowing should not set an override.

**The JSON column is reassigned, never mutated in place.** SQLAlchemy does
not see an in-place change to a JSON column: the write is accepted, never
persisted, and only a read-back proves it — the M-74 shape. `set_` and
`clear_` both rebuild the dict and call `flag_modified`.

**Only `CRITERIA_KEYS` are stored**, so a caller cannot smuggle a field the
filter path never reads and then wonder why it did nothing.

## What this does not fix

**Which fields filter the dataset.** `business_dataset.filter_clauses` reads
**industries, keywords and locations only**. Titles and company sizes are
carried onto the lead — the send gate and F-P-T-A Fit read them — but they
never narrow a dataset search. An override of titles alone still leaves
`can_filter` False.

**Locations against registry data.** `_location_clause` ANDs the parts of a
location: "Dallas, Texas" becomes `state='tx' AND (city='dallas' OR
county='dallas')`. Measured on 2026-12-06, TDLR's A/C Contractor file has
`BUSINESS CITY, STATE ZIP` **0.0% populated** (0 of 20,514 rows); only `NAME`
(100%) and `COUNTY` (99.7%) are reliable. So on that data **any** location in
the ICP returns zero rows. Prefer industries and keywords. Fill rates differ
per licence type — Electrical Contractor is 99.9% — so check per file, never
once.

**The plan lead limit.** A strategy at `max_leads_per_strategy` refuses before
criteria are even read ("This strategy has reached its plan lead limit"). That
is a different refusal with a different remedy and is untouched here.

## Evidence

`tests/test_icp_override.py` (8) and `tests/mcp/test_update_icp_override.py`
(4). Before the change, 7 of 8 and 2 of 4 were red. Two sabotage runs: making
`extract_icp_criteria` ignore the override turns the two tests that assert it
decides red; restoring the in-place JSON mutation turns 5 red, including the
read-back test. 359 passed across the ICP, dataset, autopilot and discovery
suites.

## 2026-12-17 — two readers that could not see the ICP (GAP-LI-07, GAP-LI-08)

Both are the same shape: a stored ICP that the code which should act on it never
read.

**GAP-LI-07 — LinkedIn connection matching.**
`linkedin_network._latest_icp` selected `LeadBatch.icp_criteria_json` of the
newest batch of *any* strategy on the product, and nothing else. So the ICP a
person edits reached the connection matcher only once a new lead search happened
to run, and until then editing the ICP changed nobody. It now walks the product's
strategies newest-first and takes, per strategy, the explicit
`icp_override` and then `pipeline_run.known_icp`. Still no model call, so the
weekly refresh stays free. Matches remain keyed on the **product**, so two
strategies on one product still collapse into one match set — newest strategy
wins rather than newest batch. Splitting that needs `strategy_id` on
`linkedin_connection_matches`, i.e. a migration: reported, not fixed (R-C1).

**GAP-LI-08 — `PATCH /strategies/{id}/icp`.**
`icp_criteria.update_icp_criteria` wrote `strategies.icp_criteria_json` alone.
No filter, scorer or sourcing path reads that column; its only non-CRUD reader is
`strategy_write.create`, which copies it onto a new strategy as a default. So a
user editing "their ICP" through the documented endpoint changed who gets sourced
by nothing at all. It now also writes the override, which
`extract_icp_criteria` returns before any model call. An ICP carrying no
filterable key **clears** the override instead of storing an all-empty one, which
would make `business_dataset.can_filter` False for ever with nothing saying why.

Tests: `tests/test_linkedin_network.py::TestMatching::test_the_icp_the_user_edited_beats_a_stale_lead_batch`
and `tests/test_icp_endpoints.py::TestPatchIcpCriteria::test_patch_reaches_the_icp_the_pipeline_actually_reads`,
both red before their fix. `tests/test_linkedin_network.py::TestMatching::test_uses_the_icp_the_strategy_already_extracted`
stays green unchanged — the batch path still works, through `known_icp`'s second
step — so no assertion was weakened (R-G2).

## Open, reported not fixed (R-C1)

* **GAP-LI-09.** `pipeline_run.known_icp` does not read the override either: it
  reads the autopilot row, then batches, then `stored_icp`. `update_icp` (the
  connector tool) works around this by writing the autopilot row too; a `PATCH`
  to the REST endpoint does not. So the daily sourcing job can still skip a
  strategy whose ICP was just edited through the API. Pinned by an assertion in
  `test_patch_reaches_the_icp_the_pipeline_actually_reads` rather than changed,
  because it gates daily sourcing for every strategy.
* **`locations` and `company_size_ranges`** are still dropped by
  `linkedin_network._profile`, and cannot be honoured for connections at all:
  `LinkedInConnection` has no location, industry or size column, and LinkedIn's
  Connections.csv carries none. Surfacing which ICP keys were used, rather than
  implying a location filter applies, is the honest fix and is not in this change.
