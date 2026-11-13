---
name: sql-explain
description: Reads and acts on PostgreSQL 16 query plans for Vectorae. Extracts the real SQL from SQLAlchemy, runs EXPLAIN (ANALYZE, BUFFERS) safely on local Postgres with realistic data, explains the plan nodes that matter, and decides with a cost/benefit check whether an index (or a query rewrite) is justified. Use when a query, list endpoint, beat job or dashboard is slow, before adding any index, and when reviewing a migration that adds one.
---

# SQL explain (PostgreSQL 16, local only)

`EXPLAIN ANALYZE` **executes** the statement. Run it only on local Postgres (`docker compose up -d db`,
host port 5433), never against Neon production (R-S2). For writes, wrap in a transaction you roll back.

## 1. Get the exact SQL
```python
from sqlalchemy.dialects import postgresql
print(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
```
or log every statement for one request: `create_engine(url, echo=True)` in a scratch script, or the
`before_cursor_execute` counter from `.claude/skills/perf-profiler/SKILL.md` §3.

## 2. Realistic data first
Plans on empty tables lie (the planner prefers seq scans on tiny tables). Seed at least the order of
magnitude production has for the tables involved (ask the user for row counts; do not query production).
After seeding: `ANALYZE <table>;` so statistics are current.

## 3. Run it
```sql
BEGIN;
SET LOCAL statement_timeout = '30s';
EXPLAIN (ANALYZE, BUFFERS, VERBOSE, SETTINGS, FORMAT TEXT) <query>;
ROLLBACK;
```
Run twice; read the second (warm cache) and note both.

## 4. Read the plan (top-down cost, bottom-up execution)
| Look for | Meaning | Usual action |
|---|---|---|
| `Seq Scan` on a large table with a selective `Filter` and high `Rows Removed by Filter` | no usable index | index on the filter columns (§5) |
| estimated `rows=` vs `actual rows=` off by 10× or more | stale or missing statistics, correlated columns | `ANALYZE`; extended statistics (`CREATE STATISTICS`) |
| `Nested Loop` with a large outer side and an inner `Seq Scan` | missing join index | index the inner join key |
| `Sort` with `Sort Method: external merge  Disk:` | `work_mem` exceeded | index matching `ORDER BY`, or a `LIMIT` earlier |
| `Buffers: shared read=` large | cold reads from disk | fewer rows touched, covering index (`INCLUDE`) |
| `Index Scan` + `Heap Fetches` high on an index-only path | visibility map stale | `VACUUM`; fine to ignore locally |
| `Bitmap Heap Scan` with `Recheck Cond` and lossy pages | low selectivity | often acceptable; check total time |

## 5. Index decision rules
Add an index only when ALL hold:
1. The query is on a hot path (request handler, beat tick, dashboard) and the measured time misses a budget (perf-profiler §1).
2. The index makes the plan use it on realistic data (prove with a second EXPLAIN after `CREATE INDEX` locally).
3. Column order: equality columns first, then range/sort columns (example: `messages (status, scheduled_at)`, migration 0065).
4. Write cost is acceptable: count indexes already on the table (`\d+ <table>`); hot write tables
   (`messages`, `outcomes`, `research_steps`, `api_usage`) get extra scrutiny.
5. No existing index already covers it as a leading prefix.
Prefer, in order: a query rewrite (drop `OR` on different columns, avoid functions on indexed columns,
keyset pagination instead of large `OFFSET`) → a partial index (`WHERE status = 'scheduled'`) → a composite index.

Tenant-scoped tables: the owner column is usually the leading equality column (R-C4 queries filter on it).

## 6. Ship it
Create the index through `.claude/skills/migration-helper/SKILL.md` (CONCURRENTLY + `autocommit_block()`
on Postgres, plain index on SQLite). Add a regression guard where possible (query-count test, or a
documented EXPLAIN in the migration docstring like 0065).

## 7. Report
```
## SQL — <query/endpoint> — <date>
Rows per table (local seed): ...
Before: <plan excerpt, execution time, buffers>
Change: <index or rewrite>
After:  <plan excerpt, execution time, buffers>
Write-cost note: <indexes on table before/after>
```
