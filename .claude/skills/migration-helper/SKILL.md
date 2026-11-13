---
name: migration-helper
description: Safe Alembic schema migrations for Vectorae on PostgreSQL 16 (Neon) with SQLite offline tests. Plans expand/contract changes, backward compatibility with the running API and worker, batched backfills, lock-time limits, a local Postgres dry run including downgrade, and the guardrails that keep migrations off production. Use before writing any file in alembic/versions/, changing a model column, adding an index, or dropping anything.
---

# Migration helper

Facts: migrations run at API boot (`scripts/render_api_entrypoint.sh` → `python -m app.db.migrate`,
which takes a PostgreSQL advisory lock and sets a statement timeout while waiting) against
`MIGRATION_DATABASE_URL` (Neon direct endpoint). The worker runs the **previous** code until it is
redeployed, so every migration must be compatible with the code before and after it.
Offline tests build the schema on SQLite; Postgres-only DDL needs a dialect branch (see
`alembic/versions/0065_messages_dispatch_index.py`). Enums are VARCHAR-backed: adding an enum
value needs no migration (`app/db/models.py` comments). Rules: R-C5, R-S2, R-G1 for sealed tests.

## 1. Classify the change
| Change | Risk | Pattern |
|---|---|---|
| Add nullable column / new table | low | single migration |
| Add column with constant default | low on PG ≥ 11 (no rewrite) | single migration; avoid volatile defaults (`now()` in Python) |
| Add NOT NULL to existing column | high | expand/contract (§2) |
| Add index on a hot table (`messages`, `leads`, `outcomes`, `research_steps`) | lock | `CREATE INDEX CONCURRENTLY` in `autocommit_block()` (0065 pattern) |
| Rename column/table | high | expand/contract: add new, dual-write, backfill, switch reads, drop old |
| Change type | high | new column + backfill; never `ALTER TYPE` on a hot table in one step |
| Drop column/table | data loss | three PRs, each deployed before the next (F-DB-04 `score` drop is the model) |

## 2. Expand / contract (one PR per step; deploy API and worker between steps)
1. **Expand**: add the new structure, nullable, no constraint. Code writes both old and new.
2. **Backfill**: batched job or script (§3). Code still reads old.
3. **Switch**: code reads new; add the constraint `NOT VALID`, then `VALIDATE CONSTRAINT` in a later migration.
4. **Contract**: stop writing old; next release drops it.
Record the step plan in the PR and in `MEMORY.md` until the last step lands.

## 3. Backfill rules
- Never inside the schema migration for tables over ~10k rows; use a script under `scripts/`
  with `--dry-run` default and `--apply` (R-S7), batches of 1,000 by primary key, a commit per batch,
  resumable (`WHERE new_col IS NULL`), and a printed count before/after.
- Owner-scoped data stays owner-scoped (R-C4); no cross-account joins in backfills.

## 4. Lock-time budget
- Target: no statement holds an `ACCESS EXCLUSIVE` lock on a hot table for more than ~1 s.
- At the top of risky `upgrade()` bodies on Postgres: `op.execute("SET LOCAL lock_timeout = '3s'")` so
  the migration fails fast instead of queueing every request behind it; retry on a quiet moment.
- Estimate first on local Postgres with realistic rows:
  ```sql
  SELECT relname, n_live_tup, pg_size_pretty(pg_total_relation_size(relid))
  FROM pg_stat_user_tables ORDER BY n_live_tup DESC LIMIT 15;
  ```

## 5. Write it
```bash
alembic heads                                   # exactly one; note it
alembic revision -m "<verb> <object>"           # then set a readable revision id like the existing files
```
Checklist inside the file: docstring says why and which finding/gap; `down_revision` = current head;
dialect branch for Postgres-only DDL; `downgrade()` that reverses it (or raises with a reason if
data cannot be restored, and the PR says so). Update `app/db/models.py` to match.

## 6. Dry run (local Postgres, port 5433)
```bash
docker compose up -d db
export TEST_DATABASE_URL=postgresql://leadpilot:leadpilot@localhost:5433/clienthunter_test
DATABASE_URL=$TEST_DATABASE_URL alembic upgrade head
DATABASE_URL=$TEST_DATABASE_URL alembic downgrade -1
DATABASE_URL=$TEST_DATABASE_URL alembic upgrade head
python3 -m pytest tests/integration -q -p no:cacheprovider
python3 -m pytest tests/test_docs_migration_claims.py -q
alembic heads                                   # still exactly one
```
CI repeats upgrade → downgrade -1 → upgrade on an empty database (`verify-backend-postgres`);
that does not prove behavior with data, so test the backfill on seeded rows locally.

## 7. Production guardrails
- An agent never runs `alembic` against production URLs (R-S2). Deploy applies it.
- Before deploy: confirm a restore path exists for this deployment: Neon point-in-time restore for the
  hosted one (check its retention window in the Neon console), `BACKUP.md` for docker-compose self-hosting.
- After deploy: `GET /health` → `status: ok`; check the API log line `[api-entrypoint] migrations complete`.
- Rollback = fix forward with a new migration (CONTRIBUTING.ai.md §6, step 5).
