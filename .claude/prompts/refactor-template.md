# Refactor request — Vectorae

Fill every field, then paste into a Claude Code session (or hand to the `planner` agent).
A field you cannot fill is written as `UNKNOWN — <what would tell us>`; the agent investigates it
before planning. Delete the guidance in *italics* as you fill it in.

## 1. Scope
- **Target** (paths and symbols): *e.g. `app/api/strategies.py` `create_strategy` → move logic into `app/services/strategy_write.py`*
- **Why now** (the cost of leaving it): *e.g. the MCP connector needs this logic (DECISIONS CONN-SERVICES); bug F-xx keeps recurring here*
- **Out of scope** (explicitly not changed): *routes, response bodies, error codes, schema, Celery task names, MCP tool names unless listed above*

## 2. Constraints
- Behavior change allowed? **No** (pure refactor) / **Yes, only:** *list*
- Rules that apply (cite IDs from `.claude/rules/`): *R-C1, R-C2, R-G2, R-C4 if tenant data, R-L* if send path*
- Size cap: ≤ 800 changed lines (R-C2); split plan if larger: *list the PRs*
- Files that must not change: *sealed files (R-G1) plus any listed here*
- Deadline / time box: *e.g. stop and report after 2 hours of agent time*

## 3. Invariants (must hold before and after; each one checkable)
| # | Invariant | How it is checked |
|---|---|---|
| I1 | Public contract unchanged: same routes, auth, status codes, bodies | `python3 scripts/agent/api_inventory.py --check` passes with no regeneration; route tests unchanged |
| I2 | Tenant isolation: other account's id → 404 | existing or new test in `tests/test_<area>.py` |
| I3 | Compliance guards still on the path (if send-related) | sealed tests in `evals/compliance_testset.yaml` pass |
| I4 | No new model calls / cost per action unchanged | `fake_claude` call count assertion, golden case `calls:` expectations |
| I5 | *add* | |

## 4. Test strategy
- Characterization tests to write **before** touching code (pin current behavior, including odd cases):
  *test names and what they assert*
- Existing tests that already cover it: `rg -l "<symbol>" tests` → *list*
- Proof the tests guard the code: revert the refactor locally, confirm they still pass on old code and
  would fail if behavior changed (`.claude/skills/tdd-refactor/SKILL.md` §5).
- Commands to run at the end:
  ```bash
  python3 -m pytest <files> -q
  .claude/commands/test-diff.sh
  scripts/gate/quick_gate.sh
  ```

## 5. Blast radius
- Callers (`rg -n "<symbol>(" app scripts tests`): *count and list*
- Runtime surfaces touched: API · worker task · beat job · MCP tool · frontend · Android · SDK *(tick)*
- Deploy order concerns: API and worker deploy separately; code that both import must work mixed-version for one deploy.
- Data touched: none / *tables*, read-only / write

## 6. Acceptance criteria
1. All invariants in §3 checked, with command output in the evidence package (`CLAUDE.md`).
2. No test file edited except to add characterization tests (R-G2); any other test edit is justified line by line.
3. `pr-review.sh` shows no blockers; diff within R-C2.
4. `reviewer` verdict READY.
5. *add task-specific criteria*

## 7. Rollback
- Pure code refactor: revert the merge commit through a PR and `safe_merge.sh` (CONTRIBUTING.ai.md §6, step 4).
- Trigger: any invariant fails in production monitoring, `/health` degraded after deploy, or error-rate rise in
  the logs for the touched routes within 24 h of deploy.
- Data/schema involved: not a refactor; use `.claude/skills/migration-helper/SKILL.md` instead.
