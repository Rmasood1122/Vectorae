---
description: Run only the backend and frontend tests affected by the current diff (changed tests, tests importing changed app modules, sealed compliance tests for send-path changes).
argument-hint: [--base REF] [--list] [--backend-only|--frontend-only]
allowed-tools: Bash(.claude/commands/test-diff.sh:*)
---

Selected tests (dry run):
!`.claude/commands/test-diff.sh --list $ARGUMENTS 2>&1 || true`

Now run `.claude/commands/test-diff.sh $ARGUMENTS` (without `--list` unless the user passed it) and
report: the command, its exit code, pass/fail counts, and every failure with its first assertion line.
A failing test is reported or fixed in code, never loosened (R-G2). This is the fast loop;
`scripts/gate/quick_gate.sh` is still required before push (R-G3).
