# ARCHITECTURE.md — Vectorae

Owner: co-founders (`docs/program/DECISIONS.md` FOUNDERS). Last verified: 2026-11-30
against `master` @ `5219350e`. Update in the same PR as any change to: a deploy target,
a Celery queue, a router group, a trust boundary, or an external provider.
Partly re-verified 2026-12-03 against branch commit `54df2bba` (not yet on `master`): the §5
enrollment node, the §6 Outreach row and three §9 rows (standing-sequence sweep, daily lead
search without criteria, no sending account). Nothing else was re-read on that date.
§8 items 8 and 9 (logs, encryption and link-token keys) re-verified 2026-12-04 against branch
commit `51f4b96` (not yet on `master`).
Re-verified 2026-12-04 against branch commit `5c4b637` (not yet on `master`): three §6 rows (Identity, Prospects, Outreach), §8 item 7 and the §9 rows for the onboarding-email catch-up and the stalled lead search. Counts in §3 are as of 2026-11-30; the live operation count is `python3 scripts/agent/api_inventory.py --check`.
`docs/architecture.md` is the older narrative; where it names files that no longer
exist (`app/api/campaigns.py`, `app/services/pipeline_service.py`,
`strategy_service.py`, `lead_service.py`, `playbook.py`), this file wins.

## 1. System context

Vectorae turns a product description into a verified outbound strategy, sources and
verifies leads, runs compliant multi-channel outreach, and books meetings. Every send
is checked against compliance rules at the moment of sending (CAN-SPAM, GDPR, CASL, PDPA).

```mermaid
flowchart LR
  U[Account owner<br/>browser / Android] -->|HTTPS JWT| FE[Next.js static export<br/>Vercel]
  FE -->|REST JWT / API key| API[FastAPI API<br/>Render: leadpilot-api]
  C[Claude / ChatGPT connector] -->|OAuth 2.1 + MCP<br/>/mcp| API
  SDK[Python SDK / Zapier<br/>personal API key] --> API
  API --> PG[(PostgreSQL 16 + pgvector<br/>Neon)]
  API --> R[(Redis<br/>Upstash)]
  W[Celery worker<br/>Render: leadpilot-worker] --> R
  API -->|beat only, GAP-LV-07| R
  W --> PG
  W -->|LLM| AN[Anthropic API]
  W -->|leads| AP[Apollo / Hunter]
  W -->|send| CH[Gmail · SMTP · Resend · WhatsApp Cloud · voice]
  EXT[Stripe · Calendly · HubSpot · Salesforce<br/>Meta · Vapi · ElevenLabs · Recall] -->|signed webhooks| API
```

## 2. Deployables

| Unit | Code | Runtime | Deployed as | Evidence |
|---|---|---|---|---|
| API | `app/` (`app.main:app`) | Python 3.11 image (CI tests 3.12) | Render web `leadpilot-api`, starter plan, Oregon | `render.yaml:75` (plan), `Dockerfile:14` |
| Worker | `app/workers/` | same image | Render web `leadpilot-worker` (Celery worker and a one-route health server; **beat is NOT here** since GAP-LV-07) | `scripts/render_worker_entrypoint.sh` |
| Beat | `app/workers/celery_app.py` `beat_schedule` | same image | Runs inside the **API** container, which had 274 MiB spare against the worker's 4 MiB (GAP-LV-07). **Exactly one** beat may run anywhere, or every scheduled job fires twice | `scripts/render_api_entrypoint.sh`, `tests/test_worker_topology.py` |
| Web app | `frontend/` | Next 16.4.5, `output: 'export'` | Vercel (static) | `frontend/next.config.js:17`, `frontend/vercel.json` |
| Android | `frontend/android` (Capacitor 6) | Gradle, JDK 17 | AAB via `.github/workflows/android-release.yml` | workflow |
| SDK | `sdk/` | Python | PyPI via `release/sdk-v*` tag | `.github/workflows/pypi-release.yml` |
| Native agent cores | `native/rust`, `native/cpp` | Rust + C++ wheels | optional; parity-tested | `verify.yml` job `verify-native-agents` |
| Status page | `status-page/` | Node | separate app; public page lives at `/status` on the main site | `docs/program/DECISIONS.md` D6 |

Migrations run in the API container entrypoint against `MIGRATION_DATABASE_URL`
(Neon direct endpoint), not in `preDeployCommand` (`render.yaml:96` (preDeployCommand)).
Render auto-deploy is **ON** for API and worker (`autoDeploy: yes`,
`autoDeployTrigger: commit`, branch `master`; Render API read 2026-11-21, and M-35,
which supersedes the "observed OFF" note in `docs/program/BASELINE.md` §6): a merge
to `master` **does** deploy by itself, within ~2 minutes.

## 3. Backend layering

| Layer | Path | Rule |
|---|---|---|
| HTTP | `app/api/*.py` (~90 routers, 638 operations) | Validate, authorize, call a service. No business logic that the MCP connector would need (DECISIONS CONN-SERVICES). |
| Auth deps | `app/api/deps.py`, `app/services/auth.py` | `get_current_user` is the chokepoint (JWT HS256 or personal API key); `require_admin` refuses API keys and suspended users. |
| Services | `app/services/` | Business logic; tenant-owned queries filter by owner. |
| Agents | `app/agents/` | Claim check, deliverability guard, follow-up timing, lead priority, reply triage, supervisor; Python reference + native parity. |
| Pipeline | `app/pipeline/engine.py`, `registry.py` | 72-step research (144 with no past clients), then verification passes (`app/verification/`). |
| Integrations | `app/integrations/` | One adapter per provider; compliance enforced at the adapter (`whatsapp.py`, `phone_channel.py`, `linkedin_channel.py`). |
| Persistence | `app/db/models.py` (+ `app/models/`) | SQLAlchemy 2.0 sync ORM, ~148 tables; Alembic in `alembic/versions` (head: `alembic heads`). |
| Workers | `app/workers/*_tasks.py`, `celery_app.py` | Queues: `pipeline`, `outreach`, `learning`, `default`, `notifications`. |
| MCP | `app/mcp/` | Streamable HTTP at `/mcp`; scopes (`scopes.py`), step-up (`stepup.py`), untrusted-content wrapping (`untrusted.py`). |
| Cross-cutting | `app/core/` | errors, logging (structlog + request id), rate limiting, crypto, plans, production guard. |

## 4. Request lifecycle (authenticated REST)

```mermaid
sequenceDiagram
  participant B as Browser
  participant M as Middleware
  participant D as Dependencies
  participant H as Handler
  participant S as Service
  participant DB as PostgreSQL
  B->>M: request (Authorization: Bearer / X-API-Key)
  M->>M: RequestIDMiddleware binds request_id; CORS
  M->>D: get_db, get_current_user (suspension check)
  D-->>H: User (workspace actor in request.state.actor)
  H->>D: rate_limit_dependency (Redis INCR+EXPIRE, fails open)
  H->>S: call with owner-scoped arguments
  S->>DB: queries filtered by owner
  S-->>H: result or app error (app/core/exceptions.py)
  H-->>B: 2xx JSON, or error shape per ERRORS.md
```

Error shapes are not uniform today; see `ERRORS.md` §1 before writing a client.

## 5. Core data flow: strategy → booked meeting

```mermaid
flowchart TD
  P[Product + past clients] --> ST[Strategy created<br/>POST /products/{product_id}/strategies]
  ST -->|queue: pipeline| RS[Research steps 1..72/144<br/>research_steps]
  RS --> VF[Verification passes<br/>app/verification]
  VF -->|verified| LS[Lead sourcing + enrichment<br/>Apollo-first, ICP gate]
  LS --> SC[F-P-T-A scoring, email verdict]
  SC --> SQ[Sequence enrollment<br/>manual launch, Autopilot opt-in,<br/>or a standing sequence]
  SQ --> GA{Daily send approval<br/>or monthly pre-auth}
  GA -->|approved| CK[Claim check + compliance guards<br/>suppression, opt-in, unsubscribe]
  CK -->|queue: outreach| SEND[Channel adapter send]
  SEND --> RP[Inbound reply / webhook]
  RP --> TR[Reply triage, intent, copilot]
  TR --> MT[Meeting booked<br/>Calendly / booking pages]
  MT --> AT[Attribution ledger + playbook learning<br/>queue: learning]
```

## 6. Data model summary (owner = `users.id` unless stated)

| Aggregate | Tables (selection) | Notes |
|---|---|---|
| Identity | `users`, `auth_sessions`, `api_keys`, `workspaces`, `workspace_members`, `client_workspaces`, `oauth_clients`, `oauth_authorization_codes`, `two_step_settings`, `two_step_recovery_codes`, `two_step_codes`, `two_step_challenges`, `two_step_session_grants` | Workspace principal = owner; admin rights belong to the signed-in actor. Migration `0121_account_address_timezone` adds six nullable `address_*` columns to `users` and `client_workspaces` and `users.timezone` (IANA name), no backfill; the email footer's postal line is the client's, else the account's, else `settings.sender_identity` (`app/services/account_profile.py` (postal_line_for_strategy)). Migration `0123_two_step_verification` adds the five `two_step_*` tables, each `user_id → users.id ON DELETE CASCADE`; no row means 2-step verification is off (`docs/features/two-step-verification.md`). |
| Offer | `products`, `past_clients`, `voice_profiles` | |
| Research | `strategies`, `research_steps`, `strategy_versions`, `strategy_model_outputs` | Status: pending → researching → verifying → verified / needs_human_review / failed / budget_exhausted. |
| Prospects | `leads`, `lead_batches`, `lead_signals`, `enrichment_attempts`, `business_datasets`, `business_records` | `lead_batches.updated_at` is the batch's heartbeat: every stage task writes it first (`app/workers/lead_tasks.py` (_stage_may_run)). `lead_batches.summary_json` carries `search_cursor`, where a continuable provider search stopped (`app/services/lead_search_cursor.py`); a writer of `summary_json` must keep that key. No schema change for either. |
| Outreach | `sequences`, `sequence_steps`, `sequence_enrollments`, `messages`, `daily_send_approvals`, `send_approval_pre_auth` | A standing sequence is a `sequences` row with `auto_enroll` on: the switch, the stored lawful-basis confirmation, `auto_enroll_ends_at` and the last run's outcome are columns added by migration `0120_sequence_auto_enroll` (`docs/features/standing-sequence.md`). At most one per strategy, checked in `app/services/standing_enrollment.py` (check_switch_on), not by a constraint. Custom SMTP mailboxes are `custom_smtp_accounts`: migration `0122_smtp_account_removal` adds `removed_at` and `removed_by_user_id` and makes `smtp_password_ciphertext` nullable; a removed row keeps its id, because history names a mailbox as `messages.sender_ref = "smtp:<id>"`, and has no password (`app/services/custom_smtp_service.py` (remove_account)). |
| Call sheet | `call_sheet_runs`, `call_sheet_items` | Migration `0126_call_sheet`; both `owner_id → users.id ON DELETE CASCADE`. Unique `(owner_id, run_date)` on runs is the daily job's only lock; unique `(owner_id, lead_id)` on items is "each lead once". Neither stores a phone, an address or a name (`docs/features/daily-call-sheet.md`). |
| Compliance | `suppression_list`, `consent_events`, `whatsapp_optins`, `linkedin_consents`, `compliance_rules`, `compliance_audit_log` | Guard tests sealed in `evals/compliance_testset.yaml`. |
| Learning | `outcomes`, `playbook_scores`, `attribution_entries`, `subject_line_patterns` | F-DB-01: `playbook_scores` owner column history in FINDINGS_REGISTER. |
| Money | `billing_subscriptions`, `billing_holds`, `campaign_costs`, `api_usage`, `spend_caps`, `credit_transaction_log` | Per-plan daily AI cap (DECISIONS P0-5-CAPS). `billing_holds`: an administrator stopped charging one account while it keeps working (docs/features/billing-hold.md); one live row per account, owner FK CASCADE because the durable record is the audit event. |
| Audit | `security_audit_events`, `activity_audit_events`, `account_security_events`, `processed_webhooks` | MCP writes audited as `action="mcp.<tool>"`. |
| Help AI | `help_chunks` (pgvector halfvec + HNSW), `chat_sessions`, `support_tickets` | Migration 0094. |

## 7. External integrations

| Provider | Adapter | Direction | Auth to us | Kill switch / mode |
|---|---|---|---|---|
| Anthropic | `app/services/anthropic_client.py` | out | API key | `AI_MODE` (tests: FakeClaude, no network) |
| OpenAI | `app/integrations/openai_client.py` | out | system credential (Admin > Integrations), not env | consensus second opinion (T02); failures never stop a strategy |
| Voyage AI | `app/services/embeddings_client.py` | out | API key | `EMBEDDINGS_MODE` |
| Apollo, Hunter | `app/integrations/apollo.py`, `hunter.py` | out | API key | per-strategy budget |
| Gmail / SMTP / Resend | `app/integrations/gmail.py`, `app/services/custom_smtp_service.py`, `email_sender.py` | out | OAuth / creds | `EMAIL_PROVIDER` (`console`, `memory`, `resend`, `smtp`) |
| WhatsApp Cloud | `app/integrations/whatsapp.py`, `app/api/webhooks_whatsapp.py` | both | `X-Hub-Signature-256` | opt-in + 24 h window enforced in adapter |
| Calendly | `app/integrations/calendly.py`, `app/api/webhooks.py` | in | `Calendly-Webhook-Signature`, timestamp tolerance | |
| Stripe | `app/integrations/stripe_billing.py`, `app/api/billing.py` | both | `Stripe-Signature` | |
| HubSpot, Salesforce | `app/integrations/hubspot.py`, `salesforce.py` | both | relay HMAC | |
| Vapi, ElevenLabs | `app/api/calls.py` | in | HMAC / static secret | AI concealment blocked (`AI_CONCEALMENT`) |
| Recall | `app/api/recording.py` | in | Svix signature; closed with no secret | |
| Google Calendar / Meet, Zoom | `app/integrations/google_meet.py`, `zoom.py` | out | OAuth | |
| Firebase (FCM) | `app/services/notifications.py` | out | service account | |
| LinkedIn | `app/services/linkedin_tasks.py` (L0 assisted tasks), L3 consent import | none automated | — | Unipile and scraper removed (gap register GAP-LI-01) |

## 8. Trust boundaries

1. **Internet → API.** Every operation not behind `get_current_user` is listed in
   `API_CONTRACTS.md` §8 (generated). 11 are signature-verified webhooks, 12 carry a
   capability token, 5 are OAuth endpoints, 26 are public.
2. **User → another user's rows.** Tenant isolation is by owner filter in services, not
   by the database. Cross-tenant bugs have shipped from ad-hoc lookups
   (`app/services/notifications.py:326` (owner_of_strategy) names both incidents; CLAUDE.md).
3. **Untrusted text → LLM prompts.** Lead data, replies, web pages and tool results are
   wrapped by `app/services/prompt_safety.py` and `app/mcp/untrusted.py` (F-AI-02, F-AI-06).
4. **API key → admin.** `require_admin` refuses `request.state.auth_via == "api_key"`.
5. **Connector → account.** MCP tokens act on the signed-in user's own data only
   (DECISIONS CONN-WORKSPACE); write tools need scopes and step-up.
6. **Outbound fetches.** `app/services/safe_fetch.py` is the SSRF boundary for
   user-supplied URLs.
7. **Password → session.** For an account with 2-step verification on, a correct password
   yields only a challenge; `POST /auth/login/2fa` creates the session and
   `auth_sessions.rotate` renews only a sign-in that passed it, or the one sign-in that
   switched 2-step on -- every other sign-in is ended at that moment
   (`app/services/two_step.py`). API keys and connector sessions are separate credentials
   and do not cross this boundary; creating either needs a fresh code, as do adding a 2-step
   method, inviting a workspace member, changing a role and changing the password
   (`docs/features/two-step-verification.md`). **Not behind a code:** webhook targets, share
   links, sending mailboxes, device registration, send pre-authorisation, data export and
   account deletion (GAP-SEC-06). A suspended account is refused at `POST /auth/login` once
   the password is right, with the 403 that `/auth/refresh` gives (`app/api/auth.py` (login)
   calls `auth_sessions._live_user`).
8. **Process → logs.** The account-email gateway logs a keyed reference to the recipient,
   never the address, subject or body (`app/services/email_sender.py` (recipient_ref)); the
   `console` transport, which prints the whole message, is refused when `APP_ENV` is
   production (`app/core/production_guard.py`). `tests/test_no_mail_in_logs.py` fails on any
   logger call in `app/` whose arguments are named like an address, subject, body, name or
   phone. Exception text and tracebacks are cleaned for every
   log line, not per call site: importing `app/core/logging.py` installs a log-record factory
   (RedactedLogRecord) and wraps structlog's last processor, replacing anything shaped like
   an email address with `[email]` (`docs/features/log-redaction.md`,
   `tests/test_log_redaction.py`). `configure_logging` is not called at start-up; structlog
   uses its default console renderer. Not covered: phone numbers, names and bodies;
   `print()` and uncaught tracebacks in the API process; the hosting platform's own request
   log; stored `task_errors` rows (GAP-SEC-01).
9. **Encryption key → ciphertext that has left the system.** Rotation re-encrypts every
   column in `app/core/crypto.py` (ENCRYPTED_COLUMNS), read with `ENCRYPTION_KEY` then
   `ENCRYPTION_KEY_PREVIOUS`. Tokens inside links that were delivered (unsubscribe, WhatsApp
   opt-in, video page, OAuth state) cannot be re-encrypted, so they are link tokens: minted
   under `LINK_TOKEN_KEY` when it is set, else `ENCRYPTION_KEY`, and verified under
   `LINK_TOKEN_KEY`, `ENCRYPTION_KEY`, `ENCRYPTION_KEY_PREVIOUS` and every key in
   `LINK_TOKEN_KEYS_RETIRED` (`app/core/crypto.py` (_link_verify_fernets)); OAuth state is
   the exception and is never accepted under a retired key (`allow_retired=False`). After a rotation
   the old key is moved to `LINK_TOKEN_KEYS_RETIRED`, never deleted; a deleted one cannot be
   detected at start-up (`SECURITY.md`, `docs/features/key-rotation.md`, GAP-SEC-04). All
   four settings must hold the same values on the API and the worker, which nothing checks
   (GAP-SEC-09). The open pixel and tracked links are a separate HMAC under `SECRET_KEY`
   with no previous-key list (`app/services/open_tracking.py` (_key), GAP-SEC-08).

## 9. Failure modes

| Failure | Detection | Effect | Mitigation today |
|---|---|---|---|
| Worker OOM-killed at its 512 MiB limit | Render `server_failed` events with `oomKilled.memoryLimit: 512Mi`; `/health` → `degraded`, `celery: no heartbeat key found` | Every beat job (sends, follow-ups, reply polling, sourcing) is interrupted partway and restarts; nothing errors | **Measured 2026-11-17 (GAP-LV-07): this, not sleeping, was the live fault** — 11 kills in 20 h at 508.0/512.0 MiB, on the free tier at the time. Mitigated by moving beat to the API container, `worker_max_memory_per_child`, and a 50-lead sourcing batch; both services then moved off free to Starter (GAP-OPS-02, closed 2026-11-22), which carries the same 512 MiB limit. Headroom still thin; BASELINE §6 option B2 (Standard, 2 GB) if `oomKilled` returns |
| (historical) Free Render worker sleeps after ~15 min with no inbound request | `/health` → `degraded`, `celery: no heartbeat key found` | Sends, follow-ups and reply handling stop silently | **No longer reachable: both services are on Starter, not free, since GAP-OPS-02 closed 2026-11-22** (`render.yaml:75,197` `plan: starter`). Render documents spin-down only for the free instance type and states upgrading removes it (`render.yaml` comment, line ~34); DECISIONS D2 was separately addressed at $0 by the OOM fix above (M-38), which was never this failure mode |
| Redis down | `/health` redis check | Rate limiter **fails open** (`app/core/rate_limiting.py:166`); Celery stalls | none beyond health status |
| Anthropic key invalid / wrong model id | 401 in logs; health probe does not see a wrong model (F-AI-04 OPEN) | Pipeline and Help AI fail | `HELPAI-KEY` replaced 2026-10-18 |
| Provider 5xx | `app/core/circuit_breaker.py`, tenacity retries | Step retried, then task error row | circuit breaker thresholds in env |
| Bounce spike | `BOUNCE_RATE_PAUSE_THRESHOLD` | Campaign → `paused_bounce_rate` | automatic pause |
| AI spend overrun | spend guard | `monthly_spend_cap_reached` / per-plan daily cap | `app/services/spend_guard.py` |
| Standing-sequence sweep overlaps another enrolment run (beat entry `standing-enrollment-sweep`, hourly; the finalize hook and Run Pipeline call the same service) | the later run returns `run_in_progress`; `standing_enrollment_sweep_complete` log line carries `in_progress` and `failed` counts | none: the run holding the lock does the work, the next hourly sweep picks up the rest | PostgreSQL advisory lock per strategy on its own connection (`app/services/standing_enrollment.py` `_run_lock`); unique `(sequence_id, lead_id)` as backstop; `standing_run_started` / `standing_run_finished` audit rows show a run that died in between |
| Daily lead search has no criteria on record for a strategy (beat entry `auto-lead-discovery`, task `leadpilot.leads.auto_discover`) | worker log `auto_discover_leads no_icp strategy=<id>`; the task's return gains `no_icp: N` only when N > 0 | that strategy gets no new leads from the daily job; nobody is notified | `app/workers/lead_tasks.py` (start_discovery_batch) raises `NoSearchCriteria` rather than start an unfiltered provider search; pressing Find leads once, or Autopilot's cached criteria, puts criteria on record (`app/services/pipeline_run.py` (known_icp)) |
| No sending account for a due email (no active custom SMTP mailbox and no Gmail) | `messages.error` starts `no sending account: `; send task returns `deferred_no_sender`; readiness reason `smtp_mailboxes_inactive` or `gmail_not_connected` from `app/services/send_diagnostics.py` | the message stays `scheduled` and is retried after `NO_SENDER_RETRY` (one hour); nothing is rendered or failed | `app/workers/outreach_tasks.py` (_defer_no_sender); a person connects or re-enables a mailbox (`docs/features/inactive-mailboxes.md`). Nothing re-enables one automatically (M-71) |
| Onboarding email not sent at verification (broker down when `GET /auth/verify` queued it, worker down, or the task's 3 retries used up) (beat entry `onboarding-email-catch-up`, hourly, queue `notifications`) | `users.onboarding_email_sent_at` stays NULL; worker log `onboarding_email_catch_up_complete candidates=N sent=N failed=N more=…` and `onboarding_email_catch_up_failed user_id=<id>` (ids only) | the new customer has the verification email and nothing after it | `app/services/onboarding_email.py` (catch_up) sends it through the same once-only claim, to accounts verified in the last 7 days, at most `CATCH_UP_LIMIT` per run. **Not covered:** an account verified more than 7 days ago with a NULL marker is never swept (deliberate: no backfill ran, so that is every older account) — an admin sends it from Admin > Users (`docs/features/onboarding-email.md`) |
| Mailbox-plan, product-update or feedback email not sent (broker or worker down) (beat entry `product-mail-sweep`, hourly, queue `notifications`) | worker log `mailbox_plan_notified`, `product_updates_delivered`, `feedback_email_run` with counts | the email arrives late | `app/workers/notification_tasks.py` (product_mail_sweep) sends it through the same once-only claims: plan emails for 7 days, updates for 14, feedback until day 45 |
| A lead search stops without reaching a terminal stage (worker killed mid-task, M-38) | Run Pipeline answers `sourcing: in_flight` with `sourcing_stalled_since` and `sourcing_action: "clear_stalled"`; Find leads answers 409 `lead_search_in_flight`; Doctor finding `lead_search_stuck` | the daily job and Run Pipeline start no new search for that strategy while the batch is listed (`app/workers/lead_tasks.py` (batch_in_flight)) | every stage task begins with a heartbeat `UPDATE` on `lead_batches.updated_at` (`app/workers/lead_tasks.py` (_stage_may_run)), so a batch silent for longer than `pipeline_run.stalled_after()` (twice the task hard limit) reads as stalled; the owner clears it with `POST /strategies/{strategy_id}/leads/search/clear-stalled` (preview first), which marks it `FAILED`; a stage task delivered after the clear is refused by the same `UPDATE` and returns `{"skipped": "cleared"}`. **Not covered:** a stage waiting in the queue behind a stopped worker also reads as stalled, and nothing clears a batch on a timer (`docs/features/stuck-lead-search.md`) |
| Daily Apollo search returns people the strategy already has | source stage result carries `search_start`, `search_next`, `search_exhausted` | before 2026-12-04 the daily job re-read page 1 and added almost nothing (GAP-LV-21) | the search continues from `summary_json["search_cursor"]` of the newest earlier batch with the same provider and criteria (`app/services/lead_search_cursor.py` (start)); an exhausted list restarts at the first record |
| Daily call sheet runs twice on one date, or its mail is refused (beat entry `daily-call-sheet`, started hourly, sends only in the hour that is `CALL_SHEET_HOUR_LOCAL` in `CALL_SHEET_TIMEZONE`, queue `default`; off unless `CALL_SHEET_ENABLED`) | a second run returns `already_run`; a `call_sheet_runs` row at `failed` (every recipient refused, or an error before sending: `call_sheet_run_failed`) or left at `claimed` (worker killed mid-run), which the next date's run marks `failed` and logs as `call_sheet_run_interrupted`; a task time-out while sending is stored and raised again (`call_sheet_run_out_of_time`); log lines carry counts, a run id and an error class only | a second run sends nothing; a start that arrives after the due hour sends nothing that date and logs nothing; a `failed` or `claimed` date is not tried again that date; after a `failed` run no lead is marked as listed, so the next date lists them; after a crash between sending and the item write the same leads are mailed again the next date | the run row is committed before the first send (`app/services/call_sheet.py` (send_daily)); the only report of a `failed` or killed run is an error log line, and nothing pages anyone |
| Automatic dialler sweep overlaps another, is killed mid-dial, loses the provider's answer, or meets a provider that is down (beat entry `auto-dialler-sweep`, every sweep burst at offset 3, queue `outreach`; returns `{"skipped": "disabled"}` after one settings read unless `auto_dialler_enabled`) | an `auto_dial_claims` row left at `claimed` (worker killed between the claim and the provider's answer), at `unknown` (a request left and no usable answer came back, a 5xx included: `auto_dialler_outcome_unknown`) or at `refused` (the provider answered a 4xx about that request: `auto_dialler_dial_failed`); `auto_dialler_circuit_open` after 3 not-placed dials in a row; the sweep's return and `scripts/auto_dialler.py` (dry run) name what blocks each account; log lines carry ids, counts and an exception's type only | a lead at `claimed`, `unknown` or `refused` is never dialled again by the dialler and nothing clears it; a failure from before any request left (connection refused, script not written) releases the claim and the daily slot and costs the lead nothing; an open circuit (3 not-placed dials in a row, the provider rejecting the account: 401, 402, 403, 429, or 5 refused requests in a row with no call placed, whose leads are given back) stops the account for 2 hours, then one probe; an account with no Vapi client dials nothing (`no_capped_provider`: an automatic call uses Vapi alone and never fails over); an account with no monthly budget set, or with the month's or the day's share used (a call the provider has not ended is held at its 15-minute limit), dials nothing | the claim is committed before the provider is asked and the unique `lead_id` arbitrates two overlapping beats (`app/services/auto_dialler.py` (_claim)); every dial goes through `app/services/call_gate.py` (place); spend is an ESTIMATE from stored durations, not the provider's invoice (`docs/features/auto-dialler.md`) |
| Lead website reader cannot read a site, or a run is cut short (beat entry `lead-website-reader`, hourly, queue `default`; off unless `website_reader_enabled`) | the lead's `enrichment_json["website"].status` (`fetch_failed`, `robots_disallowed`, `redirected_offsite`, ...) with a fixed reason code; the run's `lead_website_run_complete` log line carries counts and `stopped_early`; `lead_website_settle_failed` carries a lead id and an error class only | that lead has no website facts and is not tried again until `website_reader_refresh_days` pass; nothing else changes, because no score, prompt or send reads the record | one lead is settled and committed before the next and no lead is started after 150 s (`app/workers/website_tasks.py` (read_websites_impl)); every fetch goes through `safe_fetch`; robots.txt that cannot be read is treated as a refusal (`docs/features/lead-website-reader.md`); nothing alarms on a run of failures |
| Monthly lead target is not being reached (beat entry `lead-target-top-up`, hourly, queue `pipeline`; off unless `lead_target_enabled`, and only for active strategies with `strategies.monthly_lead_target` set, migration `0127_strategy_lead_target`) | the task's return in the worker log (`started`, `skipped`, and `no_icp` / `target_met` / `publish_failed` only when they happened; `{'enabled': False}` while the switch is off); `GET /strategies/{id}/lead-target` gives the counts and a plain `reason` | fewer leads than the target that month; nothing is caught up in one burst, and no send path is involved | every refusal is the daily job's own (`app/workers/lead_tasks.py` (_discover_for)): a batch in flight, no criteria, the strategy row lock, the plan's lead room, `spend_guard.batch_scope`; a day's searches are bounded (`app/services/lead_target.py` (EXTRA_BATCHES_PER_DAY)); nothing alarms when a month ends short (`docs/features/monthly-lead-target.md`) |
| A Run Pipeline v2 report is not sent, or is sent late (beat entries `run-weekly-digest` 12:02 UTC, `send-health-report` 12:03 UTC, `strategy-audit-panel` 12:32 UTC, each daily, queue `default`; each off unless its own switch is on: `run_weekly_digest_enabled`, `send_health_enabled`, `audit_panel_enabled`) | the task's return in the worker log (`{'status': 'disabled'}` while its switch is off; otherwise counts such as `reported`, `mailed`, `mail_failed`, `no_recipient`, `errors`); log lines `weekly_run_digest_failed`, `send_health_report_failed`, `strategy_audit_failed`, `run_report_mail_failed` carry a strategy id and an error class only | a manager or owner misses one report; no send is held, moved or released by any of the three; the audit may pause a campaign by itself and does nothing else | each strategy's slot is a `pipeline_claims` row taken before the report is built (`app/workers/run_report_tasks.py` (send_health_impl)), so a second sweep or two beats in a deploy overlap cannot mail twice; a failed health or weekly mail gives the slot back for the next daily sweep; a failed audit mail keeps it, so that audit's report is lost and the next is three days later; nothing alarms on a run of failures (`docs/features/run-pipeline-v2-send-health.md`, `docs/features/run-pipeline-v2-audit-panel.md`, `docs/features/run-pipeline-v2-run-notice.md`) |
| An email is tagged by the spam gate, or the weekly reply-pattern reading does not run (beat entry `reply-patterns-weekly`, Monday 05:20 UTC, queue `learning`) | send task returns `held_spam_gate`, audit decision `held_spam_gate`; for the reading, no `reply_patterns_run` log line and an old date on the Analytics panel | the email waits in the review queue with its reasons; a learned pattern lapses 21 days after the last run | edit the email in the queue; switches `spam_gate_enabled` and `reply_patterns_enabled` (`docs/features/spam-gate.md`, `docs/features/reply-patterns.md`) |
| Second Alembic head | `quick_gate.sh` migrations step, `verify-backend-postgres` | deploy breaks at boot | gate |
| Dependency drift image vs CI | `tests/test_dependency_pins.py` | image fails at import (structlog, psycopg incidents) | pins mirrored in `pyproject.toml` and `requirements.txt` |

## 10. Known architectural debt

| ID | Debt | Evidence | Next step |
|---|---|---|---|
| AD-1 | Error envelope has three shapes; 559 of 584 `HTTPException` raises carry free text (measured 2026-11-30) | `ERRORS.md` §1 | Register `validation_exception_handler`; migrate to coded details |
| AD-2 | OpenAPI declares no security scheme; `/docs` and `/openapi.json` are public in every env | `app/main.py` (docs_url, openapi_url) | Gate docs behind `APP_ENV`, add `HTTPBearer` to schema |
| AD-3 | Worker runs on a Starter 512 MiB web service (moved off free 2026-11-22, GAP-OPS-02; same memory limit) with thin headroom; beat was split into the API container to fit (GAP-LV-07) | BASELINE §6, `tests/test_worker_topology.py` | D2 decision; Standard (2 GB) is BASELINE §6 option B2 |
| AD-4 | Python 3.11 in image, 3.12 in CI | `Dockerfile:14`, `eval-gate.yml` | Pin one version |
| AD-5 | `docs/architecture.md`, `docs/api-reference.md`, `docs/api/endpoints.md` drift from code | §header, `API_CONTRACTS.md` | Regenerate or retire (`.claude/skills/doc-sync`) |
| AD-6 | Rate limiter is a fixed window documented as sliding | `app/core/rate_limiting.py:2,45-57` | Correct the docstring or the algorithm |
| AD-7 | Repo root carries runtime artifacts (`dump.rdb`, `celerybeat-schedule.*`) | `git ls-files` | Untrack (needs founder OK; see STATUS.md) |
