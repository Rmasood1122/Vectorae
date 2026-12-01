# CLAUDE.md — Vectorae

Context for any Claude Code session in this repository. Constraints live in
`.claude/rules/*.md` (loaded automatically; cite them by ID, e.g. R-G1). Agent roles:
`AGENTS.md`. Human + AI workflow: `CONTRIBUTING.ai.md`. Durable decisions and gotchas
are imported below. The governing program records (gap register, requirements,
evidence index) also live in the "LeadPilot Production Readiness" Claude Project.

@MEMORY.md
@STATUS.md

## Session start (every chat)
Loaded automatically, no action needed: this file, `.claude/rules/*.md`, `MEMORY.md`, `STATUS.md`,
and the skills, commands and agents under `.claude/`. Before your first edit, read the reference
doc for the area you are touching (they are not auto-loaded, to keep context small):
| Task touches | Read first |
|---|---|
| Routes, auth, webhooks, API clients | `API_CONTRACTS.md` + `ERRORS.md` |
| Components, data flow, deploy, failure handling | `ARCHITECTURE.md` |
| Multi-step work, reviews, handoffs | `AGENTS.md` + `CONTRIBUTING.ai.md` |
| Unfamiliar domain term | `GLOSSARY.md` |
| AI prompts or model calls | `tests/ai-golden-cases/MANIFEST.md` |
State in your first reply which of these you read. If `STATUS.md` says `master` is red, say so before starting.

## What this product is
AI outbound/GTM system: a product description in, a verified research strategy, sourced
and verified leads, compliant multi-channel outreach and booked meetings out. Revenue
product with a **zero-tolerance legal-compliance posture** (CAN-SPAM / GDPR / CASL / PDPA).
Self-hosted, single-tenant per P0-D (`docs/program/DECISIONS.md`) — but sign-up is open by
default, and cross-tenant bugs have shipped before from ad-hoc lookups
(`app/services/notifications.py:326` (owner_of_strategy) names both historical incidents); never query tenant-owned rows without an
ownership filter (R-C4).

## Verified stack (2026-11-30, `5219350e`)
| Area | Choice | Evidence |
|---|---|---|
| Backend | Python ≥3.11 (image 3.11-slim, CI 3.12), FastAPI ≥0.133, Pydantic 2, SQLAlchemy 2.0 sync (psycopg2) | `pyproject.toml`, `Dockerfile` |
| Jobs | Celery 5.4 + Redis 5 client; queues `pipeline,outreach,learning,default,notifications` | `app/workers/celery_app.py` |
| DB | PostgreSQL 16 + pgvector (Neon), Alembic, one head | `alembic/versions/`, `verify.yml` |
| AI | Anthropic SDK (FakeClaude in tests), Voyage embeddings | `app/services/anthropic_client.py` |
| Web | Next 16.4.5 static export, React 18, Tailwind 3, Vitest, Playwright | `frontend/package.json` |
| Mobile | Capacitor 6 Android | `frontend/capacitor.config.ts` |
| Connector | MCP 2.3.0 at `/mcp`, OAuth 2.1 AS in FastAPI | `app/mcp/`, `app/api/oauth.py` |
| Hosting | Render (API+beat, worker), Vercel (web), Upstash Redis, Neon | `render.yaml`, `scripts/render_api_entrypoint.sh` |
| CI | `eval-gate`, `verify` (6 jobs), `post-merge-alarm` | `.github/workflows/` |

## Commands (copied from the repo; run from the repo root unless noted)
```bash
# one-time per clone
pip install -r requirements.txt fakeredis pyyaml pytest pytest-asyncio pytest-mock
scripts/gate/install_hooks.sh                              # core.hooksPath=.githooks
# local services (Postgres 16 + pgvector on host port 5433, Redis, API, worker, beat, web)
docker compose up db redis                                 # deps only; or `docker compose up` for all
uvicorn app.main:app --reload --port 8000                  # API
celery -A app.workers.celery_app worker -Q pipeline,outreach,learning,default,notifications --loglevel=info
celery -A app.workers.celery_app beat --loglevel=info
# tests
python3 -m pytest tests/test_<area>.py -q                  # targeted, offline
python3 -m pytest tests/integration -q                     # needs Postgres at $TEST_DATABASE_URL
# release gate (exactly what eval-gate.yml runs)
python3 evals/tools/registry_lint.py evals/registry.yaml   # schema lint
python3 evals/run_evals.py                                 # full offline suite, junit-scored; size and runtime: evals/baseline.json
python3 evals/tools/promote.py                             # candidate vs baseline (exit 0 = PROMOTE, 1 = BLOCK)
python3 evals/fixtures/verify_block_fixtures.py            # every hard gate proven to block
scripts/gate/quick_gate.sh                                 # before every push; writes the stamp hooks require
scripts/gate/full_gate.sh                                  # before marking a PR ready
scripts/gate/safe_merge.sh <PR> --dry-run                  # the only merge route (MERGE-B)
# lint / types / schema
ruff check --select E9,F63,F7,F82 app scripts tests        # the critical set quick_gate enforces
alembic heads                                              # must print exactly one head
alembic revision -m "<what>"                               # new migration (R-C5)
python3 scripts/agent/api_inventory.py                     # regenerate API_CONTRACTS.md §8 after route changes
python3 scripts/agent/check_agent_config.py                # agent-config consistency (also in the suite)
python3 scripts/agent/check_doc_citations.py               # doc path:line citations resolve (also in the suite)
 claude/gate-doc-sync
python3 scripts/agent/check_doc_sync.py                     # diff-scoped doc-sync (CI: verify-doc-sync); NOT a substitute for eval-gate's full_suite_pass_rate
npx --yes repomix@1 --config repomix.config.json           # map pack → .repomix/vectorae-map.xml (~100k tokens, 2026-11-13)

npx --yes repomix@1 --config repomix.config.json           # map pack → .repomix/vectorae-map.xml (165k tokens, 2026-11-30)
 master
npx --yes repomix@1 --config repomix.config.json --include "app/api/crm.py,app/services/crm_*.py" -o .repomix/crm.xml  # map + one area
# frontend (cd frontend)
npm ci && npm run dev | npm run build | npm test | npm run lint | npm run type-check | npm run test:e2e
```
No Python type checker is configured; do not claim "type-checked" for backend code.
The offline suite is SQLite in-memory, FakeClaude, zero network. Keep new tests that way (R-G6).

## Where to change what
| You need to change | Go to | Also update |
|---|---|---|
| An HTTP route | `app/api/<area>.py` (logic in `app/services/`) | `python3 scripts/agent/api_inventory.py`; `ERRORS.md` for new codes |
| Auth / roles | `app/services/auth.py`, `app/api/deps.py`, `app/services/rbac.py` | security-audit skill |
| A send path / compliance rule | `app/integrations/<channel>.py`, `app/services/recipient_guards.py` | sealed guard test (gate PR) |
| Research pipeline | `app/pipeline/engine.py`, `registry.py`, `app/verification/` | golden cases `evals/ai/golden/` |
| An AI prompt or model call | `app/services/*`, `app/services/anthropic_client.py` | `tests/ai-golden-cases/MANIFEST.md` |
| A scheduled job | `app/workers/<area>_tasks.py`, beat schedule in `app/workers/celery_app.py` | ARCHITECTURE §9 |
| Schema | new file in `alembic/versions/` + `app/db/models.py` | migration-helper skill |
| Settings / env var | `app/config.py` + `.env.example` + `render.yaml` (names only) | — |
| Plans, quotas, spend caps | `app/core/plans.py`, `app/services/spend_guard.py` | DECISIONS PRICE-COST (supersedes P0-5-CAPS) |
| Web page / component | `frontend/src/app/...`, `frontend/src/components/` | `frontend/src/tests/` |
| Help-center article | `docs/help-center/`, `frontend/src/content/help-center/` | `help-center-fact-checker` agent |
| MCP connector tool | `app/mcp/tools/`, `app/mcp/scopes.py` | DECISIONS CONN-WRITES |
| CI, hooks, gate, baseline | sealed (R-G1) | own `gate/` PR |

## Coding standards (backend)
- Routers validate, authorize and delegate; business logic lives in `app/services/` so the MCP connector can reuse it (CONN-SERVICES).
- Errors: `HTTPException(status, detail={"error": "<code>", "message": ...})` or a subclass of the base error in `app/core/exceptions.py`; provider text goes through `app.core.errors.public_detail` (ERRORS.md §5).
- Logging: `app.core.logging.get_logger`; structured key=value events; never log secrets, tokens, message bodies or lead PII.
- Settings via `app.config.settings`; no `os.getenv` in new service code.
- Rate-limit user-triggered cost with `enforce_rate_limit(...)` inside the handler, not the `rate_limit` decorator (it cannot work on sync routes; see `app/core/rate_limiting.py:170`).
- Python: type hints on public functions, `from __future__ import annotations`, ruff line length 100.
- Frontend: TypeScript strict, React Query for server state, tests in `frontend/src/tests/`.

## Never do (full text and enforcement in `.claude/rules/`)
1. Touch secrets or `.env*` values (R-S1). 2. Act on production unasked (R-S2).
3. Force-push or skip hooks (R-S3). 4. Merge outside `safe_merge.sh` (R-S4).
5. Edit sealed gate files in a feature task (R-G1). 6. Weaken a test to go green (R-G2).
7. Add a dependency unasked (R-C3). 8. Query tenant data without an owner filter (R-C4).
9. Bypass a send-path compliance check (R-L1). 10. Automate or scrape LinkedIn (R-L3).

## Definition of done (all ten, every task)
Behavior defined · implementation addresses it · tests exist/updated · tests
**actually executed** · results reviewed · regression considered · security
considered · integration/deploy considered · evidence recorded · no silent
unresolved dependency. Generated code is not a fix; "looks right" is not evidence.

## Evidence package every task returns
1. Changed files (path + purpose). 2. Commands executed verbatim with exit
codes. 3. Test output (counts, failures, runtime). 4. `promote.py` result.
5. Pre-fix failing state of new tests (or why it can't be shown).
6. Remaining failures / limitations. 7. Out-of-scope discoveries — **reported,
not fixed**. 8. Commit SHA + CI run URL.
Missing items ⇒ the work is NOT VERIFIED.

## Skills, commands and agents in this repo
Skills (`.claude/skills/`): `tdd-refactor`, `grill-me`, `security-audit`, `bundle-optimizer`,
`accessibility-check`, `doc-sync`, `migration-helper`, `perf-profiler`, `sql-explain`,
`leadpilot-outbound` (customer-data connector skill).
Commands (`.claude/commands/<name>.md` → `<name>.sh`): `/fix-issue`, `/test-diff`,
`/compact-context`, `/changelog-gen`, `/pr-review`.
Agents (`.claude/agents/`): see `AGENTS.md`.
Prompt templates: `.claude/prompts/refactor-template.md`, `.claude/prompts/bug-report-template.md`.

## Map of agent-facing files
`ARCHITECTURE.md` (system, data flow, trust boundaries, failure modes) · `API_CONTRACTS.md`
(auth, conventions, change policy, generated route inventory) · `ERRORS.md` (codes, shapes,
triage) · `GLOSSARY.md` (one meaning per term) · `STATUS.md` (readiness rollup) ·
`MEMORY.md` (decisions, gotchas) · `tests/ai-golden-cases/MANIFEST.md` (AI golden cases) ·
`repomix.config.json` (context pack) · `.github/workflows/claude-ai-review.yml` (advisory AI review, separate gate PR).

## Known stale spots (do not trust these at face value)
Corrected under GAP-106: `LAUNCH_CHECKLIST.md` §2 used to claim an 11-migration chain
with a head near 0011. It no longer hard-codes a count or head; the chain's head is
whatever `alembic heads` reports (tests/test_docs_migration_claims.py fails if a
doc names a revision that does not exist).

Still open, and NOT a stale-domain error: `calendarharvest.com` is the live
production domain and the configured from-address (render.yaml, app/config.py,
scripts/activate_with_keys.py), so GAP-007's premise that it is wrong does not
hold. What is unverified is whether it is verified in Resend with SPF/DKIM
(docs/PRODUCTION_READINESS.md still lists that as NEEDS ACTION). That is a
founder-side check, tracked under GAP-007.

Also stale: `docs/architecture.md`, `docs/api-reference.md`, `docs/api/endpoints.md`
(superseded by `ARCHITECTURE.md` and `API_CONTRACTS.md`); `docs/PRODUCTION_READINESS.md`
(last updated 2026-08-30; current state is `STATUS.md`); the test count "3,319" in older
program docs (current size: `evals/baseline.json` `offline_test_count`).
