# GLOSSARY.md — one canonical meaning per term

Owner: co-founders. Last verified: 2026-11-13. Add a term in the same PR that introduces it.
The customer-facing glossary `plugins/leadpilot/skills/leadpilot-outbound/references/glossary.md`
(mirrored in `.claude/skills/leadpilot-outbound/`) is a subset; where it disagrees, fix it to match this file.
Enum values below are copied from `app/db/models.py`; the code wins if they drift.

## Product and brand

| Term | Definition | Avoid | Where |
|---|---|---|---|
| Vectorae | The only public product name (DECISIONS VEC-NAME). | every retired name in `.brand-allowlist`; "CalendarHarvest" as a product name | `scripts/gate/brand_lint.py`, `.brand-allowlist` |
| calendarharvest.com | The production **domain** and from-address domain, not a brand. | — | `render.yaml`, `app/config.py` |
| Legacy identifiers | Old-name ids that external state depends on (Render services `leadpilot-api` / `leadpilot-worker`, the Python package name, Celery task names). Each is listed with a reason in `.brand-allowlist`; never shown to users. | renaming them in passing | `render.yaml`, `pyproject.toml` |

## Domain

| Term | Definition | Avoid | Where |
|---|---|---|---|
| Product | Something the account sells (a product or a skill). Strategies are created per product. | offer, service | `products` |
| Past client | A customer of the product the user names; with past clients the flow is `with_clients` (72 research steps), without it `no_clients` (144). | reference customer | `past_clients`, `FlowType` |
| Strategy | One AI research run for a product plus the outreach campaign that follows it. Status: `StrategyStatus` (pending, researching, verifying, verified, needs_human_review, failed, budget_exhausted). | campaign (for the whole thing), plan | `strategies`, `app/pipeline/engine.py` |
| Research step | One unit of the research pipeline; persisted with its output. | stage | `research_steps` |
| Verification pass | A judge pass over the research that can approve, fix or flag it. | review | `app/verification/` |
| Campaign state | A strategy's outreach switch: `active`, `paused_manual`, `paused_bounce_rate`. | campaign status | `app/db/models.py:993` |
| Lead | A prospect sourced for a strategy. Status: `LeadStatus` (sourced → enriched → email_found → verified / flagged / dropped → contacted → replied → meeting_booked → proposal_sent → opportunity → closed_won / closed_lost). | contact (CRM term), prospect (in code) | `leads` |
| F-P-T-A | Four 0–100 lead scores: Fit, Problem, Timing, Access; overall = 0.30F + 0.30P + 0.20T + 0.20A. | ICP score | `app/services/fpta_scoring.py` |
| Booking likelihood | Older single 0–100 "will they book" estimate, kept beside F-P-T-A. | conversion score | `ai_booking_likelihood` |
| ICP gate | Strict ideal-customer filter applied at lead sourcing (Apollo-first). | — | commit `5fecc61` |
| Sequence | Ordered outreach steps across channels; leads are enrolled into it. | cadence | `sequences`, `sequence_steps`, `sequence_enrollments` |
| Message | One outreach step to one lead. Status: `MessageStatus`. | email (it may be WhatsApp/phone) | `messages` |
| Channel | `ChannelType`: email, WhatsApp, LinkedIn (assisted only), phone. | — | `app/db/models.py:136` |
| Daily send approval | The owner approves automatic sending once per UTC day per channel; messages wait until then. | consent (that is the recipient's) | `daily_send_approvals` |
| Monthly pre-auth | Email-only pre-authorization of a month of sends (Option C). | auto-approve | `send_approval_pre_auth`, migration 0114 |
| Autopilot | Opt-in per strategy: after research, enroll qualified leads and send at the best time (DECISIONS AUTOPILOT). | auto mode | `app/services/autopilot.py` |
| Claim check | Pre-send check of a message's factual claims against evidence; verdicts `verified`, `stripped`, `rewritten`. | fact check | `app/agents/claim_check.py`, `claim_verification_log` |
| Suppression | A recipient who must never be contacted again (unsubscribe, bounce, complaint, manual). | blacklist | `suppression_list`, code `SUPPRESSED` |
| Consent event | A recorded opt-in or withdrawal; withdrawal applies across channels. | — | `consent_events` |
| L0 / L3 (LinkedIn) | L0: the app creates a task, the user acts on LinkedIn themselves. L3: consent-first CSV import. No automated LinkedIn actions exist. | LinkedIn automation | `app/services/linkedin_tasks.py`, gap register GAP-LI-01 |
| Attribution | Which message earned an outcome; methods `direct_reply`, `thread_match`, `last_touch`, `none`. | credit | `attribution_entries` |
| Outcome | A recorded result event (`OutcomeEvent`) used for learning. | conversion | `outcomes` |
| Playbook | Learned per-pattern performance used to steer future strategies. | templates | `playbook_scores` |
| Spend guard | Per-account AI spend cap and forecast; refusal code `monthly_spend_cap_reached`. | budget (that is per strategy) | `app/services/spend_guard.py` |
| Plan | Billing tier (`PlanTier`) gating features and quotas; refusal `plan_limit_exceeded` (402). | subscription (that is the Stripe object) | `app/core/plans.py` |
| Workspace | A shared account; principal = owner, actor = who signed in. | team, org | `workspaces`, `request.state.actor` |
| Help AI | The in-app support assistant answering only from `docs/help-center/` articles via `help_chunks`. | chatbot | `app/services/help_center.py` |
| Connector | The Claude/ChatGPT MCP integration at `/mcp`. | plugin (that is `plugins/leadpilot`) | `app/mcp/` |
| Step-up | Re-authorization required before an MCP write tool runs. | — | `app/mcp/stepup.py` |
| Untrusted content | Text written by outsiders (leads, replies, web pages) that is delimited before it reaches a model. | user input | `app/services/prompt_safety.py`, `app/mcp/untrusted.py` |
| Owner filter | The `WHERE owner = current user` clause every tenant-owned query must carry. | tenant scoping | CLAUDE.md, `app/services/` |
| Capability token | An unguessable token in a URL that by itself authorizes one action (unsubscribe, opt-in, share). | magic link | `API_CONTRACTS.md` §3 |
| `request_id` | Per-request correlation id, response header `X-Request-ID`. | trace id | `app/core/logging.py` |

## Engineering process

| Term | Definition | Avoid | Where |
|---|---|---|---|
| Offline suite | All tests outside `tests/integration`; SQLite in-memory, FakeClaude, zero network. | unit tests | `pyproject.toml` `norecursedirs` |
| FakeClaude | Deterministic stand-in for Anthropic in tests; real calls are blocked by autouse fixtures. | mock LLM | `tests/conftest.py` `fake_claude`, `no_real_anthropic` |
| Candidate | Metrics of the current run (`evals/candidate.json`). | results | `evals/run_evals.py` |
| Baseline | Committed reference metrics with 2σ bands (`evals/baseline.json`). Sealed. | golden numbers | `evals/tools/baseline.py` |
| Release gate / PROMOTE / BLOCK | `promote.py` compares candidate vs baseline: exit 0 = PROMOTE, 1 = BLOCK. | pass/fail | `evals/tools/promote.py` |
| Block fixtures | Saved failing candidates proving each hard gate fires ("seen-it-fire"). | — | `evals/fixtures/` |
| Sealed file | A file only editable on a `gate/` or `claude/gate-` branch, in its own reviewed PR. | locked | `.claude/hooks/protect_sealed.py`, `evals/compliance_testset.yaml` |
| Quick gate / stamp | Pre-push check of the diff; on success writes `<git-common-dir>/leadpilot-gate/<tree>.ok`, which push hooks require. | lint | `scripts/gate/quick_gate.py` |
| Full gate | Local run of what CI runs. | — | `scripts/gate/full_gate.sh` |
| Required checks | CI job names that must be green before `safe_merge`. | — | `scripts/gate/required_checks.txt` |
| safe_merge | The only allowed way to merge to `master` (MERGE-B). | merge button, `gh pr merge` | `scripts/gate/safe_merge.sh` |
| Evidence package | The 8 items every task returns (CLAUDE.md). | summary | `CLAUDE.md` |
| Golden case | A fixed AI-task input with graded expectations (T01–T35). | eval sample | `evals/ai/golden/`, `tests/ai-golden-cases/MANIFEST.md` |
| Gap register | Program list of production-readiness gaps (`GAP-*`). | backlog | `evals/vectorae/gap_register.csv` |
| Finding | Audit item `F-*` with status. | issue | `docs/FINDINGS_REGISTER.md` |
| P0-D | Founder decision: self-hosted, single-tenant per deployment; sign-up is still open by default. | — | `docs/program/DECISIONS.md` |
