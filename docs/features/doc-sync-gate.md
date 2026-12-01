# Doc-sync gate

**Script** `scripts/agent/check_doc_sync.py` · **CI job** `verify-doc-sync` (`.github/workflows/verify.yml`, sealed, R-G1) · **Sealed test** `tests/test_doc_sync_gate.py` (R-G5) · **Required check** `scripts/gate/required_checks.txt` · **Rules** R-G1, R-G5, R-C6, R-C7

## The problem

`.claude/skills/doc-sync/SKILL.md` names, by hand, the doc each kind of code change owns -- but for five mechanically detectable rows of CLAUDE.md's "Where to change what" table, nothing checked that a PR actually kept the pairing. A route or MCP tool could ship with a stale `API_CONTRACTS.md`/unregistered error code (the exact shape GAP-OUT-05/08 found, after the fact); a `.claude/rules/*.md` edit could leave `.clauderules` behind; a new `app/config.py` setting could ship with no `.env.example` line; a sealed CI/hook file could be edited off a `gate/`/`claude/gate-` branch with only `.claude/hooks/protect_sealed.py`'s local PreToolUse hook as a backstop (which a shell `sed -i` bypasses, by its own docstring); and a new Alembic migration could land with no matching `app/db/models.py` change. `quick_gate.sh`'s `errors` step already catches the API-error half of the first row repo-wide; this gate adds the rest, **diff-scoped**, as a required CI check.

## What it checks

One rule per category; every other diff is a no-op (zero subprocess calls, proven by `tests/test_doc_sync_gate.py::test_unrelated_diff_is_a_no_op_with_zero_subprocess_calls`):

| Diff touches | Rule | Mechanism | Severity |
|---|---|---|---|
| `app/api/**/*.py` or `app/mcp/tools/**/*.py` | routes/errors in sync | `api_inventory.py --check` and `check_agent_config.py --only errors` | HARD |
| `.claude/rules/*.md` | `.clauderules` mirror in sync | `check_agent_config.py --only rules,rule-ids` | HARD |
| `app/config.py`, with an added line shaped like a new `Settings` field | new setting documented | `.env.example` must be in the same changed-file set | HARD |
| (same, with `render.yaml` absent from the changed-file set) | — | printed warning only | SOFT |
| a sealed CI/hook-infra path (the `.github/workflows/*, .githooks/*, .claude/hooks/*, .claude/settings.json, scripts/gate/required_checks.txt` subset of `protect_sealed.py`'s `SEALED_FILES`/`SEALED_DIRS` -- see "Known limits") | sealed file changed only on a gate branch | `HEAD_REF` must start with `gate/` or `claude/gate-` | HARD |
| a new file under `alembic/versions/` | migration paired with its model change | `app/db/models.py` must be in the same changed-file set | HARD, narrow |
| (same) | whether `ARCHITECTURE.md` §6 needs updating | printed reminder only -- no mechanism | SOFT |

## How it runs

`check_doc_sync.py` takes a diff-scoped set of changed file paths (computed once, from `git diff --name-only` against a base commit) and runs each rule function against it. Every rule function that shells out takes an injectable `run` callable (default a real `subprocess.run` wrapper, `_run`), so `tests/test_doc_sync_gate.py` drives every rule with a fake, call-recording `run` and needs no real subprocess for the unit-level cases. One end-to-end test does invoke the script as a real `python3` subprocess against a throwaway git repo, for the cheapest rule (`migration_model`, pure Python, no app import) -- this is the specific class of bug GAP-GATE-04 in `STATUS.md` names ("passes as Python calls, fails as a real process").

**Base commit.** CI passes it directly via the `BASE_SHA` env var (`${{ github.event.pull_request.base.sha }}` on a PR, `${{ github.event.before }}` on a push to `master`) -- already current, because `actions/checkout` runs with `fetch-depth: 0` first. A local/manual run with no `BASE_SHA` set fetches `origin/master` before computing the merge-base, rather than trusting a possibly stale local one (the `quick_gate` bug named GAP-GATE-01, which does not fetch at all), and prints the fetched sha so staleness is visible either way.

**Branch name.** The sealed-path rule reads `HEAD_REF`, sourced in the workflow from `${{ github.head_ref }}` -- **not** `git rev-parse --abbrev-ref HEAD`, which returns the literal string `"HEAD"` under GitHub Actions' detached-merge-commit PR checkout (GAP-GATE-02). On a `push` event there is no PR head ref; the rule is skipped entirely there (`protect_sealed.py`'s local hook is the enforcement for a direct push).

**CI cost control.** The job follows `verify.yml`'s existing "Scope step → skip-but-succeed" idiom: a cheap `git diff --name-only | grep` decides whether to even install Python before running the script, and the job always concludes `success` either way so `safe_merge.sh`'s required-check wait never stalls on it. It is on `verify.yml`, which already skips every heavy job on a draft PR (`if: github.event_name == 'push' || github.event.pull_request.draft == false`) -- deliberately **not** on `eval-gate.yml`, which has no draft skip and is the workflow M-36/M-51 in `MEMORY.md` name as having already exhausted this account's Actions budget twice.

## Known limits (deliberately not auto-detected)

- **`ARCHITECTURE.md` §6 for a migration/model change** is a judgment call (does this migration change an *aggregate* the doc describes, or just add an index/column a reader would not expect documented separately?) that a regex cannot make without false positives drowning the real signal. The gate prints a reminder and never fails on it.
- **`render.yaml` for a new setting** is a warning, not a block: most settings are code-only defaults that no deployment needs to override, and a hard block here would fail PRs with nothing wrong.
- **The sealed-path rule's file list is a subset** of `protect_sealed.py`'s real `SEALED_FILES`/`SEALED_DIRS`: it deliberately excludes `evals/registry.yaml`, `evals/compliance_testset.yaml`, `evals/baseline.json` and the compliance-sealed test files listed inside the last of those. Today those are enforced only by `protect_sealed.py`'s local, session-scoped PreToolUse hook (which, by its own docstring, a shell `sed -i` outside Claude Code bypasses) plus the R-G5/R-G7 review requirement -- **not by any CI check**, this gate included. They are not part of the "CI, hooks, gate, baseline" row this gate implements; closing that gap is a separate, not-yet-filed piece of work.
- **The migration rule does not distinguish an added migration from a modified one.** R-C5 already forbids modifying a migration already on `master` outside a reviewed exception (M-67/M-68), so in practice every migration file in a feature PR's diff is new; adding git-status-based `A`/`M` detection was judged unneeded complexity for that reason.
- **The config rule's field regex is a shape heuristic** (`name: type = default` inside the `Settings` class's own line range), not a full Pydantic-aware parse. It matches every real field in `app/config.py` as of this PR; a field written in an unusual style (e.g. split across lines, or using `Field(...)` with no inline `=`) could be missed. A missed detection means the rule does not trigger -- it never produces a false block.
- **This gate is diff-scoped by design**, unlike `quick_gate`'s repo-wide `errors` step. A code path deleted from a doc by one branch while another branch still relies on it is the same failure seen from the other side, and this gate cannot see it; `check_agent_config.py`'s repo-wide checks (run in both `quick_gate` and the offline suite) are the backstop for that.

## Why one PR (R-C2)

This diff is 696 changed lines, over R-C2's 400-line "why one PR" threshold. R-G5 requires the new
test's sealing (adding `tests/test_doc_sync_gate.py` to `evals/compliance_testset.yaml`) to land in
the **same commit** that introduces the test file -- which, together with editing
`.github/workflows/verify.yml` and `scripts/gate/required_checks.txt`, already makes this one gate
change under R-G1, all on one `claude/gate-` branch. Splitting further would ship an unprovable or a
non-blocking half: the script with no CI job to prove it fires in a real process, or a job that
exists but isn't in `required_checks.txt` so no PR is actually held to it. So the script, its sealed
test, the workflow job and the required-check registration ship together, in one PR.

## What this is not

`verify-doc-sync` does not replace, and is explicitly documented (CLAUDE.md, `CONTRIBUTING.ai.md` §4) as not replacing, `eval-gate`'s `full_suite_pass_rate` gate -- the lesson of GAP-GATE-04, where a green diff-scoped local check (`quick_gate`) was mistaken for proof that the full offline suite would also pass.
