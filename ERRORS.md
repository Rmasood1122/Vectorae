# ERRORS.md — Vectorae error taxonomy

Owner: co-founders (DECISIONS FOUNDERS). Last verified: 2026-11-30 against `5219350e`. The `two_step_*`, `lead_search_*`, `smtp_account_removed`, account-security and admin-email rows of §3 and §6 items 9-11 were verified 2026-12-04 against branch commit `5c4b637` (not yet on `master`); the seven `standing_*` rows in §3 and §6 step 8 were verified 2026-12-03 against `54df2bba`; the three `bulk_verify_*` rows were added 2026-12-21 on branch `claude/manual-verify-bulk-imports`. Enforced by `scripts/agent/check_agent_config.py` (run by `tests/test_agent_config.py`): every machine-readable `"error"` code and every `ComplianceError` code in `app/` must have a row in §3 or §4, and every code `API_CONTRACTS.md` names must exist here.

## 1. What the API actually returns (probed 2026-11-13 with TestClient, raise-site counts re-measured 2026-11-30)

| Source of the error | HTTP | Body shape | Code location | Example |
|---|---|---|---|---|
| `HTTPException(detail="text")` (most raises; live count: `rg -c "HTTPException" app/ -g "*.py" \| awk -F: '{s+=$2}END{print s}'` — note `rg` takes `-g`, not grep's `--include`) | any | `{"detail": "<free text>"}` | none — text is not a contract | `GET /admin/users` no token → 401 `{"detail":"missing bearer token"}` |
| `HTTPException(detail={...})` (25 of 584 `raise HTTPException(` sites, 2026-11-30) | 402/409/422/429/502/503 | `{"detail": {"error": "<code>", ...}}` | `detail.error` | 429 `{"detail":{"error":"rate_limit_exceeded","retry_after":N,"limit":L,"window":W}}` |
| Request validation | 422 | `{"detail": [{"type","loc","msg","input"}]}` (FastAPI default) | `detail[].type` | `POST /auth/login {}` |
| `app/core/exceptions.py` error classes, unhandled exceptions | 403/404/422/500 | `{"error": "<code>", "message"?, "compliance_code"?, "request_id"}` | top-level `error` | `compliance_error`, `internal_server_error` |
| Unknown route | 404 | `{"detail": "Not Found"}` | none | — |

Defects in the error layer (reported, not fixed here):
- **ERR-D1** `app/core/errors.py` (validation_exception_handler) is defined but never registered in `app/main.py`; its docstring's `validation_error` shape is never sent.
- **ERR-D2** The `StarletteHTTPException` branch of `global_exception_handler` (`app/core/errors.py` (StarletteHTTPException)) is dead: FastAPI's default handler answers first.
- **ERR-D3** ~96% of client errors carry no stable code (559 of 584 `HTTPException` raise sites are free text, 2026-11-30); clients must not parse `detail` text.
- **ERR-D4** Compliance codes mix `UPPER_CASE` and `snake_case`; two raises send `unspecified`.
- **ERR-D5** The rate limiter fails **open** when Redis errors (`app/core/rate_limiting.py:166`).

## 2. Taxonomy

| Class | HTTP | Retry? | Who fixes it |
|---|---|---|---|
| AUTHN — no/invalid/expired credentials | 401 | after re-login / refresh | user |
| AUTHZ — signed in, not allowed (admin, suspended, API key on admin route) | 403 | no | user / admin |
| NOT_FOUND — missing or not owned (owned-by-another returns 404, never 403) | 404 | no | caller |
| VALIDATION — schema or business-rule input error | 400 / 422 | no, fix input | caller |
| CONFLICT — state conflict (duplicate slug, wrong state) | 409 | after state change | caller |
| PLAN — plan or quota limit | 402 | after upgrade | user |
| SPEND — AI spend cap | 429 | after cap reset or raise | user |
| RATE — request rate | 429 + `Retry-After` | yes, after `Retry-After` | caller |
| COMPLIANCE — a legal rule blocked the action | 422 | **never** automatically | user (consent, template, suppression) |
| PROVIDER — upstream vendor failed | 502 / 503 | yes, with backoff | operator |
| INTERNAL — bug | 500 | idempotent requests only | engineering |

## 3. Registered machine-readable codes

`Retry` = a client may retry the identical request automatically.
User message: what the UI may show. Log event: the structlog event to search for.

| Code | HTTP | Shape | Retry | User message source | Log event | Owner area | Raised at |
|---|---|---|---|---|---|---|---|
| `internal_server_error` | 500 | top-level | GET only | fixed: "Something went wrong" + `request_id` | `unhandled_exception` | backend | `app/core/errors.py` (internal_server_error) |
| `not_found` | 404 | top-level | no | `message` (app-written) | none | backend | `app/core/errors.py` (not_found) |
| `strategy_not_found` | 404 | `detail={error,message}` | no | `message` | none | backend | `app/api/messages_admin.py` (reschedule_messages) |
| `forbidden` | 403 | top-level | no | `message` | none | backend | `app/core/errors.py` (forbidden) |
| `compliance_error` | 422 | top-level + `compliance_code` | no | `message` + §4 | `compliance_error` | compliance | `app/core/errors.py` (compliance_error) |
| `validation_error` | 422 | top-level (only if ERR-D1 fixed) | no | field list | `validation_error` | backend | `app/core/errors.py` (validation_error) |
| `rate_limit_exceeded` | 429 | `detail` + `Retry-After` | yes, after header | "Too many requests, try again in N s" | `rate_limit.exceeded` | backend | `app/core/rate_limiting.py:156,288` |
| `lead_recovery_reason_not_recoverable` | 422 | `detail` (`error`, `message`) | no | `message` names the reason(s) | none | backend | `app/api/leads.py` (recover_dropped_leads) via `app/services/lead_recovery.py` |
| `bulk_verify_reason_required` | 422 | `detail` (`error`, `message`) | no | `message` | none | backend | `app/services/bulk_verify_imported.py` (apply) |
| `bulk_verify_count_required` | 422 | `detail` (`error`, `message`) | no | `message` | none | backend | `app/api/leads.py` (verify_imported_leads) |
| `bulk_verify_count_changed` | 409 | `detail` (`error`, `message`) | no | `message` names the new and confirmed counts | none | backend | `app/services/bulk_verify_imported.py` (apply) |
| `plan_limit_exceeded` | 402 | `detail` (`limit`, `current_plan`, `upgrade_to`, `message`) | no | `message` | none | billing | `app/core/plans.py` (plan_limit_response) |
| `monthly_spend_cap_reached` | 429 | `detail` (`forecast_usd`, `remaining_usd`, `cap_usd`, `message`) | no | `message` | spend guard | billing | `app/services/spend_guard.py:458` via `app/api/spend_guard.py:73`; `app/api/bounce_shield.py:118` |
| `nothing_to_resume` | 409 | `detail` (`message`) | no | `message` | none | backend | `app/api/leads.py` (nothing_to_resume) (`POST /strategies/{id}/leads/verify/resume`) |
| `lead_search_still_running` | 409 | `detail={error,message}` | after the search finishes or stops making progress | `message` (a lead search of the strategy made progress inside the heartbeat window, so it was left alone; nothing was cleared) | `lead_search_clear` | backend | `app/api/leads.py` (lead_search_still_running) via `app/services/lead_search_recovery.py` (clear_stalled) |
| `lead_search_in_flight` | 409 | `detail={error,message,batch_id,action,stalled_since}` | after the running search finishes; at once after a stalled one is cleared | `message` (a lead search of the strategy is already in flight, so a second one was not started; for a stalled one it says to use "Clear stuck search", and `action` is `clear_stalled`) | `leads_source` | backend | `app/services/pipeline_run.py` (lead_search_in_flight) via `app/api/leads.py` (_refuse_if_search_running) and `app/mcp/tools/campaigns.py` (source_dataset_leads) |
| `no_stalled_lead_search` | 409 | `detail={error,message}` | no | `message` (no lead search of the strategy is in flight, so there is nothing to clear) | `lead_search_clear` | backend | `app/api/leads.py` (no_stalled_lead_search) |
| `workspace_required` | 409 | `detail` | no | `message` | none | backend | `app/api/website_builder.py:213` |
| `slug_conflict` | 409 | `detail` | no, pick another slug | `message` | none | backend | `app/api/website_builder.py:520` |
| `guardrails_disabled` | 409 | `detail` | no | `message` | none | backend | `app/api/guardrails.py:75` |
| `agent_circuit_open` | 503 | `detail` | yes, backoff ≥ breaker recovery | "Agent temporarily unavailable" | circuit breaker | AI | `app/api/agents.py:63` |
| `agent_failed` | 502 | `detail` | yes, once | "Agent failed, try again" | agent run | AI | `app/api/agents.py:66` |
| `access_denied` | redirect | OAuth 2.1 (RFC 6749 §4.1.2.1) | no | consent screen | oauth | connector | `app/services/oauth_server.py:399` |
| `insufficient_scope` | 403 | MCP step-up (RFC 6750 §3.1) | after step-up | connector UI | mcp | connector | `app/mcp/stepup.py:121` |
| `sequence_has_sent_mail` | 409 | `detail={error,message,sent}` | no | `message` (names the count, says to pause instead) | none | backend | `app/api/sequences.py` (sequence_has_sent_mail) |
| `sequence_already_launched` | 409 | `detail={error,message}` | no for structural fields; content fields are editable | `message` (names the locked field and what is still editable) | none | backend | `app/api/sequences.py` (sequence_already_launched) |
| `sequence_step_cap_exceeded` | 422 | `detail={error,message}` | no, add fewer steps | `message` (names the cap and the sequence's last step) | none | backend | `app/api/sequences.py` (sequence_step_cap_exceeded) |
| `sequence_step_conflict` | 409 | `detail={error,message}` | yes, after re-reading the sequence | `message` (another append took the step number; nothing was added) | none | backend | `app/api/sequences.py` (sequence_step_conflict) via `app/services/sequence_admin.py` (StepConflict) |
| `invalid_schedule` | 422 | `detail={error,message}` | no, not with the same values | `message` (says whether the time or the zone was wrong, and gives the shape wanted) | none | backend | `app/api/strategies.py` (invalid_schedule) via `app/services/pipeline_schedule.py` (InvalidSchedule) |
| `lead_target_invalid` | 422 | `detail={error,message}` | no, send a whole number of at least 1 | `message` (a fixed sentence) | none | backend | `app/api/strategies.py` (lead_target_invalid) via `app/services/lead_target.py` (InvalidTarget) |
| `lead_target_above_plan` | 422 | `detail={error,message,limit}` | no, not above `limit` on this plan | `message` (names the plan and its lead limit for one strategy; nothing was stored) | none | backend | `app/api/strategies.py` (lead_target_above_plan) via `app/services/lead_target.py` (TargetAbovePlan) |
| `sequence_shape_locked` | 409 | `detail={error,message,sent,pending}` | no, not while mail is at stake | `message` (says whether mail was sent or is still to go out, and that briefs, delays, follow-up settings and appending are still available) | none | backend | `app/api/sequences.py` (sequence_shape_locked) via `app/services/sequence_admin.py` (ShapeLocked) |
| `message_not_resendable` | 409 / 404 | `detail={error,message}` | no -- a bounce stays a bounce | `message` (says WHY: the recipient's address was rejected, the mail was delivered, it has not been sent yet, or there is no other active mailbox) | none | backend | `app/api/messages_admin.py` (message_not_resendable) via `app/services/bounce_resend.py` (ResendError) |
| `sequence_step_required` | 422 | `detail={error,message}` | no, delete the sequence instead | `message` (a sequence must keep at least one step) | none | backend | `app/api/sequences.py` (sequence_step_required) via `app/services/sequence_admin.py` (LastStep) |
| `sequence_step_order_invalid` | 422 | `detail={error,message}` | no, send every step number exactly once | `message` (names the sequence's step numbers and the order that was sent) | none | backend | `app/api/sequences.py` (sequence_step_order_invalid) via `app/services/sequence_admin.py` (StepOrderInvalid) |
| `sequence_step_review_blocked` | 409 | `detail={error,message,findings}` | no, rewrite the brief | `message` (names each blocked new step and why) | none | compliance | `app/api/sequences.py` (sequence_step_review_blocked) via `app/services/sequence_admin.py` (StepReviewBlocked) |
| `standing_confirmation_required` | 422 | `detail={error,message}` | no, send the confirmation | `message` (names the two fields and the current text version) | none | compliance | `app/api/sequences.py` (standing_confirmation_required) via `app/services/standing_enrollment.py` (ConfirmationRequired) |
| `standing_sequence_exists` | 409 | `detail={error,message,sequence_id}` | no, switch the other one off first | `message` (names the sequence already enrolling leads for that strategy) | none | backend | `app/api/sequences.py` (standing_sequence_exists) via `app/services/standing_enrollment.py` (StandingSequenceExists) |
| `standing_sequence_unavailable` | 409 | `detail={error,message}` | no | `message` (a win-back sequence, or one that is paused or completed) | none | compliance | `app/api/sequences.py` (standing_sequence_unavailable) via `app/services/standing_enrollment.py` (StandingUnavailable) |
| `standing_enrollment_forbidden` | 403 | `detail={error,message}` | no | `message` (needs the owner or a manager, signed in; not an API key) | none | backend | `app/api/sequences.py` (standing_enrollment_forbidden) |
| `standing_email_only` | 409 | `detail={error,message}` | no | `message` (automatic enrolment is email only; the sequence or one of its steps uses another channel) | none | compliance | `app/api/sequences.py` (standing_email_only) via `app/services/standing_enrollment.py` (EmailOnly) |
| `standing_autopilot_on` | 409 | `detail={error,message}` | no, turn Autopilot off first | `message` (Autopilot is on for the strategy and already enrols its leads) | none | backend | `app/api/sequences.py` (standing_autopilot_on) via `app/services/standing_enrollment.py` (AutopilotIsOn) |
| `standing_duration_invalid` | 422 | `detail={error,message}` | no, send 1 to 365 days together with `auto_enroll: true` | `message` (`auto_enroll_days` must be between 1 and 365, or it was sent while automatic enrolment is off) | none | backend | `app/api/sequences.py` (standing_duration_invalid) via `app/services/standing_enrollment.py` (DurationInvalid) |
| `smtp_account_removed` | 409 | `detail={error,message}` | no, add the mailbox again as a new one | `message` (the mailbox was removed and its stored password erased; it cannot be tested, given a password or switched back on) | none | backend | `app/services/custom_smtp_service.py` (smtp_account_removed) via `app/api/smtp_accounts.py` (removed_detail) |
| `mailbox_test_not_found` | 404 | `detail={error,message}` | yes, start the test again | `message` (the mailbox test ended, expired after 30 minutes or was replaced by a newer one) | none | backend | `app/api/smtp_accounts.py` (mailbox_test_not_found) |
| `mailbox_test_unavailable` | 503 | `detail={error,message}` | yes, in a minute | `message` (Redis did not answer, so the mailbox test could not keep its place) | none | backend | `app/api/smtp_accounts.py` (mailbox_test_unavailable) |
| `mailbox_names_not_confirmed` | 422 | `detail={error,message}` | yes, after ticking the confirmation | `message` | none | backend | `app/api/mailbox_plan.py` (mailbox_names_not_confirmed) |
| `mailbox_plan_too_large` | 422 | `detail={error,message}` | yes, with fewer mailboxes | `message` (the account limit and how many are connected) | none | backend | `app/api/mailbox_plan.py` (mailbox_plan_too_large) |
| `product_update_not_found` | 404 | `detail={error,message}` | no | `message` (no such draft or update; a published one cannot be deleted) | none | backend | `app/api/product_updates.py` (product_update_not_found) |
| `review_already_decided` | 409 | `detail={error,message}` | no | `message` (says whether it was approved or rejected) | none | backend | `app/services/send_review.py` (review_already_decided) |
| `sender_mailbox_unavailable` | 422 | `detail={error,message}` | no | `message` (choose an active mailbox) | none | backend | `app/services/send_review.py` (sender_mailbox_unavailable) |
| `call_sheet_not_configured` | 409 | `detail={error,message}` | no, set `CALL_SHEET_OWNER_EMAIL` to an existing, not suspended account on the API first | `message` (names the variable and which of the three is wrong: not set, no such account, suspended; the configured address is not echoed) | none | backend | `app/services/call_sheet.py` (call_sheet_not_configured) via `app/api/admin.py` (call_sheet_preview) |
| `lead_has_no_phone` | 422 | `detail={error,message}` | no | `message` (the lead has no usable phone number on record, so nothing was recorded) | none | backend | `app/services/do_not_call.py` (lead_has_no_phone) |
| `why_selection_invalid` | 422 | `detail={error,message}` | no, send exactly one of `group` and `notice_id` | `message` (or `reason` is not a code from `GET /why`) | none | backend | `app/api/why.py` (why_selection_invalid) |
| `why_lead_not_found` | 404 | `detail={error,message}` | no | `message` (no such lead in this account) | none | backend | `app/api/why.py` (why_lead_not_found) |
| `interrupted_send_not_found` | 404 | `detail={error,message}` | no | `message` (no such email in this account) | none | backend | `app/api/interrupted_sends.py` (interrupted_send_not_found) |
| `interrupted_send_not_open` | 409 | `detail={error,message}` | no, reload the list | `message` (already decided, being sent right now, refused by the mail service, or replaced by another email) | none | backend | `app/api/interrupted_sends.py` (interrupted_send_not_open) |
| `reschedule_selection_invalid` | 422 | `detail={error,message}` | no, send exactly one of `message_ids` and `all_overdue` | `message` | none | backend | `app/services/overdue_messages.py` (reschedule_selection_invalid) |
| `reschedule_time_invalid` | 422 | `detail={error,message}` | no, choose another start or a smaller gap | `message` (no UTC offset, in the past, or an email would land more than 90 days ahead) | none | backend | `app/services/overdue_messages.py` (reschedule_time_invalid) |
| `delivery_notice_not_found` | 404 | `detail={error,message}` | no | `message` (no such notice in this account) | none | backend | `app/services/delivery_notices.py` (delivery_notice_not_found) |
| `delivery_notice_message_not_found` | 404 | `detail={error,message}` | no | `message` (an email that is not this account's, or is not in the notice; no id is echoed) | none | backend | `app/services/delivery_notices.py` (delivery_notice_message_not_found) |
| `delivery_notice_selection_invalid` | 422 | `detail={error,message}` | no, correct the selection | `message` (not exactly one of `message_ids` and `filter`; a date that cannot be read or a start after the end; an email that is still waiting or was cancelled; or more emails than one notice covers) | none | backend | `app/api/delivery_notices.py` (delivery_notice_selection_invalid), `app/services/delivery_notices.py` (delivery_notice_selection_invalid) |
| `delivery_notice_limit` | 409 | `detail={error,message}` | no, delete an old notice first | `message` (the most notices an account can keep) | none | backend | `app/services/delivery_notices.py` (delivery_notice_limit) |
| `delivery_notice_conflict` | 409 | `detail={error,message}` | yes | `message` (another notice took some of the same emails at the same moment) | none | backend | `app/services/delivery_notices.py` (delivery_notice_conflict) |
| `link_domain_invalid` | 422 | `detail={error,message}` | no, correct the names | `message` (not a plain host name, an IP address, a shared or consumer domain, no mailbox of yours on it, or a link host that is not inside the sending domain) | none | backend | `app/services/link_domains.py` (link_domain_invalid) |
| `link_domain_not_found` | 404 | `detail={error,message}` | no | `message` (no such link domain in this account) | none | backend | `app/services/link_domains.py` (link_domain_not_found) |
| `lead_not_flagged` | 409 | `detail={error,message}` | no | `message` (only a flagged lead, or one of the account's own bulk-imported leads still awaiting verification, can be approved; names the lead's current status) | none | backend | `app/services/lead_approval.py` (lead_not_flagged) |
| `lead_is_call_only` | 409 | `detail={error,message}` | no | `message` (the lead has a phone number and no email address, so it is kept for calling only and cannot be approved) | none | backend | `app/services/lead_approval.py` (lead_is_call_only) |
| `approval_reason_required` | 422 | `detail={error,message}` | no, send a non-blank reason | `message` (say why the lead is being approved) | none | backend | `app/services/lead_approval.py` (approval_reason_required) |
| `rotation_no_previous_key` | 409 | `detail={error,message}` | no, set `ENCRYPTION_KEY_PREVIOUS` to the old key on the API and the worker first | `message` (names variables, never a value); nothing was read or written | none | backend | `app/core/crypto.py` (rotation_no_previous_key) via `app/api/admin.py` (rotate_encryption_key) |
| `rotation_previous_key_invalid` | 409 | `detail={error,message}` | no, paste the old key again | `message` (`ENCRYPTION_KEY_PREVIOUS` is set and is not a Fernet key; the value is not echoed) | none | backend | `app/core/crypto.py` (rotation_previous_key_invalid) via `app/api/admin.py` (rotate_encryption_key) |
| `rotation_previous_key_is_current` | 409 | `detail={error,message}` | no, `ENCRYPTION_KEY` must hold the NEW key | `message` (both variables hold the same key, so there is nothing to rotate) | none | backend | `app/core/crypto.py` (rotation_previous_key_is_current) via `app/api/admin.py` (rotate_encryption_key) |
| `session_not_found` | 404 | `detail={error,message}` | no | `message` (that sign-in is not on your account; another account's id answers the same) | none | backend | `app/api/account_security.py` (session_not_found) |
| `current_session_unknown` | 409 | `detail={error,message}` | no, send the refresh cookie or name the session in the body | `message` (the request did not say which sign-in it came from, or that sign-in has ended, so nothing was signed out; `POST /auth/sessions/revoke-others` and `DELETE /auth/sessions/{family_id}`) | none | backend | `app/api/account_security.py` (current_session_unknown) |
| `security_api_key_refused` | 403 | `detail={error,message}` | no | `message` (account security needs a signed-in person, not an API key) | none | backend | `app/api/account_security.py` (security_api_key_refused) |
| `two_step_api_key_refused` | 403 | `detail={error,message}` | no | `message` (2-step verification is managed by the signed-in person, not an API key; with 2-step on, a key also cannot create a key, invite a member, change a role or change the password) | none | backend | `app/services/two_step.py` (two_step_api_key_refused) via `app/api/two_step.py` (to_http) |
| `two_step_password_incorrect` | 400 | `detail={error,message}` | no, re-enter the password | fixed sentence; 400 not 401 so the web client does not try to refresh | none | backend | `app/services/two_step.py` (two_step_password_incorrect) via `app/api/two_step.py` (to_http) |
| `two_step_required` | 403 | `detail={error,message}` | yes, with `two_step_code` (and `two_step_method`) | `message`; `methods` and `preferred` say which factors the account has | none | backend | `app/services/two_step.py` (two_step_required) via `app/api/two_step.py` (to_http) |
| `two_step_code_invalid` | 400 | `detail={error,message}` | yes, with the right code | fixed sentence; `attempts_left` at sign-in. Never echoes what was typed | none | backend | `app/services/two_step.py` (two_step_code_invalid) via `app/api/two_step.py` (to_http) |
| `two_step_code_expired` | 400 | `detail={error,message}` | no, ask for a new code | fixed sentence | none | backend | `app/services/two_step.py` (two_step_code_expired) via `app/api/two_step.py` (to_http) |
| `two_step_locked` | 429 | `detail={error,message}` + `Retry-After` | after `retry_after` | fixed sentence; the lock is a database row and ends by itself. Sign-in and signed-in step-ups are locked separately | none | backend | `app/services/two_step.py` (two_step_locked) via `app/api/two_step.py` (to_http) |
| `two_step_challenge_invalid` | 400 | `detail={error,message}` | no, sign in again with the password | fixed sentence (expired, used, five wrong codes, or not a challenge at all) | none | backend | `app/services/two_step.py` (two_step_challenge_invalid) via `app/api/two_step.py` (to_http) |
| `two_step_resend_cooldown` | 429 | `detail={error,message}` + `Retry-After` | after `retry_after` | fixed sentence | none | backend | `app/services/two_step.py` (two_step_resend_cooldown) via `app/api/two_step.py` (to_http) |
| `two_step_send_limit` | 429 | `detail={error,message}` + `Retry-After` | after `retry_after` | fixed sentence (codes per account per hour, with a small per-address reserve for sign-in codes, or per sign-in) | none | backend | `app/services/two_step.py` (two_step_send_limit) via `app/api/two_step.py` (to_http) |
| `two_step_send_failed` | 502 | `detail={error,message}` | yes, or use another method | fixed sentence, no provider text | none | backend | `app/services/two_step.py` (two_step_send_failed) via `app/api/two_step.py` (to_http) |
| `two_step_method_not_enabled` | 400 | `detail={error,message}` | no | fixed sentence | none | backend | `app/services/two_step.py` (two_step_method_not_enabled) via `app/api/two_step.py` (to_http) |
| `two_step_already_enabled` | 409 | `detail={error,message}` | no, remove the method first | `message` | none | backend | `app/services/two_step.py` (two_step_already_enabled) via `app/api/two_step.py` (to_http) |
| `two_step_not_started` | 409 | `detail={error,message}` | no, start the enrolment again | `message` | none | backend | `app/services/two_step.py` (two_step_not_started) via `app/api/two_step.py` (to_http) |
| `two_step_not_enabled` | 409 | `detail={error,message}` | no | fixed sentence | none | backend | `app/services/two_step.py` (two_step_not_enabled) via `app/api/two_step.py` (to_http) |
| `two_step_sms_not_configured` | 409 | `detail={error,message}` | no, until the deployment has an SMS transport | `message` (text-message codes are not set up; use another method) | none | backend | `app/services/two_step.py` (two_step_sms_not_configured) via `app/api/two_step.py` (to_http) |
| `two_step_phone_not_verified` | 409 | `detail={error,message}` | no, verify a phone number first | `message` | none | backend | `app/services/two_step.py` (two_step_phone_not_verified) via `app/api/two_step.py` (to_http) |
| `two_step_email_unavailable` | 409 | `detail={error,message}` | no | `message` (no mail transport that delivers, or the address is not verified) | none | backend | `app/services/two_step.py` (two_step_email_unavailable) via `app/api/two_step.py` (to_http) |
| `two_step_session_unknown` | 409 | `detail={error,message}` | no, send the refresh cookie or `refresh_token` in the body, or sign in again | `message` (switching 2-step on signs out every other device, and the request did not say which sign-in it came from, so nothing was changed) | none | backend | `app/services/two_step.py` (two_step_session_unknown) via `app/api/two_step.py` (to_http) |
| `invalid_strategy_id` | 400 | `detail={error}` | no | "Invalid strategy ID format" | none | backend | `app/api/messages_admin.py` (reschedule_messages) |
| `invalid_sequence_id` | 400 | `detail={error}` | no | "Invalid sequence ID format" | none | backend | `app/api/messages_admin.py` (reschedule_messages) |
| `dataset_no_match` | 409 | `detail={error,message}` | no, update ICP | `message` | none | backend | `app/mcp/tools/campaigns.py` (source_dataset_leads) |
| `DATASET_NO_MATCH` | 409 | `detail={code,message,criteria}` | no, update ICP | `message` | none | backend | `app/api/leads.py` (source_leads_for_strategy) |
| `sequence_pause_refused` | 409 | `detail={error,message}` | no | `message` (the current status; for a resume, also when the paused-from status is not on record) | none | backend | `app/services/sequence_admin.py` (PauseRefused) |
| `cannot_activate` | 409 | `detail={error,message}` | no | `message` (names the current status) | none | backend | `app/mcp/tools/sequence_ops.py` (approve_sequence) |
| `finding_has_no_fix` | 422 | `detail={error,message}` | no | `message` (names the finding, says it is report-only by product decision) | none | backend | `app/api/doctor.py` (run_doctor_fix) |
| `unknown_finding_code` | 404 | `detail={error,message}` | no | `message` | none | backend | `app/api/doctor.py` (run_doctor_fix) |
| `strategy_id_required` | 422 | `detail={error,message}` | no | `message` | none | backend | `app/api/doctor.py` (run_doctor_fix) |
| `onboarding_email_not_eligible` | 409 | `detail={error,reasons,message}` | no, until the account changes | `message` (names each reason: `email_not_verified`, `suspended`, `no_password`) | `admin.onboarding_email` | backend | `app/api/admin.py` (onboarding_email_not_eligible) via `app/services/onboarding_email.py` (ineligibility) |
| `cold_calling_plan_not_eligible` | 409 | `detail={error,plan,message}` | no, until the account is on Growth | `message` (Scale: the plan already includes calling; any other plan: only a Growth account can be allowed) | none (nothing is written on a refusal) | backend | `app/api/admin.py` (cold_calling_plan_not_eligible) via `app/services/cold_calling_access.py` (PlanNotEligible) |
| `onboarding_email_send_failed` | 502 | `detail={error,message}` | yes, by pressing again; the account is not marked sent | fixed sentence, no provider text | `admin.onboarding_email` | backend | `app/api/admin.py` (onboarding_email_send_failed) |
| `verification_email_not_applicable` | 409 | `detail={error,reasons,message}` | no | `message` (`already_verified` or `no_password`) | none | backend | `app/api/admin.py` (verification_email_not_applicable) |
| `verification_email_send_failed` | 502 | `detail={error,message}` | yes, by pressing again | fixed sentence, no provider text | `admin.verification_email` | backend | `app/api/admin.py` (verification_email_send_failed) |
| `sequence_permission_required` | 403 | `detail={error,message}` | no, until an owner or manager grants `can_manage_sequences` | `message` (handling sequences needs the owner or a manager, or a granted permission) | none | backend | `app/api/sequences.py` (sequence_permission_required) |
| `sequence_permission_not_applicable` | 409 | `detail={error,message}` | no | `message` (the target is already an owner or a manager; there is nothing to grant or revoke) | none | backend | `app/services/workspaces.py` (sequence_permission_not_applicable) |

Free-text `"error"` values in health checks, webhook delivery logs and AI fallbacks
(`app/api/health.py:145`, `app/services/health_checks.py:66`, `app/services/meeting_ai.py:239`)
are diagnostic strings, not API codes; they are excluded by the checker (not `snake_case`).

## 4. Compliance codes (`compliance_code`, defaults to `rule`)

Never auto-retry. Never bypass in code; sealed guard tests cover these paths.

| Code | Meaning | Remedy shown to user | Raised at |
|---|---|---|---|
| `SUPPRESSED` | Recipient unsubscribed, bounced or was suppressed | none; do not contact | `app/integrations/whatsapp.py:174`, `phone_channel.py:71`, `linkedin_channel.py:68`, `app/api/debug.py` (SUPPRESSED) |
| `UNSUBSCRIBE_CHECK_FAILED` | The email has no unsubscribe link or one-click header for this lead, or the link did not answer just now. The message is held, never failed: `messages.error` starts `unsubscribe_check_failed: ` | clears by itself once the page answers. While our own page is what fails, the owner is told once per outage and `/health` shows `unsubscribe_page` (`docs/features/unsubscribe-send-gate.md`) | `app/services/unsubscribe_gate.py` (UNSUBSCRIBE_CHECK_FAILED) |
| `WHATSAPP_NO_OPTIN` | No recorded WhatsApp opt-in | collect opt-in via `/optin/whatsapp/{token}` | `app/integrations/whatsapp.py:187,198` |
| `WHATSAPP_TEMPLATE_NOT_APPROVED` | Template not approved by Meta | wait for approval | `app/integrations/whatsapp.py:216` |
| `WHATSAPP_WINDOW_CLOSED` | Outside the 24 h service window, free-form text | use an approved template | `app/integrations/whatsapp.py:227` |
| `WHATSAPP_BLOCKED` | Recipient blocked / policy refusal | none | `app/integrations/whatsapp.py:248,260,284` |
| `AI_CONCEALMENT` | Call brief asks the AI to hide that it is an AI | remove that instruction | `app/services/phone_calls.py:508` |
| `MISSING_UNSUBSCRIBE` | Email lacks unsubscribe (debug harness route) | — | `app/api/debug.py` (MISSING_UNSUBSCRIBE) |
| `rfc8058_one_click_unsubscribe` | Bulk sender without RFC 8058 one-click header | fix sending domain config | `app/services/deliverability_autopilot.py:348` |
| `unspecified` | Raise without `rule` (ERR-D4) | `message` | `app/services/local_business.py:1158`, `app/services/reply_copilot.py` (approved_copy) |

## 5. Rules for new errors

1. New client-facing errors raise `HTTPException(status, detail={"error": "<snake_code>", "message": "<user-safe text>"})`
   or a subclass of the base error in `app/core/exceptions.py`. Add the row to §3 in the **same PR**; the checker fails otherwise.
2. A provider's text never reaches a response: wrap with `app.core.errors.public_detail`
   (`user_safe=False` subclasses: `StripeError`, `EmailSendError`, `SmsSendError`).
3. A code is a contract: renaming or removing one is a breaking change (`API_CONTRACTS.md` §7).
4. Return 404, not 403, for another tenant's resource id.
5. Compliance errors carry `compliance_code` and `remediation`; the guard test goes in the sealed list in the same commit (CLAUDE.md, sealed files).

## 6. Triage runbook

1. Get `request_id` from the response body or the `X-Request-ID` header (exposed by CORS).
2. Search API logs on Render for that `request_id`; the structlog event is in the table above.
3. 500 → event `unhandled_exception` carries `error_type`, `path`, `traceback`. Reproduce with an offline test first (`.claude/prompts/bug-report-template.md`).
4. 429 storms with no `rate_limit.exceeded` events but `rate_limit.check_failed` → Redis is failing and limits are **not** being enforced (ERR-D5). Treat as an incident.
5. `/health` `degraded` + `celery: no heartbeat key found` → worker asleep (ARCHITECTURE §9).
6. Compliance codes in volume → check consent/suppression data, never the guard.
7. Record a recurring cause in `MEMORY.md` (recurring bug patterns).
8. A message that stays `scheduled` and never sends is not an API error: read the prefix of its `messages.error`. `no sending account: ` and `daily sending limit: ` are sender deferrals (`app/services/send_holds.py` (SENDER_DEFERRAL_PREFIXES)); `copy_claims_attachment: `, `copy_claims_research: `, `copy_signoff_placeholder: ` and `copy_unrendered_placeholder: ` are copy-guard holds (`app/services/generated_copy_guard.py` (SIGNOFF_ERROR_PREFIX)); `unsubscribe_check_failed: ` is the unsubscribe check (`app/services/unsubscribe_gate.py` (ERROR_PREFIX)), and in it "different encryption keys" means the API and the worker do not hold the same link keys, and "has not been updated" means the worker was deployed before the API; `daily_send_approval: ` waits for the owner (`app/services/send_holds.py` (DAILY_APPROVAL_PREFIX)). `send window: `, `contact gap: `, `paused for this person: `, `other country: `, `lead has no company: `, `lead has a shared inbox: ` and `lead has a company address: ` name what the message waits for (the last three: `app/services/lead_hygiene.py` (ERRORS)), and `send_retries: ` on a FAILED message means it failed four times and is held (`docs/features/contact-gap-and-queue.md`). A message in `sending` for over 30 minutes may have gone out: never reset it by hand (`app/services/interrupted_sends.py` (list_interrupted)). Fix the cause named after the prefix, never the guard.
9. "No new leads" with a batch listed as running: read `lead_batches.error` and `updated_at`. An `error` that starts `stalled lead search cleared` on a `FAILED` batch is a person's clear (`app/services/lead_search_recovery.py` (CLEARED_PREFIX)), not a failure, and a stage task that arrives later returns `{"skipped": "cleared"}`. 409 `lead_search_in_flight` with `action: "clear_stalled"` names a batch silent for longer than `pipeline_run.stalled_after()`; check `/health` reads `celery: ok` before clearing it (`docs/features/stuck-lead-search.md`).
10. 429 `two_step_locked` is a database lock, not the Redis limiter: `two_step_settings.locked_until` pauses the sign-in second step and `step_up_locked_until` pauses step-ups on signed-in devices, separately, and each ends by itself (`app/services/two_step.py` (lock_scope)). A person locked out with no working method uses a recovery code or `POST /admin/users/{id}/two-step/reset`.
11. 409 `smtp_account_removed` is final for that mailbox id: the password was erased (`app/services/custom_smtp_service.py` (remove_account)). Add the mailbox again as a new one. A plain 403 `account suspended` from `POST /auth/login` means the password was right and the account is suspended (`app/api/auth.py` (login)); it is free text, not a registered code.
