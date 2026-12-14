# GLOSSARY.md — one canonical meaning per term

Owner: co-founders. Last verified: 2026-11-30 (three Domain rows — Daily send approval, Standing sequence, Run Pipeline — verified 2026-12-03 against branch commit `54df2bba`; Daily send approval, Step-up and the six rows from 2-step verification to Removed mailbox verified 2026-12-04 against branch commit `5c4b637`, not yet on `master`; Link token and Retired key verified 2026-12-04 against branch commit `51f4b96`). Add a term in the same PR that introduces it.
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
| Campaign state | A strategy's outreach switch: `active`, `paused_manual`, `paused_bounce_rate`. | campaign status | `app/db/models.py:1002` (Strategy) |
| Lead | A prospect sourced for a strategy. Status: `LeadStatus` (sourced → enriched → email_found → verified / flagged / dropped → contacted → replied → meeting_booked → proposal_sent → opportunity → closed_won / closed_lost). | contact (CRM term), prospect (in code) | `leads` |
| F-P-T-A | Four 0–100 lead scores: Fit, Problem, Timing, Access; overall = 0.30F + 0.30P + 0.20T + 0.20A. | ICP score | `app/services/fpta_scoring.py` |
| Booking likelihood | Older single 0–100 "will they book" estimate, kept beside F-P-T-A. | conversion score | `ai_booking_likelihood` |
| ICP gate | Strict ideal-customer filter applied at lead sourcing (Apollo-first). | — | commit `5fecc61` |
| Sequence | Ordered outreach steps across channels; leads are enrolled into it. | cadence | `sequences`, `sequence_steps`, `sequence_enrollments` |
| Message | One outreach step to one lead. Status: `MessageStatus`. | email (it may be WhatsApp/phone) | `messages` |
| Channel | `ChannelType`: email, WhatsApp, LinkedIn (assisted only), phone. | — | `app/db/models.py:137` (ChannelType) |
| Daily send approval | The owner approves automatic sending once per calendar day per channel; messages wait until then. The day is counted in the account timezone (see that row). | consent (that is the recipient's) | `daily_send_approvals`, `app/services/daily_send_approval.py` (account_timezone) |
| Monthly pre-auth | Email-only pre-authorization of a month of sends (Option C). | auto-approve | `send_approval_pre_auth`, migration 0114 |
| Autopilot | Opt-in per strategy: after research, enroll qualified leads and send at the best time (DECISIONS AUTOPILOT). | auto mode | `app/services/autopilot.py` |
| Standing sequence | A sequence with `auto_enroll` on: the strategy's `verified` leads that are in no sequence are enrolled into it without a per-batch click, paced, until `auto_enroll_ends_at`. Email only, one per strategy, never beside Autopilot; switching it on stores a lawful-basis confirmation. "Auto-enrol" is the switch's name in the web app, not a second concept. | auto-enrol sequence, evergreen sequence; Autopilot (that also sources and writes the sequence) | `app/services/standing_enrollment.py`, `docs/features/standing-sequence.md` |
| Run Pipeline | The manual trigger for one strategy: start a lead search unless one is in flight or refused, enrol into the standing sequence, nudge Autopilot, hand over that strategy's due messages. It does not force a send. The Campaigns page calls it "Run pipeline now"; the connector tools are `run_outbound` and `run_outbound_in_workspace`. | Send now; "pipeline" for the research pipeline (`app/pipeline/`), which this does not run | `app/services/pipeline_run.py`, `POST /strategies/{id}/run-outbound`, `docs/features/run-pipeline.md` |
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
| Step-up | A second proof asked for at the moment of a sensitive action, on top of being signed in. Two mechanisms carry the name: for the **connector**, the OAuth scope challenge before an MCP write tool runs (`app/mcp/stepup.py`); for an **account with 2-step verification on**, a current code sent in the request as `two_step_code` (403 `two_step_required` without it). Say which one. | re-login; "verified recently" (there is no such marker) | `app/mcp/stepup.py`, `app/services/two_step.py` (step_up) |
| 2-step verification | Opt-in per account: after the right password, a second factor (authenticator app, emailed code, texted code, or a recovery code) is needed before a session exists. Off unless a `two_step_settings` row has a method enabled. | 2FA, MFA, two-factor (in user-visible text; `two_factor_required` is the API field name only) | `app/services/two_step.py`, `docs/features/two-step-verification.md` |
| Standing access | Access that outlives the request that created it and renews or works without the person: an API key, an approved connector session, a workspace membership, a webhook target, a share link. The 2-step step-up covers the first three and password changes; the rest are open (GAP-SEC-06). | persistent access, long-lived token | `docs/features/two-step-verification.md` ("Step-up") |
| Stalled lead search | A lead batch at a non-terminal stage whose row has not changed for longer than `pipeline_run.stalled_after()` (twice the task hard limit). It still blocks a new search until a person clears it, which marks it `FAILED`. Not the same as a stuck **strategy** (research pipeline). | stuck batch (in user-visible text the button is "Clear stuck search"); dead batch | `app/services/pipeline_run.py` (stalled_since), `app/services/lead_search_recovery.py` (clear_stalled) |
| Account timezone | The IANA zone an account's "day" is counted in: `users.timezone` when set, else the owner's earliest active calendar-availability row, else UTC. The sign-up form preselects America/New_York; that is a form default, not a fallback (GAP-OUT-12). | default timezone (that is the form's preselection); lead timezone (the recipient's) | `app/services/daily_send_approval.py` (account_timezone), `docs/features/account-address-timezone.md` |
| Removed mailbox | A custom SMTP mailbox with `removed_at` set: its password is erased, it is listed only to an admin, it cannot be tested or switched back on, and its row is kept so past sends resolve. Different from a **switched-off** mailbox (`is_active = false`, password kept, can be switched back on). | deleted mailbox (the row is not deleted); inactive mailbox (that is switched off) | `app/services/custom_smtp_service.py` (remove_account), `docs/features/inactive-mailboxes.md` |
| Link token | Fernet ciphertext that leaves the system inside a link: the unsubscribe token, the WhatsApp opt-in token, the video-page token and OAuth `state`. Minted under `LINK_TOKEN_KEY` when that setting is set, else under `ENCRYPTION_KEY`; verified under `LINK_TOKEN_KEY`, `ENCRYPTION_KEY`, `ENCRYPTION_KEY_PREVIOUS` and every retired key -- except OAuth `state`, which is never in delivered mail and is never accepted under a retired key. A rotation cannot re-encrypt one. Not the open pixel or a tracked link, which are an HMAC under `SECRET_KEY`. | signed link, unsubscribe hash | `app/core/crypto.py` (encrypt_link_json), `docs/features/key-rotation.md` |
| Retired key | A Fernet key that used to be `ENCRYPTION_KEY` and is kept in the comma-separated setting `LINK_TOKEN_KEYS_RETIRED` to verify link tokens in mail already delivered. It decrypts no data at rest. Moved there after a rotation, never deleted. | previous key (that is `ENCRYPTION_KEY_PREVIOUS`, used only during a rotation) | `app/core/crypto.py` (retired_link_keys), `SECURITY.md` |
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
