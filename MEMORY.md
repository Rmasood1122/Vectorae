# MEMORY.md — durable decisions, gotchas, rejected approaches

Imported into every Claude Code session by `CLAUDE.md` (`@MEMORY.md`). Durable facts only:
nothing that expires within a week, no task status (that is `STATUS.md`), no secrets.
Founder decisions are recorded in full in `docs/program/DECISIONS.md`; this file keeps the
part an agent needs while coding, with the ID to look up.

## How to add an entry (append-only)
Append under the right heading using this template; never edit or delete an old entry —
supersede it with a new one that names the old ID.
```
- M-<next number> (YYYY-MM-DD, <author>) <one-sentence fact>. Why: <rationale>. Evidence: <path:line | PR | DECISIONS id>. [Supersedes M-n]
```
Pruning rule: when this file passes 130 lines, move entries that are superseded, or whose
evidence path no longer exists, to `docs/program/memory-archive.md` in one PR titled
`memory: prune`; keep the ID so citations still resolve. Never prune an entry in the same PR
that adds a code change.

## Architecture decisions
- M-1 (2026-10-04, founders) Self-hosted, single-tenant per deployment (P0-D); sign-up still defaults to open (`SIGNUP_ENABLED`), so treat every deployment as multi-tenant in code. Why: open sign-up makes single-tenancy a deployment choice, not a guarantee. Evidence: DECISIONS P0-D, P0-D-ENF.
- M-2 (2026-10-10, founders) Merges to `master` only via `scripts/gate/safe_merge.sh`; co-founder review follows the merge. Why: INC-43 and INC-44/45 merged red and draft PRs from the web UI. Evidence: DECISIONS MERGE-B.
- M-3 (2026-10-10, founders) No GitHub Pro: rulesets and branch protection are unavailable on this private repo, so enforcement is hooks + `safe_merge` + `post-merge-alarm`. Evidence: DECISIONS GH-PRO, D3.
- M-4 (2026-10-10, founders) Website copy must describe what the code does; on conflict, fix the copy. Never publish "70% better than competitors". Evidence: DECISIONS D1, D4.
- M-5 (2026-10-17, founders) Router-only logic moves into services before the MCP connector exposes it; connector tokens act on the signed-in user's own data only; writes audited in `security_audit_events` as `mcp.<tool>`. Evidence: DECISIONS CONN-SERVICES, CONN-WORKSPACE, CONN-AUDIT.
- M-6 (2026-10-10, founders) A feature's spec and code ship in the same PR. Evidence: DECISIONS FEATURE-SPECS.
- M-7 (2026-11-02, founders) LinkedIn is L0 assisted tasks + L3 consent import only; Unipile and the RapidAPI scraper were removed. Evidence: `evals/vectorae/gap_register.csv` GAP-LI-01, `evals/vectorae/remediation_log.md`.
- M-8 (2026-10-28, founders) The product name is Vectorae (the VIC-NAME rename was reversed); legacy ids listed in `.brand-allowlist` stay. Evidence: DECISIONS VEC-NAME, VIC-KEEP.
- M-9 (2026-10-12, founders) No consumer cold outreach; healthcare patient lists refused; win-back is consent-only. Evidence: DECISIONS LOCAL-BIZ.
- M-10 (2026-11-13, agent-config PR) Error codes, API inventory and agent config are machine-checked (`scripts/agent/*`, `tests/test_agent_config.py`). Why: hand-written API docs drifted (5 dead paths in `docs/architecture.md`). Evidence: this PR.
- M-11 (2026-11-15, founders) The AegisAudit / PostIQ / SIGNALFORGE tool integrations stay PARKED: connect-only and dormant, neither removed nor wired up. Why: nothing consumes the connection, and `docs/PRIVACY_POLICY.md` plus help article 43 state that no data is sent — text the sealed `tests/test_privacy_docs_truth.py` asserts, so wiring either task on falsifies a legal statement and removal needs a gate PR. Evidence: GAP-RT-01, `app/api/tool_integrations.py`, `app/workers/tool_integration_tasks.py`.
- M-12 (2026-11-15, founders) `GET /integrations/tools/postiq/drafts` is deprecated and may be removed **on or after 2026-12-15**, one released SDK version after deprecation. Why: the handler raised 501 unconditionally, so no caller ever succeeded; API_CONTRACTS.md §7 requires the removal date to be recorded here. Evidence: GAP-RT-02, `app/api/tool_integrations.py`.

- M-13 (2026-11-16, agent, founder-reported) The account HAS **GitHub Pro** ($4.00/month on the owner's billing page, 2026-11-16), so M-3's premise is false. Whether rulesets / branch protection are therefore available on this private repo is UNVERIFIED and must be checked in repository settings; if they are, a required-status-check rule is the enforcement M-2 and `post-merge-alarm` exist to substitute for. Why: #263, #264 and #265 all merged with CI dispatching no runner, which a required check would have blocked. DECISIONS GH-PRO, D3 and D5 need founder review before M-2 is relaxed; until then MERGE-B stands unchanged. Evidence: owner's GitHub billing page 2026-11-16; runs 443, 444, 447 of `verify` on `master`. [Supersedes M-3]

## Gotchas (true today; each cost real time)
- M-20 The Docker image installs `pyproject.toml`, CI installs `requirements.txt`; a dependency in only one of them breaks production at import while every test passes (structlog, psycopg via SQLAlchemy 2.1, kombu 5.7). Evidence: `pyproject.toml` comments, `tests/test_dependency_pins.py`.
- M-21 FastAPI's default handler answers `HTTPException` and validation errors as `{"detail": ...}`; the `{"error": ..., "request_id"}` shape only appears for `app/core/exceptions.py` errors and 500s. Evidence: `ERRORS.md` §1.
- M-22 The `rate_limit` decorator cannot work on this codebase's sync routes; use `enforce_rate_limit` inside the handler. Limits fail open when Redis errors. Evidence: `app/core/rate_limiting.py:166-190`.
- M-23 The free Render worker sleeps ~15 min after its last inbound request; beat stops, `/health` shows `degraded`. A probe wakes it (43 s cold start). Evidence: `docs/program/BASELINE.md` §6.
- M-24 Render auto-deploy was OFF for API and worker: a merge does not deploy by itself. Evidence: BASELINE §6.
- M-25 Two migration files share the `0111_` prefix (`0111_add_qualifying_batch_stage.py`, `0111_commissions.py`); revision ids, not filenames, define the chain. Check with `alembic heads` / `alembic history`, never by filename.
- M-26 The anthropic SDK 1.x uses its own httpx transport; respx-style mocks did not intercept it, and lifting the conftest guard sent real requests. Use the `fake_claude` fixture. Evidence: `docs/program/plans/phase1-01-integration-repair.md` G1.
- M-27 `webhook_targets.event_types` is `text[]` in Postgres (migration 0011) but `JSON` in the model (PD-1); SQLite tests cannot see it. Evidence: `docs/program/plans/phase1-01b-pd1-webhook-schema.md`.
- M-28 `/docs` and `/openapi.json` are public in every environment and the schema declares no auth; use `docs/api/ROUTES.generated.md` for auth per route. Evidence: `app/main.py:189-191`.
- M-29 Windows dev boxes and slim images often lack Pango; the ROI card falls back to the Pillow renderer, so a passing test does not prove WeasyPrint works. Evidence: `requirements.txt` Feature 5 notes.
- M-30 A "who dispatches this Celery task" grep counts the task's OWN declaring file, so a naive sweep reports zero orphan tasks even when there are some. Scope the search with `--glob '!app/workers/<module>.py'`; done that way, `tool_integrations.audit_draft` and `signalforge_research` have no dispatcher at all. Evidence: GAP-RT-01, `app/workers/tool_integration_tasks.py`.
- M-31 `app/core/config.py` re-exports `Settings`, `get_settings` and `settings` from `app/config.py`, so `from app.core.config import settings` is a legitimate shim, not a second settings module. Do not "fix" those imports. Evidence: `app/core/config.py:13`.
- M-32 `GET /admin/webhook-deliveries` is NOT a duplicate of `GET /webhooks/outbound/deliveries`: `app/services/webhook_delivery.py:467` is cross-tenant ("Every user's deliveries (admin)") with a status filter, while `:457` is owner-filtered to one user. It is the only cross-tenant delivery log an operator has. Evidence: GAP-RT-07.
- M-33 `path:line` citations in the agent-facing docs are machine-checked by `scripts/agent/check_doc_citations.py` (`tests/test_doc_citations.py`): the file must exist, the line must be in range, and it must not be blank or a bare bracket. It can NOT tell that a citation landed on a different real line, so for anything that must keep resolving use the anchored form, spelled either `path:line (symbol)` or `` `path:line` (symbol) `` — the checker accepts both and verifies the symbol is within 6 lines. Dated records (`docs/program/help-center-factcheck.md`) are excluded by design. Evidence: GAP-RT-11.
- M-34 The sealed `tests/test_linkedin_guard.py` scans EVERY scanned file for third-party LinkedIn provider names, so naming a removed provider module breaks the gate even inside a comment, a docstring or an allowlist that exists to excuse its absence. Key any such exemption on the GAP id of the historical row instead of the module path. Cost: one quick_gate failure building `scripts/agent/check_doc_citations.py`. Evidence: GAP-RT-11.

- M-35 Render auto-deploy is **ON** for all three services (`leadpilot-api`, `leadpilot-worker`, `leadpilot-workers`): `autoDeploy: yes`, `autoDeployTrigger: commit`, branch `master`. A merge DOES deploy by itself, within ~2 min. Also: a third service `leadpilot-workers` (`srv-db13cm9srm7s739scvv0`, created 2026-10-04) exists, is **suspended by the user** and is not in `render.yaml`. Why: M-24 said the opposite, so a merge was assumed safe to leave undeployed; #263, #264 and #265 each deployed to production on merge with no CI validation. Evidence: Render API `list_services` + `list_deploys` 2026-11-16 (deploys for each merge commit, `trigger: new_commit`). [Supersedes M-24]
- M-36 When the account's **Actions budget is exhausted**, every job fails in ~2 s with `runner_id: 0`, no `runner_name` and NO steps recorded; the run's conclusion is `failure` (not `skipped` or `startup_failure`) and jobs that `needs:` the first one report `skipped`. It looks exactly like a code failure and the logs 404, so there is nothing to read. Confirm by checking whether the same workflow is red on `master` too, then Settings -> Billing -> Budgets. A re-run cannot acquire a runner the account will not dispatch. Why: cost a full diagnosis cycle on PR #265. Evidence: `verify` runs 440-447 (last green 08:33 UTC 2026-11-16, every run after it 4-5 s); owner's billing page "You've used 100% of your Actions budget".

## Rejected approaches (do not re-propose without new evidence)
- M-40 Multi-tenant SaaS as v1 default — reversed to self-hosted (2026-10-04). Evidence: DECISIONS P0-D.
- M-41 Required-approval rule (D5) and the Layer 4 GitHub ruleset — unenforceable on GitHub Free; replaced by MERGE-B. Evidence: DECISIONS D5, GH-PRO.
- M-42 Automated LinkedIn via a held member session or scraping — breaches LinkedIn terms and risks users' accounts (GAP-LI-01 options b and c rejected).
- M-43 Running migrations in Render `preDeployCommand` — only works against Neon's direct endpoint; migrations run in the API entrypoint with `MIGRATION_DATABASE_URL`. Evidence: `render.yaml:48-67`.
- M-44 Backfilling outcome attribution (`scripts/backfill_outcome_attribution.py --apply`) — declined; A/B auto-promotion stays off. Evidence: DECISIONS AB-BACKFILL.

## Recurring bug patterns (check for these in review)
- M-60 Cross-tenant reads from `db.get(Model, id)` or a lookup by phone/email without owner scope (F-SEC-02, `app/services/notifications.py:300`). Review: grep the diff for `db.get(` and `.filter_by(` on tenant tables.
- M-61 A dependency added to `requirements.txt` only (M-20). Review: diff both files together.
- M-62 Tests edited to match new behavior without naming the requirement that changed (e.g. `cb9215a` rewrote a hard-coded migration-head assertion, an error-message regex and a plan rule in one `fix(tests)` commit to unblock the gate). Review: any test diff in a `feat:` PR needs a line in the PR saying which requirement changed the expected behavior (R-G2).
- M-63 Removing a feature leaves tests or mocks pointing at deleted code; the baseline refresh catches it late. Review: `rg` for the removed module name before committing.
- M-64 Docs naming counts or revisions that later change (test counts, migration heads). Prefer pointing at the source (`evals/baseline.json`, `alembic heads`). Guard: `tests/test_docs_migration_claims.py`.
- M-65 Judging a route unused by counting client references. Inbound provider webhooks (`auth=signed`), recipient compliance links (`/unsubscribe/{token}`, `/t/o/{token}.gif`, `/optin/whatsapp/{token}`), the OAuth AS endpoints, provider OAuth callbacks and crawler routes all have ZERO in-repo callers by construction. `/unsubscribe/{token}` is minted at `app/services/sequence_engine.py:647` and its registration is asserted at runtime by `app/services/deliverability_autopilot.py`, so removing it fails the F03 preflight as well as CAN-SPAM. Review: before calling any route dead, ask who outside this repo could call it. Evidence: GAP-RT-05, GAP-RT-06.
