# Baseline refresh 2026-12-01 (sealed-file change) — GAP-GATE-03

Sealed files changed (`CLAUDE.md`, "Where to change what" → "CI, hooks, gate, baseline"):
`evals/registry.yaml`, `evals/baseline.json`. Also regenerated because they embed the
registry/dataset hash: the three gate fixtures in `evals/fixtures/`. `evals/run_evals.py`
docstring numbers updated (comment text only; no logic change). No test, threshold
direction, sealed compliance file list or CI step changes.

This follows the same procedure as the 2026-10-10 refresh
(`docs/program/plans/phase1-03-baseline-refresh.md`); read that first for the full
rationale of the method. This file records only what changed this time.

## Why

GAP-GATE-03 (filed 2026-11-21): `evals/baseline.json` recorded 8,589 tests; the suite had
grown to 9,286 by #280/#282 and to 10,222 by 2026-12-01 (pipeline-health PR1-PR4,
`approve_sequence`, `source_dataset_leads` and others landing since). Two consequences:
`offline_test_count`'s hard floor (3150, set in the 2026-10-10 refresh for a ~3,319-test
suite) passes trivially against a 10,222-test suite — mass test deletion would not be
caught until over 7,000 tests were gone. And every `promote.py` run now **blocks outright**
(not just warns) with `DECISION: BLOCK — stale baseline: manifest mismatch — dataset_hash`,
because the candidate's `dataset_hash`/`registry_hash` manifest no longer matches the
baseline's stored one at all — confirmed red on `master` itself on every commit since
`53900122` (PR #347) through `3d7915c1` (PR #356), not specific to any one PR.

## Change

| Item | Before | After |
|---|---|---|
| `offline_test_count` floor (hard) | 3150 | **9700** (~95% of 10,222) |
| baseline `offline_test_count` | 8,589 | 10,222 |
| baseline `suite_runtime_s` | 639.1 s (band 16.0) | 892.0 s (band 27.2) |
| baseline runs | 2 | 2 |
| baseline `manifest.dataset_hash` | stale (pre-dates PR #347 etc.) | current |
| fixtures | measured against old registry/dataset | re-measured against current |

Why 9700 and not 10,222: same ~5% headroom rule as the 2026-10-10 refresh (3150/3319 ≈
94.9%; 9700/10222 ≈ 94.9%) — a legitimate refactor that merges or removes some tests is not
blocked, but deleting more than ~500 tests now needs its own reviewed PR.

## How the numbers were produced (not typed)

```
python3 evals/tools/registry_lint.py evals/registry.yaml                  # exit 0
python3 evals/tools/baseline.py --cmd "python3 evals/run_evals.py" --runs 2   # exit 0
cp evals/candidate.json evals/fixtures/healthy.json
python3 evals/run_evals.py --sabotage compliance --from-junit out_evals/junit.xml --out <tmp>/sab_compliance.json  # -> block_compliance_suite_pass_rate.json
python3 evals/run_evals.py --sabotage suite      --from-junit out_evals/junit.xml --out <tmp>/sab_suite.json       # -> block_full_suite_pass_rate.json
python3 evals/run_evals.py --sabotage count      --from-junit out_evals/junit.xml --out <tmp>/sab_count.json       # -> block_offline_test_count.json
python3 evals/tools/promote.py                                            # PROMOTE
python3 evals/fixtures/verify_block_fixtures.py                           # all hard gates proven to block
```

Measured scores: both of 2 runs identical, 10,222 tests / pass rates 1.0 / 901.6 s and
882.4 s (mean 892.0 s, band 27.2 s). Sabotage `compliance` → compliance rate 0.983871
(`tests/test_compliance.py` excluded, zero tests executed); `suite` → full-suite rate
0.999902 (one injected failing test); `count` → 1,706 executed tests (well under the new
9700 floor).

**A local-environment trap found and corrected before trusting the numbers (MEMORY.md
M-95):** the first attempt at these two runs read `full_suite_pass_rate` as 0.999804 on
*both* runs — identical, so not flaky — because `.claude/worktrees/` held six finished,
already-merged background agents' nested checkouts, and `check_agent_config.py`'s
`paths`/`ignore` checks (which the full suite calls) cannot tell a nested repo's own stale
doc references from this one's. Removed with `git worktree remove --force` (not a bare
`rm -rf`, which would leave `.git/worktrees/` metadata behind); the re-run was clean
(1.0/1.0 both runs). The baseline recorded here is from the clean re-run only.

## Interaction with other open work

Any PR opened before this one merges still carries the stale baseline in its own branch;
its `gate` check will keep reading `BLOCK — stale baseline` until `master` is merged into
it (or it's rebased), the same way #357 did. That is expected and is not a regression in
those PRs.
