# Integration dataset fixture

**Status:** shipped. **Rule IDs:** R-G2, R-G4, R-G6, R-C1, R-C9.

## The problem

PR #399 (`d2a06964`, 2026-12-07) took lead sourcing **dataset-only**:
`business_dataset.choose_source` ignores its `requested` argument and returns
`"dataset"` or raises. Nothing in `tests/integration/` seeds the shared
dataset, so every `POST /strategies/{id}/leads/source` queued a batch that
could only come back empty — and **11 tests** that read `items[0]` from the
lead list failed, 6 of them with a bare `IndexError`.

Those 11 kept `verify-backend-postgres` red on `master` from 2026-12-07.
It is a **required check** (`scripts/gate/required_checks.txt`), and
`safe_merge.py` demands a literal `success`, so **no PR in this repository
could merge through the gate** while they were red.

`quick_gate` cannot see any of this: `quick_gate.py` (`offline_test`) excludes
`tests/integration/` by construction, so a green quick gate said nothing about
these tests. The evidence for this change is a named `pytest tests/integration`
run, not the gate.

## What shipped

One function-scoped fixture, `seeded_business_dataset`
(`tests/integration/conftest.py`), requested by the ten tests that depend on a
sourced lead existing. It inserts one `BusinessDataset` and three
`BusinessRecord` rows.

The three identities (`alice.chen@saasco.io`, `ben@growthagency.com`,
`carol@psvc.net`) are the ones `tests/integration/mocks/hunter_mock.py` holds
fixed verdicts for — the first two deliverable, the third undeliverable, which
is what `test_hunter_drops_undeliverable_emails` asserts. They were Apollo
personas before the flip; keeping them means the tests that name them still
mean the same thing. All synthetic (R-S5).

## Four values are load-bearing

Each was measured, and each has a sabotage run behind it.

| Value | Why | Sabotage |
|---|---|---|
| **Function scope, depends on `db_session`** | `clean_database` is autouse and `TRUNCATE`s every table before **every** test, so a session-scoped seed is wiped before the first test body runs. Depending on `db_session` (which depends on `clean_database`) is what orders the insert after the truncation. | — (a session-scoped fixture seeds nothing) |
| **It commits** | The eager Celery chain opens its own session from `SessionLocal`; rows only flushed here are invisible to it. | — |
| **`city="north america"`** | The mocked ICP's only location is `"North America, United States"`. `business_dataset._location_clause` strips `"united states"` as a country word; the remainder is neither a US state nor a ZIP, so it becomes `city = 'north america' OR county = 'north america'`, **ANDed** with the industry clause. A plausible city matches nothing. | `city="austin"` → 2 red |
| **`domain=None` and `phone=None`** | With a domain, `HunterFinderStep` finds `carol.singh@psvc.net` and prefers it over the record's own address, so the undeliverable test stops finding `carol@psvc.net`. With a phone and no email, a lead hitting any `CALL_ONLY_REASONS` drop becomes `FLAGGED` + call-only — permanently unenrollable (`lead_tasks._keep_for_calling`). | `domain="psvc.net"` → 1 red |

`status="ready"` on the dataset is required too (the model default is
`"importing"`, which `filter_clauses` excludes): sabotaged → 2 red.

`industry` is stored lower case because `BusinessRecord.industry.contains(w)`
does not lower its column and PostgreSQL's `LIKE` is case-sensitive. Upper case
passes the offline suite (SQLite's `LIKE` is case-insensitive) and fails here.

## The eleventh test

`test_lead_sourcing_uses_icp_params_from_phase_2` could not be fixed by
seeding: its only assertion was that Apollo's people-search endpoint was
called. No Apollo lead source is registered in the worker, so no HTTP search
happens and that assertion can only fail.

**The requirement is unchanged** — the criteria extracted from the strategy's
research must reach the query that picks leads. Only the query moved, from
Apollo's API to the shared dataset, so the spy moved with it: it now patches
`business_dataset.search` to capture the criteria it receives, then asserts
those criteria carry the Phase-2 firmographics **and** equal the batch's own
`icp_criteria_json`. The changed mechanism is named inline in the test's
docstring (R-G2, M-62).

Note this test passes under the `city` and `status` sabotages, correctly: it
asserts the criteria reach the search, not that the search returns rows.

## Not in scope

No `app/` code changed. The false `SourceLeadsRequest.source` documentation,
the dead `DEFAULT_LEAD_SOURCE` setting, and whether sourcing should be
dataset-only at all (GAP-LV-24, an unrecorded agent decision) are reported in
the PR, not fixed here (R-C1).
