---
name: tdd-refactor
description: Red-green-refactor loop for Vectorae backend and frontend changes, using the repo's offline pytest fixtures and Vitest. Writes the failing test first, proves it fails for the right reason, makes it pass with the smallest change, then refactors under green. Use when fixing a bug, adding behavior, or restructuring code that has (or needs) tests.
---

# TDD refactor (Vectorae)

Rules in force: R-G2 (never loosen a test), R-G4 (run what you touch), R-G6 (offline, deterministic), R-C1 (scope).

## 0. Locate the seam
- Backend tests: `tests/test_<area>.py`. Find the closest existing file: `rg -l "<function or route>" tests`.
- Fixtures you get for free (`tests/conftest.py`): `db_session` (SQLite in-memory), `test_user`,
  `auth_headers(user)`, `fake_claude` (scripted model replies), `mailbox`, `sms_outbox`, `enqueued` /
  `queued_jobs` (Celery calls captured, not run). Autouse guards block real Anthropic and network.
- Frontend tests: `frontend/src/tests/*.test.ts(x)` (Vitest + Testing Library + MSW).
- Postgres-only behavior (arrays, JSONB, locks, pgvector): `tests/integration/` (needs `$TEST_DATABASE_URL`, local port 5433).

## 1. RED: write one failing test
- Name it after the behavior: `test_<subject>_<condition>_<expected>`.
- Assert on observable behavior (HTTP status + body field, DB row, enqueued task, sent mail), not on private helpers.
- Tenant check for any read path: create a second user and assert their resource returns 404 (R-C4).
- Run it alone and **keep the output** (evidence item 5):
  ```bash
  python3 -m pytest tests/test_<area>.py::test_<name> -q -p no:cacheprovider
  ```
- It must fail for the reason you expect (assertion on the target behavior), not an import error,
  fixture error or typo. If it fails for the wrong reason, fix the test first.
- Bug fix: the test reproduces the reported symptom from `.claude/prompts/bug-report-template.md`.

## 2. GREEN: smallest change that passes
- Change production code only. If you believe the test is wrong, stop and say why (R-G2).
- Rerun the single test, then the whole file:
  ```bash
  python3 -m pytest tests/test_<area>.py -q
  ```

## 3. REFACTOR under green
Allowed moves, one at a time, rerunning the file after each:
| Move | Safe when |
|---|---|
| Extract function / service method | callers covered by tests; signature internal |
| Move router logic into `app/services/` | route tests cover it (CONN-SERVICES wants this) |
| Rename internal symbol | `rg -n "<old>" app tests scripts` returns only updated sites |
| Replace conditional chain with table | each branch has a test |
| Delete dead code | `rg` shows no references, including `app/workers/celery_app.py` task names and Alembic |

Not refactoring (needs its own plan): public route paths or bodies, error codes (`ERRORS.md`),
DB schema, Celery task names (beat schedule and queued messages reference them), MCP tool names.

## 4. Widen the run before you commit
```bash
python3 -m pytest $(git diff --name-only origin/master...HEAD -- tests | tr '\n' ' ') -q
python3 -m pytest -q -k "<area keyword>"          # neighbours
scripts/gate/quick_gate.sh                          # changed tests + importers + sealed compliance files
```
Frontend: `cd frontend && npx vitest run src/tests/<file>.test.tsx && npm run type-check && npm run lint`.

## 5. Coverage gate (what exists, honestly)
- Backend: no coverage tool is installed (`pytest-cov` is not a dependency; adding it is R-C3). The gate is
  **mutation-by-revert**: revert your production change (`git stash push -- app/`), rerun the new tests,
  confirm they fail, `git stash pop`. Record both runs.
- Frontend: `cd frontend && npm run test:coverage` (Vitest v8 provider); new code must be exercised by a test.

## 6. Rollback trigger
Stop and revert your working changes (`git restore --source=HEAD -- <paths>`) when any of these is true:
- a previously green test elsewhere fails and the cause is not understood within one investigation pass;
- you are about to edit a sealed test or the baseline (R-G1, R-G7);
- the green change needs a new dependency (R-C3);
- two attempts at GREEN failed: report the hypotheses tried (AGENTS.md escalation).

## Output
Evidence items 2, 3 and 5 from `CLAUDE.md`: commands with exit codes, counts, and the RED output.
