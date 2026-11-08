# Gate change: seal the bulk-import suppression guard, refresh the baseline

Date: 2026-11-08. Branch `claude/gate-seal-bulk-import`, stacked on
`claude/relaxed-maxwell-9yz0qs` (PR #206), because it seals the test file that PR
adds. Merge it **after #206**.

## Why this is its own PR

CLAUDE.md: a seal or baseline change is its own reviewed PR with a written
justification. The feature branch cannot seal its own guard file: sealed files
may change only on `gate/` or `claude/gate-` branches. Same pattern as #86, #92,
#94 and `8ef9e4e`.

## 1. `evals/compliance_testset.yaml`: 1 file added (60 → 61)

| File | Tests | Guard |
|---|---|---|
| tests/test_bulk_import_suppression_guards.py | 4 | CSV-imported leads skip the sourcing stage, where suppression and the F05 exclusion lists are normally checked. The import's email check (`lead_tasks.prepare_import_verification`) must therefore check them first: <br>• **Suppressed email:** the lead is dropped (`dropped_reason: suppressed`) and never sent to the paid verifier. <br>• **Suppressed phone:** dropped the same way, matched in normalised form; when nothing is left to check, no paid chain is queued. <br>• **F05-excluded domain:** dropped (`excluded`, with the exclusion row's id). <br>• **Never enrolled:** a dropped import lead is never enrolled in a sequence. |

Legal basis: CAN-SPAM §7704(a)(4) (honour opt-outs), GDPR Art. 21 (objection), CASL s. 11, PDPA (Do Not Call / withdrawal of consent). The send path's own suppression check stays the last line of defence; this guard keeps suppressed people from becoming VERIFIED, enrollable leads at all.

Not sealed: `tests/test_bulk_import_verification.py` (feature behaviour) and `tests/test_tdlr_to_vectorae.py` (an offline helper script).

## 2. `evals/baseline.json` and block fixtures: refreshed

The sealed set changed, so `dataset_hash` changed and the baseline must be
rebuilt. It is rebuilt from 2 runs with `baseline.py --runs 2`. The block
fixtures are regenerated with `--sabotage` from the honest junit, and
`healthy.json` is the second honest run. Thresholds and the registry are
unchanged.

## Evidence

| Command | Exit | Result |
|---|---|---|
| `python3 evals/tools/baseline.py --cmd 'python3 evals/run_evals.py' --runs 2` | 0 | both runs: 8,589 tests, pass 1.000, compliance 1.000 (61 sealed files); 633.4 s and 644.7 s; runtime mean 639.1 s, band_2sigma 16.0 s |
| `run_evals.py --sabotage compliance` → `block_compliance_suite_pass_rate.json` | 0 | 0.983607 (60 of 61; `tests/test_compliance.py` removed for real) |
| `run_evals.py --sabotage suite` → `block_full_suite_pass_rate.json` | 0 | 0.999884 (one injected failing test) |
| `run_evals.py --sabotage count` → `block_offline_test_count.json` | 0 | 1,674 (below the 3,150 floor) |
| `python3 evals/tools/promote.py` | 0 | PROMOTE, every metric PASS (on `healthy.json`, the second honest run) |
| `python3 evals/fixtures/verify_block_fixtures.py` | 0 | all 3 hard gates proven to fire; healthy PROMOTEs |

**Runtime note (not changed here).** These runs were measured in a cloud
session, where the suite takes about 640 s. The previous baseline (1,131 s) was
measured on a slower machine. `suite_runtime_s` is a soft metric, so a slower
CI run can show a warning but never blocks.
