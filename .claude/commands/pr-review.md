---
description: Mechanical pre-review of the current diff or a PR against Vectorae rules (size, sealed files, test changes, dependencies, migrations, routes, ownership checks, secrets, agent config), followed by a full reviewer pass.
argument-hint: [--base REF | --pr NUMBER] [--strict]
allowed-tools: Bash(.claude/commands/pr-review.sh:*), Bash(git diff:*), Bash(git log:*), Read, Grep, Glob
---

Mechanical facts:
!`.claude/commands/pr-review.sh $ARGUMENTS 2>&1 || true`

New files only count once staged (`git add -N <file>` marks them without staging content).

Now act as the `reviewer` agent (`.claude/agents/reviewer.md`): read every changed file in full, check
the items the script cannot (correctness, tenant isolation in context, compliance paths, error codes per
`ERRORS.md` §5, `MEMORY.md` bug patterns M-60 to M-64), and output findings ranked Blocker / Major /
Minor with `path:line`, failure scenario and fix, then a verdict: READY, READY AFTER FIXES, or NOT READY.
Do not edit files.
