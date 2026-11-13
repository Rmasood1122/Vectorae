# Release-gate rules (loaded every session)

Mirrored line-for-line in `/.clauderules`.

- R-G1 MUST NOT edit a sealed file inside a feature task: `evals/registry.yaml`, `evals/compliance_testset.yaml`, `evals/baseline.json`, every test file listed in `evals/compliance_testset.yaml`, `.github/workflows/*`, `.githooks/*`, `.claude/hooks/*`, `.claude/settings.json`, `scripts/gate/required_checks.txt`. A gate change is its own PR on a `gate/` or `claude/gate-` branch with a written justification. Enforced: `.claude/hooks/protect_sealed.py`.
- R-G2 MUST NOT weaken, skip, `xfail`, delete or loosen a test to make a run go green. A failing test is fixed in the code, or reported.
- R-G3 MUST run `scripts/gate/quick_gate.sh` before every push (hook-enforced stamp) and `scripts/gate/full_gate.sh` before marking a PR ready for review.
- R-G4 MUST execute the tests that cover your change before committing and record the exact command and exit code. "Should pass" is not evidence.
- R-G5 MUST add a new legal or safety guard test file to the sealed list in the same commit that introduces it (which makes that commit a gate change, R-G1).
- R-G6 MUST keep tests in the offline suite deterministic and offline: no network, no real model, no wall-clock sleeps, no dependency on test order.
- R-G7 MUST NOT refresh `evals/baseline.json` to absorb a regression. A baseline refresh needs two green runs and its own gate PR (`docs/program/plans/phase1-03-baseline-refresh.md`).
