# The run record — `pipeline_runs`

P0.2 of `docs/program/run-pipeline-v2/STEPS.yaml`. Migration
`alembic/versions/0133_pipeline_run_record.py`, model `PipelineRun` in
`app/db/models.py`, service `app/services/pipeline_stages/record.py`,
tests `tests/test_pipeline_run_record.py`.

## What it is, and what it is not

**It is** one row per Run Pipeline: which strategy, who asked for it, when it
started, how it ended, and per-stage counts. That row gives a run an **id**,
which is the only thing P0.2 was asked for — later phases (the Manager
notification, the run report, the end-of-run digest) reference a run, and
before this there was nothing to reference.

**It is not** an orchestrator. Nothing in this change calls a pipeline stage,
reorders one, or decides anything about a run. The orchestrator seam that was
to sit beside it (P0.1) was **cut from P0 and deferred to P0b** on the owner's
reduced approval of 2026-12-13, so today the record is written by whoever runs
the pipeline, not by a framework. `app/services/pipeline_stages/` therefore
holds exactly one module.

**Who writes it (wired 2026-12-13).** `app/services/pipeline_run.py` (run), the
one service behind `POST /strategies/{id}/run-outbound`, both `run_outbound`
connector tools and the daily auto-run. It calls `record.start()` before its
first step and `record.finish()` at the end -- `completed`, or `failed` when a
step failed or the run raised (the error stored is the exception's TYPE). The
trigger is `manual`, `connector` or `schedule`
(`pipeline_run.triggered_by`). The summary holds codes and counts only.

There is no switch for the record alone. It is written only while
`run_notice_enabled` or `run_weekly_digest_enabled` is on, because those are
its only readers; with both off (the default) `run` writes no row and returns
exactly what it returned before, with no `run_id`. A record that cannot be
written is logged and never stops the run. Tests:
`tests/test_run_pipeline_v2_run_record.py`.

## The order that matters

`record.start()` writes the row and **commits it before the caller runs any
stage**. This is the lesson of MEMORY M-110: a run that does its work and
*then* records what it did leaves no record at all when the worker is killed in
between — and this worker has been killed, for memory (M-38, eleven
`oomKilled` events in twenty hours).

The price is the opposite failure: a row that says `running` for a run that
never managed a stage. That is the cheaper one, because it is **visible**. A
`running` row with no `finished_at` long after `started_at` is a run that
died; a missing row is indistinguishable from a run nobody asked for.

Nothing sweeps those rows back to `failed` — no reaper is built here, and
inventing a staleness threshold is a product decision (R-C1).

## Columns

| Column | Why |
|---|---|
| `strategy_id` | The owner path (`strategy_id` → `product_id` → `user_id`). CASCADE. |
| `started_by_user_id` | Who asked. **SET NULL**, because this is an actor column, not the row's owner: erasing a workspace member must not take the strategy's own run history with them. |
| `status` | `running` \| `completed` \| `failed` \| `cancelled`. `String(20)`. |
| `trigger_source` | `manual` \| `schedule` \| `connector` \| `autopilot`. `String(20)`. |
| `started_at`, `finished_at` | The run's own clock. `finished_at` is NULL until something finishes it. |
| `summary_json` | Per-stage counts. Never a name, address or phone (R-S5). |
| `error` | Why it failed, when it did. |

Every value stored in `status` and `trigger_source` is **counted against its
column's length** by `test_no_status_or_decision_value_exceeds_its_column_length`.
M-100: SQLite does not enforce `String(n)`, so a value one character too long
passes the entire offline suite and fails on PostgreSQL at the first insert —
`compliance_audit_log.decision` is `String(30)` and a 31-character value
already did exactly this.

## Tenancy

`record.start()` and `record.runs_for()` both resolve the strategy through
`crm_service.owned_strategy`, the same check the REST routes use, so another
account's strategy answers **404** and never a row (R-C4). The check runs
*before* the query, so not one foreign row is read.

## Finishing a run

`record.finish()` refuses to re-finish a run that already ended. A retry
reporting `completed` over a `failed` would hide the failure, and the first
ending is the one that carries the reason.

## Erasure

`pipeline_runs` is in `account_export.OWNERSHIP` (so it is in the account's
GDPR export) and in `account_erasure.DELETED` (so it goes with the account).
It holds no lead data, so lead-level erasure does not touch it.

## Migration

`0133_pipeline_run_record` chains to `0132_member_seq_permission` and the
chain stays **linear** with exactly one head (R-C5, M-67, M-68): two heads
crash-loop the production API, which runs `alembic upgrade head` on boot, and
a merge revision cannot be used in this repo at all, because `verify.yml` runs
`alembic downgrade -1` and that is an "Ambiguous walk" from a merge point. The
test checks this through alembic's own script directory, never a regex over
filenames (M-25: two migration files already share a `0111_` prefix).

`downgrade()` drops the table and every run record with it. Nothing else reads
the table, so the pipeline itself is unaffected.
