# API_CONTRACTS.md — Vectorae HTTP API

Owner: co-founders (DECISIONS FOUNDERS). Policy sections are hand-written; §8 is generated
by `python3 scripts/agent/api_inventory.py` and checked by `tests/test_agent_config.py`.
Last verified: 2026-11-30 against `5219350e`. §5 (two rate-limit rows), §7 (connector scope
changes) and §8 re-verified 2026-12-03 against branch commit `54df2bba`. §3 (2-step verification,
suspended accounts), §5 (the 2-step, clear-stalled and role-change scopes), §7 (behaviour changes)
and §8 re-verified 2026-12-04 against branch commit `5c4b637` (not yet on `master`). §3 (the
sign-in routes' caller rule) and the two §7 rows for `/auth/sessions` and
`/admin/rotate-encryption-key` re-verified 2026-12-04 against branch commit `51f4b96`.

## 1. Source of truth

| Question | Authority |
|---|---|
| Exact request/response schema of an operation | The running app: `GET /openapi.json` (also `/docs`). Locally: `python3 -c "import json,app.main as m; print(json.dumps(m.app.openapi()))"` |
| Which operations exist, and their auth | §8 below and `docs/api/ROUTES.generated.md` (one row per operation) |
| Error bodies and codes | `ERRORS.md` |
| Connector (MCP) tools | `app/mcp/tools/`, `docs/program/DECISIONS.md` CONN-* |

`docs/api-reference.md` and `docs/api/endpoints.md` are older hand-written references and
are **not** authoritative where they disagree with §8.

Contract gaps re-measured 2026-11-30 (reported, not fixed; counts were 628/618/489 on 2026-11-13,
grown by 10 new operations since): the app routes **638** operations, 628 of
them in OpenAPI (still 10 use `include_in_schema=False`: OAuth callbacks, tracking, Stripe/HubSpot/Salesforce
webhooks, `/`). **494 of the 628**
declare an untyped success body (`dict`); the schema declares **no security scheme** on any
operation; `/docs` and `/openapi.json` are served in every environment (`app/main.py` docs_url, openapi_url).

## 2. Base URLs and versioning

| Surface | URL | Evidence |
|---|---|---|
| Production API | `https://api.calendarharvest.com` | DECISIONS CONN-HOST |
| MCP resource | `https://api.calendarharvest.com/mcp`; metadata `/.well-known/oauth-protected-resource/mcp` (RFC 9728) | `app/mcp/server.py:65` (resource_path) |
| Local | `http://localhost:8000` | `docker-compose.yml` |

There is **no version prefix** in paths. The OpenAPI `info.version` is `1.0.0`. Consumers:
the web app and Android app (same repo, deployed together), the Python SDK (`sdk/`,
versioned on PyPI), personal-API-key integrations (Zapier/Make), and the MCP connector.

## 3. Authentication

| Scheme | How to send | Issued by | Notes |
|---|---|---|---|
| Session JWT (HS256) | `Authorization: Bearer <access>` | `POST /auth/login` (`email`, `password` 8–200 chars, `remember_me`); for an account with 2-step verification on, `POST /auth/login/2fa` (see below) | Refresh with `POST /auth/refresh`; revoke with `POST /auth/logout`. Suspended users are refused at `get_current_user`, at `/auth/refresh` and, since 2026-12-04, at `POST /auth/login` itself once the password is right (403 `account suspended`; a wrong password is still the same 401). |
| Personal API key | `X-API-Key: <key>` or `Authorization: Bearer <key>` | `/me/api-keys` (creating one needs `two_step_code` when the account has 2-step verification on: 403 `two_step_required`) | Refused on every admin route (`app/api/deps.py:25-26`), on the account-security routes (`/auth/sessions*`, `/auth/activity`: 403 `security_api_key_refused`) and on `/auth/two-step*` (403 `two_step_api_key_refused`). A key never meets the second step: it is a separate credential. While the account has 2-step verification on, a key is also refused (403 `two_step_api_key_refused`) on `POST /me/api-keys`, `POST /workspaces/current/invitations`, `PATCH /workspaces/current/members/{user_id}` and `POST /auth/change-password`. |
| OAuth 2.1 (connector) | Bearer access token from `/oauth/token` | `/oauth/register` (dynamic client registration), `/oauth/authorize`, `/oauth/token`, `/oauth/revoke`; metadata at `/.well-known/oauth-authorization-server` | Acts on the signed-in user's own data only (CONN-WORKSPACE); write tools need scopes and step-up (`insufficient_scope`). |
| Webhook signature | provider header (see §6) | provider | No user session. |
| Capability token | token in path or query | the app (unsubscribe, opt-in, share, tracking, SSE ticket, booking slug) | Possession is the authorization; tokens must be unguessable and scoped to one object. |

**2-step verification (opt-in per account, `docs/features/two-step-verification.md`).** For an
account that has it on, `POST /auth/login` with the right password answers **200 with no tokens
and no session**: `{"two_factor_required": true, "challenge": "<token>", "methods": ["totp",
"email", "sms"], "preferred": "totp"}` (only the methods that are on). The challenge is a signed
token with its own `typ`; it is refused wherever an access or refresh token is expected and
lives about five minutes. `POST /auth/login/2fa` (`challenge`, `method` = `totp` | `email` |
`sms` | `recovery`, `code`) then answers exactly what `/auth/login` answers for an account
without it, cookie or body transport included. `POST /auth/login/2fa/send` (`challenge`,
`method` = `email` | `sms`) sends a code. A wrong password is the same 401 for every account.
An account without 2-step verification is answered as before, byte for byte. Refusals on these
two routes are 400 / 409 / 429 / 502 with `detail.error` = `two_step_*` (ERRORS.md §3), never
401 -- except a suspended account's plain 403 `account suspended`. Approving a connector
(`POST /oauth/requests/{id}/decision`), inviting a workspace member
(`POST /workspaces/current/invitations`), changing a member's role
(`PATCH /workspaces/current/members/{user_id}`), changing the password
(`POST /auth/change-password`) and the admin 2-step reset
(`POST /admin/users/{id}/two-step/reset`, the administrator's own code) take the same optional
`two_step_code` / `two_step_method` as API-key creation.

**Enrolment contract.** Only the **first** method is switched on with the password alone.
Once any method is on, `POST /auth/two-step/{totp,email,sms}/start` and
`PUT /auth/two-step/preferred` also need `two_step_code` (a current code from a method that
is on, or a recovery code): 403 `two_step_required` without it. Switching the first method on
**ends every other sign-in of the account** (web, mobile and connector sessions; API keys are
not revoked), so the start and confirm calls must say which sign-in they come from -- the
refresh cookie beside `X-Auth-Transport: cookie`, or `refresh_token` in the body -- and
answer 409 `two_step_session_unknown` when they do not. The confirm answer of a first
enrolment carries `recovery_codes` (once) and `other_sign_ins_ended`.

**Ending a sign-in needs a live caller.** `DELETE /auth/sessions/{family_id}` and
`POST /auth/sessions/revoke-others` each take an optional JSON body `{"refresh_token": "…"}`
(`RefreshIn | None` in `app/api/account_security.py` (revoke_session)). The sign-in the
request comes from is read from that field, else from the refresh cookie beside
`X-Auth-Transport: cookie`, and it must be one of the caller's own web or app sign-ins that
is still live (`app/services/account_security.py` (live_sign_in)); otherwise the answer is
409 `current_session_unknown` and nothing is ended. A valid access token alone is not
enough: an ended sign-in keeps one until it expires. The DELETE still answers 404
`session_not_found` for a family that is not the caller's and 200 `already_ended` for one
that is already over, both decided before the caller check
(`app/services/account_security.py` (end_sign_in)).

Authorization levels detected per operation: `user`, `admin` (`require_admin`),
`admin+viewer` (`require_growth_viewer`: admin **and** on `GROWTH_DASHBOARD_VIEWERS`).
In a workspace, the principal is the workspace owner; admin rights belong to the actor
who signed in (`request.state.actor`).

## 4. Conventions every operation follows

1. JSON in, JSON out, UTF-8. Uploads use `multipart/form-data` (`python-multipart`).
2. Every response carries `X-Request-ID` (echoed if the client sent one). Quote it in bug reports.
3. A resource owned by another account returns **404**, never 403 (ERRORS.md §5).
4. Error bodies follow `ERRORS.md` §1; branch on `error` / `detail.error` codes, never on text.
5. Lists that report a total set `X-Total-Count` (exposed by CORS, `app/main.py` (expose_headers)).
6. Timestamps are ISO 8601 UTC. IDs are UUIDs unless the path says otherwise.
7. Compliance refusals are final for that request: 422 + `compliance_code` (ERRORS.md §4).

## 5. Rate limits

Fixed window per identity (`app/core/rate_limiting.py`), default window 3600 s, limits
from `app/config.py` (overridable by env). Exceeded → 429, `Retry-After`,
`detail.error = rate_limit_exceeded`. If Redis errors, limits are **not enforced** (ERRORS.md ERR-D5).

| Setting (default/window) | Identity | Scopes using it |
|---|---|---|
| `RATE_LIMIT_STRATEGIES` 2 | user | `strategies` (create strategy) |
| `RATE_LIMIT_LEADS_SOURCE` 5 | user; user + strategy for `pipeline_run` | `leads_source`, `customers_import`, `pipeline_run` (`POST /strategies/{id}/run-outbound` and the `run_outbound` connector tools, one bucket per strategy) |
| `RATE_LIMIT_AI_ACTION` 60 | user | rescoring, deliverability checks, roleplay, webhook test/register, workspace invite/accept, API key create, email-network scan/import, send-time recompute, `account_security_revoke` (`DELETE /auth/sessions/{family_id}`, `POST /auth/sessions/revoke-others`), `lead_search_clear` (`POST /strategies/{strategy_id}/leads/search/clear-stalled` when it applies; the Doctor's `lead_search_stuck` fix on apply only), `workspace_role` (`PATCH /workspaces/current/members/{user_id}`) |
| `RATE_LIMIT_AGENT_RUN` 120 | user | `agent_run` |
| `RATE_LIMIT_CRM_WRITE` 600 | user | CRM writes, consent withdraw, send approval / review decisions, `smtp_account_test` (`POST /smtp-accounts/{id}/test`), `lead_search_clear_preview` (the dry run of the clear-stalled route, its own bucket so previews cannot use up the apply's slots: `app/services/lead_search_recovery.py` (rate_bucket)) |
| `RATE_LIMIT_MAILBOX_PLAN` 20 | user | `PUT /mailbox-plan`: every change emails the owner and the administrators |
| `RATE_LIMIT_CALENDAR_WRITE` 300 | user | `calendar_write` |
| `RATE_LIMIT_AUTH` 10 | account / IP; the target account for the two admin email scopes; the administrator for `admin_two_step_reset` | password confirm, auth endpoints (window 900 s), `admin_onboarding_email` (`POST /admin/users/{user_id}/onboarding-email`), `admin_verification_email` (`POST /admin/users/{user_id}/verification-email`), `two_step_login` (`POST /auth/login/2fa`, per IP), `two_step_enrol` and `two_step_change` (the `/auth/two-step/*` start, confirm and change routes, per person), `admin_two_step_reset` (`POST /admin/users/{id}/two-step/reset`). The 2-step locks and send caps themselves are database rows and hold when Redis is down (`docs/features/two-step-verification.md`, "Code rules") |
| `RATE_LIMIT_OTP_SEND` 5, `RATE_LIMIT_OTP_VERIFY` 10 | user / phone; IP for a sign-in code | phone OTP; `two_step_send` (`POST /auth/login/2fa/send` per IP; `POST /auth/two-step/code/send` and the email / SMS enrolment starts per person) |
| `RATE_LIMIT_OAUTH` 600 | IP | `oauth_register`, `oauth_authorize` |
| `RATE_LIMIT_PUBLIC_SHARE` 120 | IP | `public_roi`, `audit_verify` |
| `RATE_LIMIT_PUBLIC_STATUS` 600 | IP | `public_status` |
| `RATE_LIMIT_OPEN_PIXEL` 30 | token | `open_pixel`, `click_redirect` |
| `RATE_LIMIT_SUPPORT_CHAT` 20 | user | support chat messages per day |
| `RATE_LIMIT_GET` 300 / 60 s | user | `account_security_read` (`GET /auth/sessions`, `GET /auth/activity`), `two_step_read` (`GET /auth/two-step`), `analytics_overview` (`GET /analytics/overview`), `analytics_sending_now` (`GET /analytics/sending-now`) |
| `RATE_LIMIT_PUBLIC_BOOKING` 30, `RATE_LIMIT_PUBLIC_VIDEO` 120, `RATE_LIMIT_PLAYBOOK_RECOMPUTE` 3, `RATE_LIMIT_WA_TEMPLATES` 20 | see `app/config.py` | — |

AI spend is limited separately (per-plan daily cap, monthly cap → `monthly_spend_cap_reached`).

## 6. Webhooks and idempotency

There is **no `Idempotency-Key` support** on client-facing POSTs. Clients must not retry a
non-GET request automatically unless ERRORS.md marks its error code retryable.

| Inbound endpoint | Verification | Idempotency |
|---|---|---|
| `POST /webhooks/whatsapp` (+ `GET` handshake) | `X-Hub-Signature-256` HMAC-SHA256 of raw body; `hub.verify_token` | insert-first into `processed_webhooks` |
| `POST /webhooks/calendly` | `Calendly-Webhook-Signature` + timestamp tolerance | insert-first (same pattern) |
| `POST /webhooks/stripe` | `Stripe-Signature` (`stripe_billing.verify_webhook`) | see `app/api/billing.py` |
| `POST /webhooks/hubspot`, `/webhooks/salesforce` | relay HMAC with timestamp (`verify_relay_signature`) | see `app/api/crm_integrations.py` |
| `POST /webhooks/vapi`, `/webhooks/vapi/inbound`, `/webhooks/elevenlabs` | HMAC / static secret (`app/api/calls.py:238-253`) | see handler |
| `POST /webhooks/recall` | Svix signature; **closed** (503) with no secret | see handler |
| `POST /meetings/{meeting_id}/transcript` | HMAC with `MEETING_RECORDING_WEBHOOK_SECRET`; 503 when unset | append-only chunks |

Rules: verify the signature over the **raw** body before parsing; compare with
`hmac.compare_digest`; a missing secret closes the endpoint (503), never opens it.

## 7. Change policy

| Change | Class | Required |
|---|---|---|
| New operation, new optional request field, new response field | additive | Regenerate §8; tests; spec in `docs/features/` in the same PR (DECISIONS FEATURE-SPECS) |
| New operation reachable without a user session | additive, **security review** | Row appears in §8 (operations without a user session); run `.claude/skills/security-audit` on it |
| Remove/rename an operation, field, or error code; make a field required; change a type or status code; tighten auth | **breaking** | Founder approval in the PR description; update web + Android + SDK in the same PR or ship a deprecation window; SDK major bump if `sdk/` is affected |
| Change an MCP tool's name, args or scope | breaking for connectors | DECISIONS CONN-WRITES row updated |
| Change a webhook's verification | security | Provider docs cited with date; signature test updated |

Deprecation: mark the operation `deprecated=True` in its FastAPI decorator, keep it working
for at least one released SDK version, and record the removal date in `MEMORY.md`.

**Opt-in response shapes.** A change that gives an existing operation a second response shape
only for accounts that switched a feature on is recorded here, because a client written before
it keeps working for every account that did not opt in and breaks for one that did.

| Operation | Since | New shape, and when | Clients updated | Not updated |
|---|---|---|---|---|
| `POST /auth/login` | 2026-12-04 (unmerged branch) | 200 `{two_factor_required, challenge, methods, preferred}` with no tokens, only for an account with 2-step verification on (§3) | web app and the Android (Capacitor) build, which share `frontend/src/lib/api/twoStep.ts` | any SDK, CLI or script that signs in with a password: it must call `POST /auth/login/2fa`, or use an API key |
| `POST /me/api-keys`, `POST /oauth/requests/{id}/decision` | 2026-12-04 (unmerged branch) | 403 `two_step_required` without `two_step_code`, only for an account with 2-step verification on | web app | scripts that create API keys with a session token |
| `POST /workspaces/current/invitations`, `PATCH /workspaces/current/members/{user_id}`, `POST /auth/change-password` | 2026-12-04 (unmerged branch) | the same 403 `two_step_required` without `two_step_code`, only when the person doing it has 2-step verification on; 403 `two_step_api_key_refused` for an API key in that case | web app (Team page, Profile page) | scripts that invite members or change a password with a session token |
| `POST /auth/login` | 2026-12-04 (unmerged branch) | 403 `account suspended` for a suspended account with the right password (it used to answer 200 with tokens that every other route then refused) | web app, which shows a sentence | any client that treated a 200 from login as "the account is usable" |
| `POST /auth/two-step/{method}/start`, `…/confirm`, `PUT /auth/two-step/preferred` | 2026-12-04 (unmerged branch, never released in the earlier shape) | see "Enrolment contract" (§3): a factor to add or change once 2-step is on; `refresh_token` in the body for a client without the cookie; 409 `two_step_session_unknown` | web app and the Android build | none known: these routes have no other client |
| `GET /auth/activity` | 2026-12-04 (unmerged branch) | each item gains `actor` (`you` / `member` / `admin` / `system`); additive | web app | none needed |
| `DELETE /auth/sessions/{family_id}`, `POST /auth/sessions/revoke-others` | 2026-12-04 (unmerged branch, `51f4b96`; neither route is on `master`) | optional body `{refresh_token}` on the DELETE; 409 `current_session_unknown` on both unless the request names a live sign-in of the caller (§3) | web app (cookie) and the Android build, which sends `refresh_token` in the body of both (`frontend/src/lib/api/accountSecurity.ts` (revokeSignIn)) | a script that ends a sign-in with an access token alone: it must send its refresh token in the body |

**Behaviour changes on existing operations (2026-12-04, unmerged branch `claude/kind-darwin-kcax4y`).**
Each is a change of the "breaking" or "tighten" class in the table above for a client written
before it. **Founder approval is not recorded in any PR description yet**; the SDK was not
changed and has had no major bump.

| Operation | Before | Now | Clients updated | Not updated |
|---|---|---|---|---|
| `DELETE /smtp-accounts/{account_id}` | set `is_active = false`; the encrypted password stayed and the mailbox could be switched back on | erases `smtp_password_ciphertext`, sets `removed_at` / `removed_by_user_id`; the mailbox is no longer listed by `GET /smtp-accounts` (with or without `include_inactive`), and `PATCH` and `POST …/test` on it answer 409 `smtp_account_removed`. Still 204, and 204 again when repeated (`app/services/custom_smtp_service.py` (remove_account)) | web card; connector tools `delete_smtp_account`, `update_smtp_account_status`, `test_smtp_account`, `list_smtp_accounts` (both `tools.md` copies) | any script that used DELETE as a pause; the DECISIONS CONN-WRITES row for `delete_smtp_account` (founder record) |
| `PUT /onboarding/identity` | identity answers only | `postal_address` and `timezone` are **required**: 422 with one sentence when either is missing or refused, and nothing is stored (`app/api/onboarding.py` (IdentityIn) keeps both optional in the schema so the refusal is a sentence, not a field list) | web onboarding form | any client that completes onboarding through the API: it must send both |
| `PATCH /auth/me` | a body without `full_name` cleared the name | partial update: only keys sent are written; accepts `postal_address` and `timezone` (`docs/features/account-address-timezone.md`) | web profile page | none known |
| `POST /auth/login` | a suspended account with the right password got 200 and tokens, which every other route then refused | 403 `account suspended` once the password is right; a wrong password is still the same 401 (`app/api/auth.py` (login), security review M2). `tests/test_account_suspension.py` changed its expectation for this requirement: its login test now expects the 403 where it expected a 200 followed by a refused request (R-G2: the requirement changed, the test was not weakened) | web app, which shows a sentence | any client that treated a 200 from login as "the account is usable" |
| `POST /strategies/{strategy_id}/leads/source` and the `source_dataset_leads` connector tool | always started a batch | 409 `lead_search_in_flight` (`detail={error,message,batch_id,action,stalled_since}`) while a lead batch of the strategy is in flight; nothing is created, metered or forecast (`app/services/pipeline_run.py` (refuse_if_search_running)) | web app shows `message` | scripts that call Find leads in a loop |
| `POST /strategies/{strategy_id}/leads/source` | accepted `source` (`"provider"` / `"dataset"` / omitted) and **ignored it**: sourcing has been dataset-only since 2026-12-07, so a caller asking for Apollo got the dataset with no error. An undeclared field was dropped in silence. The empty-match guard ran only for a caller that passed `source="dataset"`, which no shipped client did | `source` **removed**; the body forbids extras, so `source` (or a misspelt `max_leads`) is 422 naming the field. The empty-match guard runs for every caller: criteria the dataset can filter but that match nothing are 409 `DATASET_NO_MATCH` instead of queuing a batch that comes back empty. Owner decision 2026-12-12; `docs/features/source-param-removal.md` | nothing needed: web, Android and the Python SDK all posted `max_leads` / `icp_criteria` only, and the connector tool has no source argument. Dead frontend scaffolding (`wireSource`, `LEAD_SOURCE_OPTIONS`) and the SDK's "Apollo" docstrings were removed in the same PR; **no SDK major bump** — nothing the SDK sends changed | a third-party script that sent `source="provider"`: it was already getting dataset leads, and now gets a 422 rather than silent substitution |
| `GET /auth/me` and the sign-in responses of its shape | — | gain `postal_address`, `timezone`, `default_timezone`, `profile_missing`; additive | web app | none needed |
| `POST /admin/rotate-encryption-key` | no body; always ran, whatever keys were configured, and answered `{rotated, failed, status: "ok"}` (`git show origin/master:app/api/admin.py`) | optional body `{dry_run, two_step_code, two_step_method}`; 409 `rotation_no_previous_key` / `rotation_previous_key_invalid` / `rotation_previous_key_is_current` when there is no usable, different `ENCRYPTION_KEY_PREVIOUS` (the dry run too); 403 `two_step_required` for an administrator with 2-step on and no code; the answer gains `dry_run`, `tables`, `unreadable`, `unreadable_truncated`, `errors`, `next_steps`, and `status` may be `incomplete` (`app/services/key_rotation.py` (run)). New beside it: `GET /admin/encryption-key/preflight`, read-only (`docs/features/key-rotation.md`) | none: `rotateEncryptionKey` in `frontend/src/lib/api/admin.ts` sends no body and no page calls it | an operator script that called the route with no previous key configured and read `status: "ok"` |

**The Python SDK does not handle the 2-step challenge.** `sdk/src/clienthunter/client.py` posts
to `/auth/login` and reads tokens from the answer; for an account with 2-step verification on
it receives the challenge shape and no tokens, and it has no call for `/auth/login/2fa`. Such an
account must use a personal API key with the SDK (GAP-SEC-07). No SDK release carries a fix.

**Deprecated operations.** Removal dates are recorded in `MEMORY.md`; this table is the index.

| Operation | Deprecated | Removal on or after | Why | Gap |
|---|---|---|---|---|
| `GET /integrations/tools/postiq/drafts` | 2026-11-15 | 2026-12-15 (M-12) | Unconditional 501 — never succeeded for any caller; PostIQ has no read API | GAP-RT-02 |

**Connector scope changes.** The policy row above asks for the DECISIONS CONN-WRITES row to be
updated; founders write that file, so a change made in code is indexed here until they do.

| Tool | Changed | From → to | Why | DECISIONS CONN-WRITES |
|---|---|---|---|---|
| `run_outbound_in_workspace` | 2026-12-03 (branch commit `dd6c6ae`, not yet on `master`) | `leadpilot:read` → `leadpilot:write` | It starts paid sourcing, enrols and dispatches (`app/mcp/tools/workspace_operations.py` (run_outbound_in_workspace), `tool_call(scope=scopes.WRITE, ...)`). Before the change it raised for every caller, so no working caller loses access (`docs/features/run-pipeline.md`, `tests/mcp/test_run_outbound_tools.py`) | **not updated — founder action** |

The scope is enforced inside the tool by `app/mcp/context.py` (tool_call). `workspace_operations.WRITE_TOOLS`
is not part of `all_write_tools` in `app/mcp/server.py`, so a read-scoped call to one of that module's three
write tools is refused with a tool error and does not get the step-up scope challenge (GAP-OUT-16).

**Operator-only operations.** Several admin operations have no control in the admin UI and
are reached by an operator with curl, so a zero client-reference count does NOT mean they
are unused (GAP-RT-07). In particular `GET /admin/webhook-deliveries` is cross-tenant with
a `status` filter and is **not** a duplicate of the owner-filtered `GET
/webhooks/outbound/deliveries`; it is the only cross-tenant delivery log an operator has.
Never retire an operation on a static reference count alone — inbound provider webhooks,
recipient compliance links, the OAuth AS endpoints and crawler routes all have zero
in-repo callers by construction (M-65).

## 8. Generated inventory

<!-- BEGIN GENERATED: api-inventory -->
<!-- Generated by scripts/agent/api_inventory.py. Do not edit by hand. -->

**732 operations.** Auth mix: admin 95, admin+viewer 16, oauth 5, public 26, signed 11, token 16, user 563.

### Operations by router module

| Module | Ops | Auth mix | Path prefixes |
|---|---:|---|---|
| `app.api.account` | 2 | user 2 | `/account` |
| `app.api.account_data` | 2 | user 2 | `/me` |
| `app.api.account_security` | 4 | user 4 | `/auth` |
| `app.api.admin` | 46 | admin 44, admin+viewer 2 | `/admin` |
| `app.api.admin_clients` | 5 | admin 5 | `/admin` |
| `app.api.admin_integrations` | 5 | admin 5 | `/admin` |
| `app.api.admin_sales` | 14 | admin+viewer 14 | `/admin` |
| `app.api.agents` | 3 | user 3 | `/agents` |
| `app.api.ai_intelligence` | 10 | user 10 | `/leads` `/strategies` |
| `app.api.analytics` | 8 | user 8 | `/strategies` |
| `app.api.analytics_overview` | 3 | user 3 | `/analytics` |
| `app.api.api_keys` | 3 | user 3 | `/me` |
| `app.api.attribution` | 4 | user 4 | `/attribution` `/leads` |
| `app.api.audit` | 5 | public 2, user 3 | `/audit` |
| `app.api.auth` | 15 | public 7, token 1, user 7 | `/auth` `/me` |
| `app.api.autopilot` | 7 | user 7 | `/autopilot` `/strategies` |
| `app.api.benchmarks` | 1 | user 1 | `/benchmarks` |
| `app.api.billing` | 16 | admin 2, public 1, signed 1, user 12 | `/admin` `/billing` `/webhooks` |
| `app.api.bounce_shield` | 5 | user 5 | `/bounce-shield` `/leads` |
| `app.api.bulk_import` | 4 | user 4 | `/bulk-import` |
| `app.api.business_datasets` | 9 | admin 7, user 2 | `/admin` `/datasets` `/strategies` |
| `app.api.calendar` | 13 | token 3, user 10 | `/calendar` |
| `app.api.calls` | 11 | signed 3, user 8 | `/calls` `/leads` `/strategies` `/webhooks` |
| `app.api.champions` | 7 | user 7 | `/champions` `/leads` |
| `app.api.claims` | 2 | user 2 | `/claim-checks` `/leads` |
| `app.api.client_workspaces` | 9 | user 9 | `/clients` `/strategies` |
| `app.api.commissions` | 9 | user 9 | `/commissions` |
| `app.api.compliance_rules` | 5 | admin 5 | `/admin` |
| `app.api.consent` | 4 | user 4 | `/compliance` `/leads` |
| `app.api.conversations` | 6 | user 6 | `/channel-suggestions` `/leads` |
| `app.api.conversion` | 4 | user 4 | `/conversion` `/leads` `/strategies` |
| `app.api.crm` | 33 | token 1, user 32 | `/crm` |
| `app.api.crm_integrations` | 13 | public 2, signed 2, user 9 | `/integrations` `/webhooks` |
| `app.api.deals` | 5 | user 5 | `/deals` |
| `app.api.delivery_notices` | 6 | user 6 | `/delivery-notices` |
| `app.api.devices` | 2 | user 2 | `/devices` |
| `app.api.doctor` | 4 | admin 1, user 3 | `/admin` `/doctor` |
| `app.api.email_network` | 15 | user 15 | `/email-network` |
| `app.api.guardrails` | 11 | user 11 | `/guardrails` |
| `app.api.health` | 5 | admin 3, public 1, user 1 | `/health` |
| `app.api.inbox` | 5 | user 5 | `/inbox` |
| `app.api.integrations` | 3 | public 1, user 2 | `/integrations` |
| `app.api.integrations_microsoft365` | 3 | public 1, user 2 | `/integrations` |
| `app.api.interrupted_sends` | 3 | user 3 | `/interrupted-sends` |
| `app.api.leads` | 19 | user 19 | `/alerts` `/leads` `/strategies` |
| `app.api.link_domains` | 4 | user 4 | `/link-domains` |
| `app.api.linkedin` | 1 | user 1 | `/leads` |
| `app.api.linkedin_network` | 10 | user 10 | `/linkedin-network` |
| `app.api.linkedin_tasks` | 6 | user 6 | `/linkedin-tasks` |
| `app.api.local_business` | 3 | user 3 | `/local-business` `/strategies` |
| `app.api.mailbox_plan` | 3 | user 3 | `/mailbox-plan` |
| `app.api.meeting_prep` | 10 | user 10 | `/leads` `/meeting-outcomes` `/meeting-prep` |
| `app.api.meetings` | 10 | signed 1, user 9 | `/meetings` |
| `app.api.meetings_ledger` | 2 | user 2 | `/analytics` |
| `app.api.messages_admin` | 4 | user 4 | `/messages` |
| `app.api.oauth` | 7 | oauth 5, user 2 | `/.well-known` `/oauth` |
| `app.api.onboarding` | 7 | public 1, user 6 | `/onboarding` |
| `app.api.overdue_messages` | 2 | user 2 | `/overdue-messages` |
| `app.api.pending` | 1 | user 1 | `/pending` |
| `app.api.personalization` | 13 | public 1, user 12 | `/leads` `/me` `/products` `/public` |
| `app.api.pilots` | 8 | user 8 | `/pilots` |
| `app.api.playbook` | 6 | admin 2, user 4 | `/playbook` |
| `app.api.practice` | 9 | user 9 | `/meeting-prep` `/practice` |
| `app.api.product_updates` | 6 | admin 4, token 2 | `/admin` `/product-mail` |
| `app.api.products` | 4 | user 4 | `/products` |
| `app.api.quickstart` | 6 | admin 1, user 5 | `/admin` `/quickstart` |
| `app.api.recording` | 3 | signed 1, user 2 | `/meetings` `/webhooks` |
| `app.api.reengagement` | 6 | user 6 | `/leads` `/reengagement` `/strategies` |
| `app.api.reply_copilot` | 8 | user 8 | `/reply-copilot` |
| `app.api.revenue_analytics` | 12 | user 12 | `/analytics` `/costs` `/strategies` |
| `app.api.send_approval` | 6 | user 6 | `/send-approval` |
| `app.api.send_reviews` | 7 | user 7 | `/send-reviews` |
| `app.api.sequence_reviews` | 3 | user 3 | `/sequences` |
| `app.api.sequences` | 18 | user 18 | `/approvals` `/launch` `/sequences` `/strategies` |
| `app.api.share_links` | 4 | token 1, user 3 | `/public` `/share-links` |
| `app.api.signals` | 3 | user 3 | `/leads` `/signals` |
| `app.api.slack_integration` | 7 | public 1, user 6 | `/integrations` |
| `app.api.smtp_accounts` | 7 | user 7 | `/smtp-accounts` |
| `app.api.spend_guard` | 4 | user 4 | `/spend-guard` |
| `app.api.status_public` | 1 | public 1 | `/status` |
| `app.api.strategies` | 18 | user 18 | `/products` `/strategies` |
| `app.api.strategies_advanced` | 3 | public 1, user 2 | `/plans` `/strategies` |
| `app.api.support` | 8 | user 8 | `/support` |
| `app.api.tool_integrations` | 12 | admin 7, user 5 | `/integrations` |
| `app.api.tracking` | 2 | token 2 | `/t` |
| `app.api.trust` | 8 | user 8 | `/compliance` `/deliverability` `/leads` |
| `app.api.tutorials` | 5 | user 5 | `/tutorials` |
| `app.api.two_step` | 12 | public 2, user 10 | `/auth` |
| `app.api.ui_support` | 8 | admin 2, user 6 | `/integrations` `/leads` `/strategies` `/suppression` |
| `app.api.unsubscribe` | 3 | token 3 | `/unsubscribe` |
| `app.api.unsubscribe_check` | 1 | token 1 | `/unsubscribe-check` |
| `app.api.voice_twin` | 16 | admin 1, user 15 | `/admin` `/me` `/voice-twin` |
| `app.api.webhook_targets` | 9 | user 9 | `/webhooks` |
| `app.api.webhooks` | 1 | signed 1 | `/webhooks` |
| `app.api.webhooks_whatsapp` | 2 | signed 2 | `/webhooks` |
| `app.api.website_builder` | 12 | admin 1, public 2, user 9 | `/site` |
| `app.api.whatsapp_optin` | 7 | token 2, user 5 | `/leads` `/optin` `/strategies` `/whatsapp` |
| `app.api.whatsapp_templates` | 7 | admin 5, user 2 | `/whatsapp` |
| `app.api.why` | 3 | user 3 | `/why` |
| `app.api.workspaces` | 15 | public 1, user 14 | `/branding` `/workspaces` |
| `app.main` | 1 | public 1 | `/` |

### Every operation reachable without a user session

Each row must have a reason (webhook, capability link, auth flow, public page).
A new row here is a security-review item (`.claude/skills/security-audit`).

| Method | Path | Detected auth | Handler |
|---|---|---|---|
| GET | `/` | public | `app.main.root` |
| GET | `/.well-known/oauth-authorization-server` | oauth | `app.api.oauth.authorization_server_metadata` |
| GET | `/audit/public-key` | public | `app.api.audit.get_public_key` |
| POST | `/audit/verify` | public | `app.api.audit.verify_report` |
| POST | `/auth/login` | public | `app.api.auth.login` |
| POST | `/auth/login/2fa` | public | `app.api.two_step.login_second_step` |
| POST | `/auth/login/2fa/send` | public | `app.api.two_step.login_send_code` |
| POST | `/auth/logout` | public | `app.api.auth.logout` |
| POST | `/auth/password-reset/confirm` | public | `app.api.auth.confirm_password_reset` |
| POST | `/auth/password-reset/request` | public | `app.api.auth.request_password_reset` |
| POST | `/auth/refresh` | public | `app.api.auth.refresh` |
| POST | `/auth/resend-verification` | public | `app.api.auth.resend_verification` |
| POST | `/auth/signup` | public | `app.api.auth.signup` |
| GET | `/auth/verify` | token | `app.api.auth.verify_email` |
| GET | `/billing/catalog` | public | `app.api.billing.get_catalog` |
| GET | `/branding` | public | `app.api.workspaces.public_branding` |
| POST | `/calendar/booking-pages/{slug}/book` | token | `app.api.calendar.public_book` |
| GET | `/calendar/booking-pages/{slug}/public` | token | `app.api.calendar.public_booking_page` |
| GET | `/calendar/booking-pages/{slug}/slots` | token | `app.api.calendar.public_slots` |
| GET | `/crm/stream` | token | `app.api.crm.crm_stream` |
| GET | `/health` | public | `app.api.health.health_check` |
| GET | `/integrations/gmail/callback` | public | `app.api.integrations.gmail_callback` |
| GET | `/integrations/hubspot/callback` | public | `app.api.crm_integrations.hubspot_callback` |
| GET | `/integrations/microsoft365/callback` | public | `app.api.integrations_microsoft365.microsoft365_callback` |
| GET | `/integrations/salesforce/callback` | public | `app.api.crm_integrations.salesforce_callback` |
| GET | `/integrations/slack/callback` | public | `app.api.slack_integration.slack_callback` |
| POST | `/meetings/{meeting_id}/transcript` | signed | `app.api.meetings.append_transcript` |
| GET | `/oauth/authorize` | oauth | `app.api.oauth.authorize` |
| POST | `/oauth/register` | oauth | `app.api.oauth.register` |
| POST | `/oauth/revoke` | oauth | `app.api.oauth.revoke` |
| POST | `/oauth/token` | oauth | `app.api.oauth.token` |
| GET | `/onboarding/countries` | public | `app.api.onboarding.list_countries` |
| GET | `/optin/whatsapp/{token}` | token | `app.api.whatsapp_optin.optin_page` |
| POST | `/optin/whatsapp/{token}` | token | `app.api.whatsapp_optin.optin_submit` |
| GET | `/plans` | public | `app.api.strategies_advanced.get_plans` |
| GET | `/product-mail/unsubscribe/{token}` | token | `app.api.product_updates.show_product_mail_opt_out` |
| POST | `/product-mail/unsubscribe/{token}` | token | `app.api.product_updates.product_mail_opt_out` |
| GET | `/public/roi/{token}` | token | `app.api.share_links.public_roi` |
| GET | `/public/video` | public | `app.api.personalization.public_video` |
| GET | `/site/robots.txt` | public | `app.api.website_builder.robots_txt` |
| GET | `/site/sitemap.xml` | public | `app.api.website_builder.sitemap_xml` |
| GET | `/status/public` | public | `app.api.status_public.public_status` |
| GET | `/t/c/{token}` | token | `app.api.tracking.click_redirect` |
| GET | `/t/o/{token}.gif` | token | `app.api.tracking.open_pixel` |
| GET | `/unsubscribe-check/{token}` | token | `app.api.unsubscribe_check.check_unsubscribe_link` |
| GET | `/unsubscribe/{token}` | token | `app.api.unsubscribe.unsubscribe_get` |
| POST | `/unsubscribe/{token}` | token | `app.api.unsubscribe.unsubscribe_post` |
| POST | `/unsubscribe/{token}/confirm` | token | `app.api.unsubscribe.unsubscribe_confirm` |
| POST | `/webhooks/calendly` | signed | `app.api.webhooks.calendly_webhook` |
| POST | `/webhooks/elevenlabs` | signed | `app.api.calls.elevenlabs_webhook` |
| POST | `/webhooks/hubspot` | signed | `app.api.crm_integrations.hubspot_webhook` |
| POST | `/webhooks/recall` | signed | `app.api.recording.recall_webhook` |
| POST | `/webhooks/salesforce` | signed | `app.api.crm_integrations.salesforce_webhook` |
| POST | `/webhooks/stripe` | signed | `app.api.billing.stripe_webhook` |
| POST | `/webhooks/vapi` | signed | `app.api.calls.vapi_webhook` |
| POST | `/webhooks/vapi/inbound` | signed | `app.api.calls.vapi_inbound_webhook` |
| GET | `/webhooks/whatsapp` | signed | `app.api.webhooks_whatsapp.whatsapp_verify` |
| POST | `/webhooks/whatsapp` | signed | `app.api.webhooks_whatsapp.whatsapp_webhook` |

<!-- END GENERATED: api-inventory -->
