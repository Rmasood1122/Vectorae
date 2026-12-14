# Dated, sourced lead evidence — `lead_evidence`

P0.3 of `docs/program/run-pipeline-v2/STEPS.yaml`. Migration
`alembic/versions/0134_lead_evidence.py`, model `LeadEvidence` in
`app/db/models.py`, service `app/services/lead_evidence.py`, erasure wiring in
`app/services/account_erasure.py`, tests `tests/test_lead_evidence.py`.

## Why it exists

Phase P7 asks whether the Pain a run found is "real time or not … 3 -5 years
old and already fixed". That question cannot be answered by anything in this
repo today: nothing records **when** a problem was observed or **who says so**.

So every row carries both, and both are `NOT NULL`:

* `observed_at` — when the thing was observed to be **true**, which is not
  when we wrote it down (`recorded_at` is that).
* `source` — who says so: a named provider, `company_website`, an operator.
  Two writers carry a discriminator after a colon so that two observations
  made on one date stay two rows: `company_website:<check>` and, for job
  posts, `<provider>:<posting key>`. Filter on the prefix, not on equality.
  `source_ref` points at where in that source, when it can be pointed at.

A row missing either is worse than no row, because it **reads** as evidence.
`lead_evidence.record()` refuses one as well as the schema does.

## Why it is its own table

The obvious home is `leads.enrichment_json`, and it is the wrong one: every
lead stage in `app/workers/lead_tasks.py` rewrites that blob **wholesale**, so
one stage's write erases another's (MEMORY M-52 — a title was generated
upstream and discarded two layers later, and every dataset lead held at
FLAGGED for ever as a result). The merge rule that would stop that is **P0.5,
cut from P0 and deferred to P0b** on the owner's reduced approval of
2026-12-13. Until it exists, a key inside that blob is not a store; a row in
its own table cannot be overwritten by a stage that knows nothing about it.

## Columns

| Column | Why |
|---|---|
| `lead_id` | The owner path (`lead_id` → `strategy_id` → `product_id` → `user_id`). CASCADE. |
| `pipeline_run_id` | Which run recorded it, when a run did. **SET NULL**: deleting a run must not delete what it observed. |
| `kind` | `pain`, `website_problem`, `hiring_signal`, `funding`, `tech_stack`, `news` (`lead_evidence.KINDS`). `String(40)`. |
| `source` | Who says so. `String(60)`; the named ones are `lead_evidence.SOURCES`, and an unlisted provider is a string, not a migration. |
| `observed_at` | **The point of the table.** |
| `recorded_at` | When we wrote it down. |
| `fixed_at` | When the problem was **seen to be put right**, if it ever was. |
| `summary`, `detail_json` | What was observed. |

Lengths of every `kind` and `source` constant are **counted** against their
columns by `test_no_status_or_decision_value_exceeds_its_column_length`
(M-100: SQLite does not enforce `String(n)`, so an over-long value passes the
whole offline suite and fails on PostgreSQL at the first insert).

## Idempotence

`UniqueConstraint(lead_id, kind, source, observed_at)`. The same observation
from the same source seen again on a later run is the **same observation**:
`record()` refreshes its text and leaves `observed_at` alone, because
re-reading a page today does not make what it describes newly true.

## `fixed_at`, and what still does not exist

`mark_fixed()` records the **first** sighting of the problem being fixed; a
later one does not move the date, or a repeated check would keep reporting the
problem as newly fixed. `live_for_lead()` returns the observations not yet
fixed.

What is **not** built here, and is reported rather than invented (R-C1):

* **Nothing detects a fix.** `mark_fixed()` is the store's API; the check that
  would call it is P5.4, which the plan already names as a blocker.
* **No freshness threshold and no send rule.** Whether a stale or fixed
  problem may be mailed about is the owner's decision, and the two readings of
  his sentence are an open escalation on P7 in `STEPS.yaml`. Note also that
  every freshness concept in this repo is a ranking input that **never blocks a
  send** (`app/services/signal_radar.py`); making freshness a refusal reverses
  that convention, which is not a thing this change does.
* **Nothing writes evidence yet.** P5 and P7 are the writers. This step is the
  store they need.

## Tenancy

`lead_evidence.for_lead()` resolves the lead through `crm_service.owned_lead`,
so another account's lead answers **404** and never its rows (R-C4); the check
runs before the query. `live_for_lead()` and `count_for_lead()` are internal
reads for the pipeline, which already holds the lead it is working on — a
route or a connector tool goes through `for_lead()`.

## Erasure, wired in the same change

Three places, all in this PR:

1. `account_export.OWNERSHIP["lead_evidence"]` — the rows are in the account's
   GDPR export.
2. `account_erasure.DELETED` — they go when the account is erased.
3. `account_erasure.LEAD_SCRUB["lead_evidence"] = DELETE` — they go when **one
   lead** exercises Art. 17, which is the case that matters: lead-level
   erasure scrubs the lead row rather than deleting it, so the FK's CASCADE
   never fires, and `db.delete(obj)` would not honour it anyway (M-50).

The row **is** the observation and nothing counts them, so it is deleted, not
scrubbed column by column.

The two sealed erasure files — `tests/test_account_erasure.py` and
`tests/test_lead_erasure_correspondence.py` — walk those maps generically, so
they cover this table **unchanged** (R-G1: neither was edited, and P0.4, the
contingency gate PR, was not needed). Removing the `LEAD_SCRUB` entry turns
`test_erasing_a_lead_erases_its_evidence` red, which is how we know the wiring
is load-bearing and not decoration.

## Migration

`0134_lead_evidence` chains to `0133_pipeline_run_record`; one head, linear
chain, checked through alembic's own script directory (R-C5, M-67, M-68,
M-25). `downgrade()` drops the table; every observation and every date is lost
and cannot be recovered, because the pages and records they came from are not
stored.
