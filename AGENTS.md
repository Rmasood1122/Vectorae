# AGENTS.md — agent roster, handoffs and escalation

For Claude Code, the role definitions are real subagents in `.claude/agents/<name>.md`
(their `tools:` line is enforced). Other coding agents (Codex, Cursor, Copilot) that read
`AGENTS.md`: your instructions are `CLAUDE.md` plus `.claude/rules/*.md`; read both first.
This file owns only **who does what, what passes between roles, and when to stop**.
Owner: co-founders. Last verified: 2026-11-13.

## Roster

| Agent | Responsibility | Tools (enforced) | Writes | Typical trigger |
|---|---|---|---|---|
| `planner` | Requirement → testable plan, risk flags, rule IDs | Read, Grep, Glob | nothing | any multi-file, schema, send-path, auth, billing or CI task |
| `implementer` | Test-first implementation of an accepted plan; evidence package | Read, Edit, Write, Grep, Glob, Bash | code, tests, docs in scope | plan accepted |
| `reviewer` | Independent diff review; merge-readiness verdict | Read, Grep, Glob, Bash (read-only use) | nothing | before marking a PR ready |
| `security-reviewer` | security-audit skill on a diff or area, with proof | Read, Grep, Glob, Bash (read-only use) | `/tmp` only | auth, tokens, webhooks, public routes, crypto, uploads, fetches, new deps |
| `perf-reviewer` | Baseline-first performance review | Read, Grep, Glob, Bash (read-only use) | `/tmp` only | list endpoints, bulk tasks, heavy queries, bundle size |
| `docs-keeper` | Keep agent docs true to code; regenerate generated sections | Read, Edit, Write, Grep, Glob, Bash | Markdown + generated docs only | after route/error/schema/CI/deploy/rule changes |
| `help-center-fact-checker` (existing) | Verdict table for help-center article claims | Read, Grep, Glob | nothing | any change under `docs/help-center/` |

"Read-only use" is an instruction, not a sandbox: Bash can write. The reviewer roles must
not edit, commit or push; `.claude/hooks/*` still block force-push, unstamped push and merge.

## Standard flow

```mermaid
flowchart LR
  T[Task intake<br/>CONTRIBUTING.ai.md §1] --> P[planner]
  P -->|plan + open questions| U{User accepts?}
  U -->|no / questions| T
  U -->|yes| S{auth / public route / webhook?}
  S -->|yes| SR1[security-reviewer<br/>threat notes]
  S -->|no| I[implementer]
  SR1 --> I
  I -->|evidence package| R[reviewer]
  R -->|security surface| SR2[security-reviewer]
  R -->|perf surface| PR[perf-reviewer]
  R -->|READY| D[docs-keeper]
  SR2 --> R
  PR --> R
  D --> H[Human: safe_merge.sh]
```

Small tasks (one file, no rule flags from §Escalation) may go user → `implementer` → `reviewer`.

## Handoff contracts (what each arrow must carry)

| From → To | Must include | Rejected if |
|---|---|---|
| user → `planner` | task in the intake format (`CONTRIBUTING.ai.md` §1) | no acceptance criterion can be stated |
| `planner` → `implementer` | requirement, out-of-scope list, numbered acceptance criteria, file list (existing paths verified), tests-first list, risk flags with rule IDs | any path unverified; open questions unanswered |
| `implementer` → `reviewer` | branch name, commit SHAs, the 8-item evidence package (`CLAUDE.md`), pre-fix failing output | any item missing ⇒ NOT VERIFIED, returned unread |
| `reviewer` → `implementer` | ranked findings with `path:line`, failure scenario, required fix | — |
| `reviewer` → `security-reviewer` / `perf-reviewer` | the diff range and the specific surface (route, task, query) | — |
| `security-reviewer` → `reviewer` | findings with severity and proof; UNVERIFIED list | a Critical/High without proof is downgraded to UNVERIFIED, not dropped |
| `reviewer` → `docs-keeper` | verdict READY, list of contracts changed (routes, errors, schema, env vars, CI) | — |
| `docs-keeper` → human | doc diff, checker and test output | checker not green |

The final merge is always a human running `scripts/gate/safe_merge.sh <PR>` (R-S4).

## Escalation (stop and ask the user, with the evidence so far)

| Situation | Who stops | Rule |
|---|---|---|
| The fix needs a sealed file, a baseline refresh or a CI change | any | R-G1, R-G7 |
| A test fails and the only way to green is changing the test | `implementer` | R-G2 |
| A new dependency, or a version bump | `planner` / `implementer` | R-C3 |
| Anything touching production data, deploys or env vars | any | R-S2 |
| An irreversible step not clearly requested | any | R-S8 |
| A compliance rule seems to block a legitimate feature | any | R-L1–R-L7; founders decide, never the agent |
| Legal text, pricing claims, Terms/Privacy | any | `CONTRIBUTING.ai.md` §5 |
| Diff will exceed 800 lines | `planner` | R-C2: propose a split |
| Two attempts at the same fix failed | `implementer` | report both attempts and the hypothesis that failed; do not try a third variation blind |
| Reviewer and implementer disagree twice on one finding | `reviewer` | escalate the disagreement with both arguments |

## Parallel work

Run `security-reviewer` and `perf-reviewer` in parallel after `reviewer` flags both surfaces;
they share no writable state. Never run two `implementer`s on the same branch. Use a separate
git worktree per concurrent implementer, one branch each, merged only via `safe_merge.sh`.
