---
name: perf-profiler
description: Baseline-first performance profiling for Vectorae's FastAPI API, Celery tasks and Next.js pages. Measures latency and query counts, detects N+1 queries with a SQLAlchemy event counter, profiles hot paths with py-spy flamegraphs, compares against a budget table, and turns the result into a regression test. Use when an endpoint or task is slow, before and after optimizing anything, and when a change touches list endpoints, bulk lead/message processing or beat jobs.
---

# Perf profiler

No number, no claim. Every recommendation carries a before measurement, the bottleneck evidence,
and an after measurement taken the same way. Never profile production (R-S2).

## 1. Budgets
| Metric | Budget | Source |
|---|---|---|
| API p50 / p95 / p99 (local, 50 users) | 200 / 500 / 1000 ms | `scripts/benchmark.py` TARGETS |
| SQL queries per list request | ≤ 5 + O(1) (no growth with page size) | this skill |
| Pipeline step (mocked model) | < 5 s | `scripts/benchmark.py` |
| Verification loop, all passes | < 30 s | `scripts/benchmark.py` |
| 100 leads sourced + verified | < 60 s | `scripts/benchmark.py` |
| Schedule 500 messages | < 5 s | `scripts/benchmark.py` |
| Aggregate 10k outcomes | < 30 s | `scripts/benchmark.py` |
| Offline suite wall time | baseline mean + 2σ (`suite_runtime_s`, soft gate) | `evals/baseline.json` |
| Web LCP / INP / CLS (field, p75) | ≤ 2.5 s / ≤ 200 ms / ≤ 0.1 | Core Web Vitals "good" thresholds; Vercel Speed Insights |

`scripts/benchmark.py` defaults `BENCHMARK_API_URL` to `http://localhost:8000/api/v1`, but the API has
no `/api/v1` prefix: set `BENCHMARK_API_URL=http://localhost:8000` (stale default, reported).

## 2. Baseline
```bash
docker compose up -d db redis
uvicorn app.main:app --port 8000 &            # local, EMAIL_PROVIDER=console, AI_MODE not live
BENCHMARK_API_URL=http://localhost:8000 python3 scripts/benchmark.py --dry-run   # harness check ONLY: prints placeholder numbers marked PASS; never cite them
BENCHMARK_API_URL=http://localhost:8000 python3 scripts/benchmark.py --json > .agent-scratch/perf-before.json
```
Single endpoint, with a token from `POST /auth/login` on a seeded local user:
```bash
for i in $(seq 1 50); do curl -s -o /dev/null -w '%{time_total}\n' -H "Authorization: Bearer $TOKEN" \
  http://localhost:8000/<path>; done | sort -n | awk '{a[NR]=$1} END{print "p50",a[int(NR*.5)],"p95",a[int(NR*.95)]}'
```

## 3. N+1 detection (offline, deterministic, becomes the regression test)
The repo already counts queries this way (`tests/test_crm_dashboard.py:526`, `tests/test_spend_guard.py:1021`):
```python
from sqlalchemy import event

def count_queries(engine):
    seen = []
    def _before(conn, cursor, statement, params, context, executemany):
        seen.append(statement)
    event.listen(engine, "before_cursor_execute", _before)
    return seen, lambda: event.remove(engine, "before_cursor_execute", _before)

def test_leads_list_query_count_is_flat(db_session, test_user, ...):
    # seed 5 leads, measure; seed 50 more, measure again; assert equal counts
```
Fix with `selectinload` / `joinedload` on the relationship the loop touches, or one aggregate query.
The test asserts the count is the same for 5 and 55 rows.

## 4. Flamegraph (where the time goes)
```bash
pip install py-spy                              # profiling tool in your env, not a project dependency
py-spy record -o .agent-scratch/api.svg --pid $(pgrep -f "uvicorn app.main:app") --duration 30 &
# drive load (benchmark or curl loop above) during those 30 s
py-spy record -o .agent-scratch/task.svg -- python3 -m pytest tests/test_<area>.py -q   # a task under test
```
Read the widest frames first. Common culprits here: per-lead model calls in a loop (batch them),
synchronous provider HTTP inside a request (move to a Celery task), JSON (de)serialization of large
`research_steps` outputs, repeated settings/system-settings reads per row.

## 5. Celery and beat
- Time a task offline by calling its function directly in a test with `queued_jobs` capturing children.
- Beat jobs run every tick on a single free worker (`ARCHITECTURE.md` §9): any job that scans a whole
  table must be index-backed (see `sql-explain`) and bounded (`LIMIT`, batch size).
- The due-message scan is index-backed by `ix_messages_status_scheduled_at` (migration 0065); keep new
  dispatcher filters within that index's leading columns.

## 6. Web
Bundle and lab metrics: `.claude/skills/bundle-optimizer/SKILL.md`. Field data: Vercel Speed Insights.
CLS sources here: font swap (`next/font/google` Inter), late-loading charts, the offline banner.

## 7. Report and regression gate
```
## Perf — <target> — <date> — <commit>
Budget | Before | After | Command
Bottleneck evidence: <query count | EXPLAIN | flamegraph frame | chunk>
Change:
Regression guard: <test name asserting query count / bound>
```
A change that does not move the measured number is reverted (R-C1).
