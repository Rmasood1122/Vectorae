# CONTRIBUTING.ai.md — how humans and Claude work together on Vectorae

This file owns the **workflow** between people and agents. Context: `CLAUDE.md`.
Constraints: `.claude/rules/*.md` (cited by ID). Roles and handoffs: `AGENTS.md`.
Owner: co-founders (Ahmad Shahid, Rehan Masood — DECISIONS FOUNDERS). Last verified: 2026-11-30.

## 1. Task intake (what a human gives an agent)

Use one of the templates, filled in completely; an agent asks for any empty required field
before planning:
- a bug → `.claude/prompts/bug-report-template.md`
- a refactor → `.claude/prompts/refactor-template.md`
- a feature or anything else → this block:

```
Goal (one sentence, user-visible outcome):
Acceptance criteria (numbered, each checkable by a command or a click path):
Out of scope:
Constraints (deadline, budget, files that must not change):
Links (issue, gap id GAP-*, finding F-*, decision id):
Risk area (tick): [ ] schema [ ] send path/compliance [ ] auth/tokens [ ] billing [ ] CI/gate [ ] legal copy
```
`/fix-issue <number>` builds this block from a GitHub issue.

## 2. Plan first

An agent writes a plan (`planner`, `AGENTS.md`) and waits for a human "go" when **any** is true:
more than one file changes; a risk box is ticked; a migration, dependency or route is added;
the estimate exceeds 400 changed lines (R-C2). Otherwise it may implement directly and
show the plan in the PR description. A human may always say "plan first".

## 3. Branches, commits, PRs

| Item | Convention | Evidence / enforcement |
|---|---|---|
| Feature/fix branch | `claude/<short-slug>` for agent work, `<name>/<slug>` for humans | observed history |
| Gate branch | `gate/<slug>` or `claude/gate-<slug>`; only sealed-file changes, nothing else | `.claude/hooks/protect_sealed.py` |
| Commit subject | Conventional style: `feat:`, `fix:`, `test:`, `docs(<scope>):`, `chore:`, `legal:`; imperative, ≤ 72 chars | observed on `master` |
| Commit body | why, what changed, how it was verified (commands) | — |
| Author identity | DECISIONS AUTHOR names `Ahmad317-Engineer`; the last 40 commits on `master` are 29 `Claude <noreply@anthropic.com>` and 11 Rehan Masood (re-measured 2026-11-30; this count moves with every commit, re-check with the command at right rather than trusting the number). Founders must confirm or supersede AUTHOR; until then do not rewrite authors. | `git log origin/master --format=%an -40 \| sort \| uniq -c` |
| AI attribution | Every AI-assisted commit keeps a `Co-Authored-By: <model> <noreply@anthropic.com>` trailer; the PR body names the model, the session link if any, and the human who reviewed it | this policy |
| PR size | ≤ 800 changed lines, "Why one PR" above 400 (R-C2) | `/pr-review` reports it |
| PR description | Evidence package (`CLAUDE.md`), linked gap/finding ids, out-of-scope discoveries | `reviewer` rejects without it |
| Draft → ready | only after `scripts/gate/full_gate.sh` exits 0 (R-G3) | — |
| Pushes to a PR | Push when the change set is complete and `scripts/gate/quick_gate.sh` passes: one push to open the PR, then one per review round. Do not push each commit as you make it; batch small fixes and doc corrections into one PR. A PR that took more than three pushes says why in its description. A draft PR is not free: `eval-gate` runs on drafts too | convention, not enforced; CI is billed on this private repo, about 29 runner minutes per push and again on `master` at merge (`MEMORY.md` M-51) |

## 4. Review gates (in order; each must pass before the next)

1. Local: targeted tests executed (R-G4) and `scripts/gate/quick_gate.sh` stamp (hook-enforced, R-G3).
2. Agent review: `reviewer` verdict READY (plus `security-reviewer` / `perf-reviewer` when flagged).
3. CI: every job in `scripts/gate/required_checks.txt` green on the PR head. The advisory
   `claude-ai-review` workflow, if installed, is never a required check. `verify-doc-sync` is
   diff-scoped (`docs/features/doc-sync-gate.md`) and does NOT substitute for `eval-gate`'s
   `full_suite_pass_rate` (GAP-GATE-04).
4. Merge: a human runs `scripts/gate/safe_merge.sh <PR> --dry-run`, then without `--dry-run` (R-S4).
   If GitHub cannot start jobs, run `scripts/gate/local_ci.sh` and add `--local-ci` (DECISIONS MERGE-LOCAL, `docs/features/local-ci.md`).
5. After merge: co-founder review (MERGE-B); `post-merge-alarm` opens a `master-broken` issue if master goes red.
6. Deploy: automatic on Render for both `leadpilot-api` and `leadpilot-worker` (`autoDeploy: yes`, branch `master`, ~2 min after merge — M-35; deploy by hand only if a merge did not trigger one) and manual on Vercel; smoke `GET /health` → `status: ok`.

## 5. Never merged as AI-authored without a named human reviewer approving that file

The PR must name the reviewer for these paths, even if everything is green:
- Legal text: `docs/PRIVACY_POLICY.md`, `frontend/src/app/privacy/`, `frontend/src/app/terms/` (DECISIONS LEGAL-101: lawyer-reviewed).
- Pricing, plan limits and marketing claims: `app/core/plans.py`, `app/core/billing_catalog.py`, `frontend/src/content/plans-snapshot.json`, `frontend/src/content/product-facts.json`, `frontend/src/content/geo/compare.ts` (DECISIONS D1, D4; gap register GAP-CL-*).
- Compliance guard code and sealed tests (`evals/compliance_testset.yaml`), consent and suppression logic.
- Auth, sessions, OAuth/MCP auth, crypto: `app/services/auth.py`, `app/services/oauth_server.py`, `app/mcp/auth.py`, `app/core/crypto.py`.
- Billing and Stripe webhooks: `app/integrations/stripe_billing.py`, `app/api/billing.py`.
- Migrations that drop, rename or rewrite data.
- Deploy and CI: `render.yaml`, `Dockerfile`, `docker-compose.prod.yml`, `.github/workflows/*`.
- Founder records: `docs/program/DECISIONS.md` (agents propose; founders write).
- Help-center articles (also need `help-center-fact-checker` verdict).

## 6. Rollback procedure

Decide in this order; record what you did in the incident's issue and in `MEMORY.md` if it teaches something.

| Step | When | How |
|---|---|---|
| 1. Kill switch | A feature misbehaves in production and has a switch | Env on Render + restart: `SIGNUP_ENABLED=false`, `SUPPORT_CHAT_ENABLED=false`, `CRM_STREAM_MAX_SECONDS=0`, `REQUIRE_EMAIL_VERIFICATION=false`, `EMAIL_PROVIDER=console` (stops all mail). Flags such as `quickstart_enabled`, `reply_copilot_enabled`, `spend_guard_enabled` are in Admin > system settings (`app/services/system_settings.py`). Seconds, no data change. |
| 2. Pause sending | Bad outreach is going out | Pause the campaign (`POST /strategies/{strategy_id}/campaign/pause`) or stop the worker on Render. |
| 3. Redeploy previous build | A deploy broke the API, worker or web | Render: deploy the previous commit for `leadpilot-api` / `leadpilot-worker`. Vercel: promote the previous production deployment. |
| 4. Revert in git | The bad change must leave `master` | `git revert -m 1 <merge-sha>` on a new branch → PR → gate → `safe_merge.sh`. Never force-push `master` (R-S3). |
| 5. Schema | A migration caused it | Fix forward with a new migration by default. `alembic downgrade -1` only if that migration's downgrade is non-destructive and was exercised by `verify-backend-postgres`; never against production without the user (R-S2). |

## 7. Working agreements

- Agents state facts with evidence (`path:line`, command output, DECISIONS id); a claim without it is labelled UNVERIFIED.
- Out-of-scope discoveries go in the PR's evidence item 7 and, if durable, a `MEMORY.md` entry; they are not fixed in passing (R-C1).
- A human who corrects an agent twice on the same point adds a `MEMORY.md` entry or a rule, so the third session does not repeat it.
- Keep AI review cost visible: the advisory review workflow runs only on non-draft PRs; skip it with the `skip-ai-review` label.
