# Cold-calling access: who may use the AI phone channel

Founder's requirement, 2026-12-14: Scale accounts get cold calling; a Vectorae
administrator can select the Growth accounts that are allowed it as well; the
target is about 273 dials a day.

This change is an **entitlement**. It decides which accounts MAY use the phone
channel that already exists (`docs/features/ai-calling.md`). It places no
call, adds no dialler and switches nothing on. Read "Not done / open" before
relying on it.

## 1. The rule

`app/core/plans.py` (check_channel) decides whether an account may use a
channel. For `phone`:

| Plan | Phone channel | Why |
|---|---|---|
| Scale | yes | the plan's own channel list (unchanged) |
| Growth, allowed by an administrator | yes | `users.cold_calling_allowed` is true |
| Growth, not allowed | no | refused; the message ends "An administrator can allow calling for this account." |
| Free, Starter, Leads Only, Pay per meeting | no, **even with the flag set** | the flag is read for Growth only |
| Pro, Enterprise (not sold) | yes | the plan's own channel list (unchanged) |

- The grant is read for ONE plan (`COLD_CALLING_GRANT_PLAN = "growth"`) and ONE
  channel (`phone`). It never widens any other channel.
- It is read with `is True`, not truthiness, so a stand-in user in a test (a
  mock whose every attribute is truthy) is never "allowed", and a user object
  without the attribute is "not allowed".
- `PLANS["growth"]["channels"]` does not gain `phone`. The plan table, the
  pricing page and help articles 08 and 22 keep describing what the PLAN
  includes.
- The grant follows the plan at the moment of the check. A Growth account that
  was allowed and then moves to Starter loses the channel at once, with the
  flag still stored; if it returns to Growth the grant applies again without a
  second press. Use Revoke to clear a flag that should not come back.
- `check_send_channel` wraps `check_channel`, so the callers that already
  enforce the plan for a send (`plan_holds.py`, `sequence_admin.py`,
  `send_diagnostics.py`, `voice_twin.py`) follow the rule with no change of
  their own. A revoke therefore takes effect on the next check: a phone step
  already queued for that account is HELD, not sent and not cancelled, by the
  send-time plan check when it comes due, the way a plan downgrade is
  (`app/services/plan_holds.py`, including that module's stated exemptions:
  operator accounts and enrollments older than its effective date).

## 2. Schema

Migration `0136_user_cold_calling_allowed`: `users.cold_calling_allowed`,
Boolean, NOT NULL, server default false. Every existing account is "not
allowed". `downgrade()` drops the column; which accounts had been allowed is
lost, the audit rows are kept. Parent `0135_run_pipeline_v2_wiring`; the chain
stays linear with one head, and `scripts/activate_with_keys.py`
(TARGET_REVISION) names the new head.

## 3. Routes (administrators only)

Both use the same dependency as suspend / unsuspend (`require_admin`): a
signed-in administrator, never an API key, never the account itself.

| Route | Does | Answers |
|---|---|---|
| `POST /admin/users/{user_id}/cold-calling/allow` | sets the flag on a Growth account | 200 `{status: "allowed", user_id, cold_calling_allowed: true, changed}` |
| `POST /admin/users/{user_id}/cold-calling/revoke` | clears the flag on any account | 200 `{status: "revoked", user_id, cold_calling_allowed: false, changed}` |

- Unknown or malformed `user_id`: 404.
- Allow on an account that is not on Growth: **409
  `cold_calling_plan_not_eligible`** with the plan and a sentence (Scale: the
  plan already includes calling; lower plans: only a Growth account can be
  allowed). Nothing is written.
- Both are idempotent: a second press answers 200 with `changed: false`.
- Revoke is never refused by plan, because it only takes access away. Revoking
  a Scale account changes nothing about its calling, which comes from the plan.
- Every successful press writes one `security_audit_events` row,
  `admin.cold_calling_allowed` or `admin.cold_calling_revoked`: `user_id` is
  the administrator, `owner_user_id` and `target_id` are the account, and
  `details_json` is `{changed, plan}` only (no address, no name). The same
  facts go to the structured log, with ids only.
- `GET /admin/users` and `GET /admin/users/{user_id}` return
  `cold_calling_allowed` for every account.

Logic is in `app/services/cold_calling_access.py`; the router only maps its
two exceptions to 404 and 409.

## 4. Admin screen

Admin > Users has a **Calling** column. On a Growth row it shows "Calling
allowed" or "Calling not allowed" and one button, **Allow calling** or
**Revoke calling**. Every other plan shows a dash and no button, including a
lower plan that still carries a stored flag, because the flag gives that
account nothing. The result is a toast; a refusal shows the server's own
sentence.

## 5. The daily limit

`phone_daily_call_limit` (Admin > System Settings) defaults to **273**, was 40.
273 is the founder's stated target. It is **per account per day**
(`app/services/phone_calls.py` (reserve_call_slot) counts one owner's calls),
it is a ceiling and not a quota, and it is one deployment-wide number: there
is no per-account or per-plan limit. A deployment that had stored its own
value in system settings keeps that value; only the default moved.

## 6. Not done / open

- **This change is an entitlement only.** It makes no call. Calling stays
  **off** for the whole deployment (`phone_calling_enabled` defaults to false)
  and **consent-only** (`phone_require_consent` defaults to true): a phone step
  for a lead with no recorded phone consent is skipped. Neither default was
  changed, and no send-path or consent check was added, removed or weakened.
- **"Cold" calling is a legal decision this change does not make.** With the
  defaults, the only people called are leads with recorded consent, which is
  not a cold call. An AI-voice call to a person with no recorded consent
  becomes possible only when the operator turns `phone_require_consent` off.
  That is a legal decision for the operator's jurisdiction (in the US, the
  TCPA treats an AI voice as an artificial voice). **No lawyer has reviewed
  it.**
- **Vectorae does not check Do-Not-Call registries**, national or state. That
  is the operator's job before enabling the channel.
- **GAP-CALL-01 stays open**: do-not-call law for a sole owner's registered
  mobile, registry scrubbing, telephonic-seller registration, dialling method
  and call recording are all undecided.
- 273 a day is a ceiling. Whether an account reaches it depends on leads with
  a phone number and consent, the send window, provider capacity and cost
  (calls are billed per minute by the voice provider); none of that was
  measured, and no call was placed to test it.
- "For every lead Vectorae will call" is not implemented as an automatic
  dialler: a call still happens only as a phone step of a sequence or from
  "Call now" on a lead.
- No connector (MCP) tool allows or revokes calling; it is an admin-screen and
  REST action only.
- The account's own screens do not show whether calling has been allowed; only
  the refusal message does.
- `app/pipeline/channel_orchestrator.py` (candidate_channels) reads the plan's
  channel list directly, so it will not propose the phone channel for an
  allowed Growth account. `send_diagnostics` words its own plan refusal and
  does not carry the "an administrator can allow" sentence. Reported, not
  changed here.
- Help articles 08 and 22 list channels per plan and do not mention the
  administrator's grant.
- PostgreSQL was not run for the migration; the offline suite is SQLite.

## 7. Gotchas worth keeping

- `tests/test_security_audit_labels.py` reads every
  `security_audit.record(action=...)` call statically. A constant or an inline
  `A if x else B` of constants resolves; a local variable holding that same
  expression does not, and the test fails by file and line.
- Each migration's own test used to assert that IT is the head
  (`tests/test_pipeline_claims.py` did for 0135), so the next migration always
  broke the previous one's test. That assertion now reads "one head, and the
  activation script names it".
- A new `users` column that is read through `getattr(user, name, False)` needs
  `is True` when the reader gates anything: many tests pass mock users.

Tests: `tests/test_cold_calling_access.py`,
`frontend/src/tests/adminUsersColdCalling.test.tsx`.
