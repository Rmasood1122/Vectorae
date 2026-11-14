---
description: Draft a changelog section from conventional-commit subjects in a commit range, grouped by type, for a human to edit before release.
argument-hint: --from REF | --since DATE [--to REF] [--title TEXT] [--write FILE --dry-run]
allowed-tools: Bash(.claude/commands/changelog-gen.sh:*)
disable-model-invocation: true
---

Run `.claude/commands/changelog-gen.sh $ARGUMENTS` and show the draft.

Then review it against DECISIONS D1 (copy must describe what the code does): flag any line that
overstates a feature, names an internal-only change as user-facing, or mentions an old product name.
Only write to a file if the user passed `--write`; run it with `--dry-run` first and show the result.
