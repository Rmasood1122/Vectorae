---
description: Write a compact, factual handoff of the current branch (commits, diff, rules in play, last suite result, open gaps) so a fresh or compacted session can resume without re-reading the repo.
argument-hint: [--base REF] [--repomix] [--max-diff-lines N]
allowed-tools: Bash(.claude/commands/compact-context.sh:*), Bash(npx --yes repomix@1:*)
---

!`.claude/commands/compact-context.sh --out .agent-scratch/context-handoff.md $ARGUMENTS 2>&1 || true`

Above is the handoff (also saved to `.agent-scratch/context-handoff.md`, gitignored). Add, in at most
10 lines: the current task in one sentence, what is done, what is next, and any decision waiting on
the user. Do not restate the file list. Facts only; mark anything you have not verified as UNVERIFIED.
