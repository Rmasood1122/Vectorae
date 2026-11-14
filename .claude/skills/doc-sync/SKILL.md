---
name: doc-sync
description: Detects and fixes drift between Vectorae code and its agent-facing docs. Maps each code artifact (routes, error codes, schema, env vars, CI jobs, rules, skills, golden cases) to the doc that owns it, regenerates the generated sections, and proves sync with the consistency checker. Use after any change to routes, errors, migrations, settings, workflows, deploy files or agent config, when a doc claim looks stale, and in every PR's checklist.
---

# Doc sync

Principle: docs that can be generated are generated; docs that cannot are checked by a test;
the rest name their evidence so staleness is visible. Never write a count or revision a tool can
report (M-64): point at the tool.

## 1. Ownership map (code artifact → owning doc → how it stays true)
| When this changes | Owning doc | Mechanism |
|---|---|---|
| Any route, its auth dependency, or `include_in_schema` | `API_CONTRACTS.md` §8, `docs/api/ROUTES.generated.md` | `python3 scripts/agent/api_inventory.py` (generated; `--check` in test) |
| A machine-readable `"error"` code or `ComplianceError` code in `app/` | `ERRORS.md` §3/§4 | checker `errors` (test fails on unregistered code) |
| Auth scheme, rate-limit setting, webhook verification, versioning | `API_CONTRACTS.md` §2–§7 | manual; reviewer checks |
| `alembic/versions/*` | `ARCHITECTURE.md` §6 (data model) when an aggregate changes | `tests/test_docs_migration_claims.py` for revision names |
| `render.yaml`, `Dockerfile`, `docker-compose*.yml`, `scripts/render_*_entrypoint.sh` | `ARCHITECTURE.md` §2, `CONTRIBUTING.ai.md` §6 | manual |
| `app/config.py` setting or env var | `.env.example` (names only), `render.yaml`, `CLAUDE.md` "Where to change what" | manual |
| `.github/workflows/*`, `scripts/gate/required_checks.txt` | `CLAUDE.md` stack table, `CONTRIBUTING.ai.md` §4 | manual (gate PR) |
| `.claude/rules/*.md` | `.clauderules` | `python3 scripts/agent/check_agent_config.py --write-rules` (checker `rules`) |
| `.claude/skills/*`, `.claude/commands/*`, `.claude/agents/*` | `CLAUDE.md` skills list, `AGENTS.md` roster | checker `skills`, `commands`, `agents` |
| `evals/ai/golden/T*.yaml` | `tests/ai-golden-cases/manifest.json` + `MANIFEST.md` | checker `golden` |
| Gap closed or opened | `evals/vectorae/gap_register.csv` (source) → `STATUS.md` rollup | manual, same PR |
| Founder decision | `docs/program/DECISIONS.md` (founders write) → `MEMORY.md` entry | manual |
| A new domain term | `GLOSSARY.md` | checker `glossary` (no duplicates) |
| Customer-facing behavior | `docs/help-center/*`, `frontend/src/content/help-center/*` | `help-center-fact-checker` agent |

## 2. Detect drift
```bash
python3 scripts/agent/api_inventory.py --check
python3 scripts/agent/check_agent_config.py
python3 -m pytest tests/test_agent_config.py tests/test_docs_migration_claims.py -q
git diff --name-only origin/master...HEAD           # what changed, then walk §1 for each path
```
Staleness signals to grep for in the docs a change touches:
```bash
rg -n "Last verified: " ARCHITECTURE.md API_CONTRACTS.md ERRORS.md GLOSSARY.md STATUS.md AGENTS.md CONTRIBUTING.ai.md
rg -n "\b[0-9],[0-9]{3} tests\b|head (is|near) 0[0-9]{3}" --glob '*.md' .   # hard-coded counts/heads
```
A file whose "Last verified" is older than 30 days and whose owned code changed since
(`git log --since=<date> -- <owned paths>`) is stale: re-verify it.

## 3. Fix
1. Regenerate: `python3 scripts/agent/api_inventory.py`; `python3 scripts/agent/check_agent_config.py --write-rules`.
2. Edit the owning doc only; state the fact and its evidence (`path:line`, command, decision id).
3. Update its "Last verified" line to today and the commit you verified against.
4. Re-run §2 until all green.

Known stale docs (superseded, do not update, link instead): `docs/architecture.md`,
`docs/api-reference.md`, `docs/api/endpoints.md`, `docs/PRODUCTION_READINESS.md`.
Retiring them (delete or banner) is a founder decision; propose it, don't do it in passing (R-C1).

## 4. PR checklist block (paste into the PR description)
```
Docs sync
- [ ] api_inventory --check: <output>
- [ ] check_agent_config: <output>
- [ ] Owning docs updated per doc-sync §1: <list or "none needed because …">
- [ ] STATUS.md / gap register updated if a gap moved
```
