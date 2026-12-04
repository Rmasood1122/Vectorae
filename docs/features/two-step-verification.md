# 2-step verification

**Routes** `app/api/two_step.py`, the `login` handler in `app/api/auth.py`, one block in
`app/api/admin.py`, step-up checks in `app/api/api_keys.py` and `app/api/oauth.py` ·
**Service** `app/services/two_step.py`; refresh enforcement in
`app/services/auth_sessions.py`; actions and labels in `app/services/security_audit.py`;
key rotation in `app/core/crypto.py` · **Schema** migration `0123_two_step_verification`
(five new tables) · **Screens** `frontend/src/components/settings/TwoStepSection.tsx`
(Settings, Security tab), `frontend/src/components/auth/TwoStepSignIn.tsx` (sign-in page),
`frontend/src/components/settings/TwoStepCodeFields.tsx` (API keys card, connector consent
page) · **Client** `frontend/src/lib/api/twoStep.ts` · **Tests** `tests/test_two_step.py`,
`tests/test_two_step_migration.py`, `frontend/src/tests/twoStep.test.tsx`,
`frontend/src/tests/twoStepApi.test.ts` · **Help** `docs/help-center/23-account-security.md`

**Status: built on an unmerged branch on 2026-12-04. Not deployed. Not exercised against
PostgreSQL, a real authenticator app, a real mailbox or a real phone (see "Unverified").**

## Why

Founder requirement (2026-12-04): "Add 2-step verification" with "all options — the user can
use any": authenticator app, email code and SMS code. Before this, a password was the only
thing between anyone and an account.

## Threat model, in plain words

What it is for: **someone else knows the password** (reused on a breached site, phished,
guessed). With 2-step verification on, the password alone no longer creates a session.

What it stops:

- signing in with a stolen password and nothing else;
- turning a stolen password into a standing credential: creating an API key or approving a
  connected assistant needs a current code too;
- guessing codes: five wrong codes end a sign-in attempt, ten within fifteen minutes pause
  the second step for the account for fifteen minutes, and both are database rows, so they
  hold when the Redis rate limiter is down (it fails open, ERRORS.md ERR-D5).

What it does **not** protect, stated here, in the help article and on the enable screen:

| Not protected | Why |
|---|---|
| **API keys that already exist** (`lpk_…`) | A key authenticates on its own and never meets the sign-in page. Existing keys keep working when 2-step is switched on. Revoke them to end them. |
| **Connected assistants that already exist** (Claude / ChatGPT connector sessions) | Same: a connector session renews through the OAuth token endpoint, not the sign-in page. Existing connections keep working. Disconnect them to end them. |
| **Devices already signed in** when 2-step is switched on | A product choice (below): they stay signed in. "Sign out everywhere else" ends them. |
| **An access token already issued** | Access tokens are stateless and live `JWT_ACCESS_TTL_SECONDS` (900 s by default). Signing a device out, an admin reset, or switching 2-step on cannot recall one; it stops when it expires, up to 15 minutes later. |
| **A stolen session** (malware on the device, a copied refresh token) | 2-step verification is checked at sign-in, not on every request. |
| **SMS codes against SIM swap** | A phone number can be moved to another SIM without the phone. SMS is the weakest method and costs money per message. |
| **Email codes against a compromised mailbox** | Whoever reads the mailbox reads the code, and can reset the password with the same mailbox. Email as a second factor is only as strong as that mailbox. |
| **An attacker who knows the password locking the owner out for 15 minutes at a time** | Ten wrong codes pause the second step for the whole account, the owner included. The pause is time-boxed and repeats only while the attacker keeps going. |
| **The administrator** | An admin can reset a user's 2-step verification. That is the recovery path, and it is also a way in for anyone who controls an admin account. It is audited and the user is emailed. |

## Data (migration `0123_two_step_verification`)

Five new tables, each `user_id → users.id ON DELETE CASCADE`. No existing table is touched,
so code that predates the migration is unaffected and an account with no row signs in
exactly as before.

| Table | Holds |
|---|---|
| `two_step_settings` | One row per account that started or finished enrolling. `secret_encrypted` (the authenticator secret, Fernet ciphertext), `pending_secret_encrypted` + `pending_secret_at` (a secret shown and not yet confirmed), `totp_last_step` (replay), `totp_enabled_at` / `email_enabled_at` / `sms_enabled_at`, `preferred_method`, and the lockout: `failed_attempts`, `failed_window_started_at`, `locked_until`. **No row, or no `*_enabled_at`, means 2-step is off.** |
| `two_step_recovery_codes` | `code_hash` (SHA-256 of the account id and the code), `used_at`. |
| `two_step_codes` | Emailed / texted codes: `purpose` (`login`, `enroll`, `action`), `method`, `binding`, `code_hash` (HMAC-SHA-256 keyed by the signing secret), `expires_at`, `attempts`, `consumed_at`. |
| `two_step_challenges` | A verified password waiting for the second step: `persistent` ("keep me signed in"), `attempts`, `sends`, `consumed_at`, `expires_at`. Not a session. |
| `two_step_session_grants` | Which sign-ins (`auth_sessions.family_id`) may renew themselves while 2-step is on, and why (`second_step` or `pre_existing`). |

**Why not reuse `phone_verification_codes`.** That table has no purpose column, and
`phone_verification._latest` treats the newest row per account as *the* code. A sign-in code
stored there would displace a pending phone-verification code (and the reverse), and adding a
purpose would mean changing a table and a service this change does not own. What **is**
reused is the sender: SMS codes go through `app/integrations/sms.py` (`send_sms`), to the
account's **verified** phone number, and the "is SMS configured" answer is
`identity.sms_transport_state()`. There is no second SMS sender.

**Secrets at rest.** The authenticator secret is encrypted with `app.core.crypto.encrypt`
(MultiFernet, `ENCRYPTION_KEY`). `crypto.rotate_all_secrets` rotated only
`integration_tokens`; it now also calls `two_step.rotate_secrets`, so
`POST /admin/rotate-encryption-key` re-encrypts both secret columns. Emailed and texted codes
are six digits, so a plain hash would be reversible by trying a million values; they are an
HMAC keyed by the signing secret (`SECRET_KEY`), as phone-verification codes are. Recovery
codes carry about 79 random bits and are stored as SHA-256, as API keys are.

**Export and erasure.** All five tables are in `account_export.OWNERSHIP` and in
`account_erasure.DELETED`. The export redacts `secret_encrypted`,
`pending_secret_encrypted` and every `code_hash`.

**Downgrade** drops the five tables: 2-step verification is switched off for every account
that had it on and their recovery codes are destroyed.

## Enrolment (`/auth/two-step/*`)

Every route is for the signed-in **person** (`request.state.actor`): a personal API key is
refused with 403 `two_step_api_key_refused`, and `/auth` is a personal prefix, so a
workspace header changes nothing. Each handler spends a rate-limit slot inside the handler
(M-22).

Starting any method needs the **account password**, re-entered (`400
two_step_password_incorrect`; 400, not 401, so the web client does not try to refresh). The
confirming call needs the code that the password-checked start produced, inside ten minutes.

- **Authenticator app.** `POST /auth/two-step/totp/start` returns, once, the base32 secret
  and an `otpauth://totp/Vectorae:<email>?secret=…&issuer=Vectorae` URI. The browser draws
  the QR code from that URI (`qrcode.react`); the secret is sent to no other service.
  `POST /auth/two-step/totp/confirm` needs a valid current code before anything is switched
  on, so a mis-scanned secret can never lock an account. The confirming code's time step is
  recorded, so it cannot also be used to sign in.
- **Email code.** `POST /auth/two-step/email/start` sends a code to the account's verified
  address; `…/email/confirm` switches it on. Refused with 409 `two_step_email_unavailable`
  when `EMAIL_PROVIDER` is `console` or empty (see "Codes and logs") or the address is not
  verified.
- **SMS code.** `POST /auth/two-step/sms/start` needs a verified phone number (409
  `two_step_phone_not_verified`) **and** an SMS transport that delivers (409
  `two_step_sms_not_configured`, "Text-message codes are not set up on this Vectorae
  deployment…"). With `SMS_PROVIDER=console` (the default) no code is ever "sent" to
  nobody: the route refuses, and the status route reports the method as unavailable so the
  button is disabled.
- **Recovery codes.** The first method switched on creates 10 single-use codes, returned
  once in that response. Only hashes are stored.
  `POST /auth/two-step/recovery-codes/regenerate` replaces the set.
- **Changing it.** Regenerate, `POST /auth/two-step/methods/{method}/disable` and
  `POST /auth/two-step/disable` each need the password **and** a valid second factor (any
  method that is on, or a recovery code). Removing the last method turns 2-step off.
  Turning it off deletes the settings row (the secret with it), every code, every recovery
  code, every challenge and every grant.
- `PUT /auth/two-step/preferred` picks the method the sign-in page offers first. It needs
  only the session: it changes no credential.
- `GET /auth/two-step` returns the status: which methods are on, whether each can be used
  here and why not, the masked destination, how many recovery codes are left. Never a
  secret.

**Existing sign-ins are not revoked** when 2-step is switched on. They receive a
`pre_existing` grant and keep working. The screen says so and points at "Sign out everywhere
else", which is the existing `POST /auth/sessions/revoke-others`.

## Sign-in

`POST /auth/login`, after the limiter, the network guard and the password check, asks
`two_step.start_challenge`.

- **2-step off:** unchanged. Same body, same cookie, same audit record
  (`test_without_two_step_the_login_response_is_unchanged`, and the sealed
  `tests/test_password_reset.py`).
- **2-step on:** **no `auth_sessions` row, no tokens, no cookie**, and no `auth.signed_in`
  record. The answer is 200
  `{"two_factor_required": true, "challenge": "<token>", "methods": [...], "preferred": "…"}`.
- **Wrong password:** the same 401 `invalid email or password`, byte for byte, for an
  account with 2-step, one without, and an address with no account. Whether 2-step is on
  is only learnt with the right password.

The **challenge** is an HS256 token with `typ = "two_step_challenge"`, the account id, the
moment the password was verified (`iat`) and a `jti` naming a `two_step_challenges` row.
`get_current_user` decodes with `typ = "access"` and `/auth/refresh` with `typ = "refresh"`,
so it is refused by both (tested), and an access or refresh token is refused as a
challenge. It lives 5 minutes, is single use (`consumed_at`, claimed atomically), dies
after 5 wrong codes, and dies if the password changes after it was issued. "Keep me signed
in" is stored on the row.

`POST /auth/login/2fa` (`challenge`, `method`, `code`) verifies the factor, **then** creates
the session with `auth_sessions.issue_session_tokens` exactly as `/auth/login` does, records
a `second_step` grant for it, writes the existing `auth.signed_in` record and
`auth.two_step_passed` with the method used, and answers what `/auth/login` answers.

`POST /auth/login/2fa/send` (`challenge`, `method` = `email` | `sms`) sends a code bound to
that challenge.

Refusals on both are 400 / 409 / 429 / 502 with `detail.error`, never 401.

### Code rules

| Rule | Value | Where |
|---|---|---|
| Digits | 6 | `CODE_DIGITS` |
| Authenticator window | current 30-second step, one before, one after | `TOTP_WINDOW_STEPS` |
| Authenticator replay | a step is accepted once; an older step is never accepted after a newer one (`totp_last_step`, claimed in one `UPDATE`) | `_totp_accept` |
| Emailed / texted code life | 10 minutes, single use, only the newest for a purpose | `CODE_TTL_SECONDS` |
| Comparison | `hmac.compare_digest`; every authenticator step is computed and compared, with no early exit | `_matching_step`, `_sent_code_accept` |
| Wrong codes per sign-in attempt | 5, then the challenge is dead | `CHALLENGE_MAX_ATTEMPTS` |
| Wrong guesses per sent code | 5 | `CODE_MAX_ATTEMPTS` |
| Account lockout | 10 wrong codes inside 15 minutes pause the second step for 15 minutes (429 `two_step_locked`, `retry_after`). Time-boxed; a right code is refused during the pause | `LOCK_THRESHOLD`, `LOCK_WINDOW_SECONDS`, `LOCK_SECONDS` |
| Resend cool-down | 60 seconds per purpose and method | `RESEND_COOLDOWN_SECONDS` |
| Codes sent per sign-in attempt | 5 | `CHALLENGE_MAX_SENDS` |
| Codes sent per account per hour | 10, email and SMS together | `SENDS_PER_HOUR` |
| Recovery code | single use (`used_at`, claimed in one `UPDATE`) | `_recovery_accept` |

The lockout and every cap above are database rows or counters updated in SQL. The Redis
limiter is an extra first line: `two_step_login` and `two_step_send` per network address,
`two_step_enrol` / `two_step_change` / `two_step_read` per person.

## Bypasses closed (each has a test in `tests/test_two_step.py`, class `TestBypasses`)

- **Legacy refresh tokens** (no `jti`, still exchanged while
  `AUTH_ACCEPT_LEGACY_REFRESH_TOKENS` is on) are refused for an account with 2-step on: such
  a token names no sign-in, so nothing can show it passed the second step.
- **`POST /auth/refresh`** works, for an account with 2-step on, only for a sign-in that has
  a grant: one created by `/auth/login/2fa`, or one that existed when 2-step was switched
  on. A session created any other way cannot renew. The grant is a row, not a timestamp
  comparison, so it does not depend on two clocks agreeing.
- **Sign-up** issues tokens as before: a new account has nothing enabled.
- **Password reset** leaves 2-step on. The reset signs out every session; the next sign-in
  needs the second step. A reset is not a way to turn 2-step off.
- **Creating an API key** and **approving a connector consent** need a fresh second factor
  when 2-step is on (below).

### Step-up

The simpler correct design was chosen: **a current code in the request**, not a "recently
verified" marker on the session. An access token names no session, so a marker would need a
new claim or a lookup on every request, and it would turn one stolen access token into a
window for minting standing credentials.

- `POST /me/api-keys` takes optional `two_step_code` and `two_step_method` (`totp`, `email`,
  `sms`, `recovery`; default: the preferred method). 2-step on and no code: 403
  `two_step_required` with `methods` and `preferred`. Wrong code: 400
  `two_step_code_invalid`.
- `POST /oauth/requests/{id}/decision` takes the same two fields, required to **approve**.
  Declining needs none.
- `POST /auth/two-step/code/send` (`method` = `email` | `sms`) sends the code for a step-up.
- Each passed or failed step-up is audited with which action it was for.

**Existing API keys and existing connector sessions keep working.** They are separate
credentials. Switching 2-step on does not revoke them and does not put a code in front of
them. An existing API key cannot create another key while 2-step is on (it has no code),
and it cannot read or change the 2-step settings.

## Recovery

- **Recovery codes** at the second step (`method: "recovery"`), and as the factor for any
  step-up.
- **Admin reset.** `POST /admin/users/{user_id}/two-step/reset` (`require_admin`; API keys
  refused there already) turns 2-step off for that user, revokes every session of that
  account (connector sessions included), emails the account, and writes
  `auth.two_step_admin_reset` with the administrator as `user_id` and the account as
  `owner_user_id`, so it appears in the account's Recent activity. 404 for an unknown user,
  409 `two_step_not_enabled` when there is nothing to reset. There is no admin screen for
  it yet: an operator calls the route.
- **Notices.** The account is emailed, with fixed wording and no code, when 2-step is
  switched on or off, a method is added or removed, recovery codes are regenerated, or an
  administrator resets it. A failed notice is logged and does not undo the change.

## Audit (`security_audit_events`, shown in Recent activity)

| Action | When | Shown details |
|---|---|---|
| `auth.two_step_method_enabled` / `…_method_disabled` | a method switched on / removed | `method` |
| `auth.two_step_disabled` | turned off by the person | `methods` |
| `auth.two_step_passed` | second step accepted at sign-in | `method` |
| `auth.two_step_challenge_failed` | wrong code at sign-in | `method`, `attempts_left` |
| `auth.two_step_recovery_code_used` | a recovery code was accepted | `remaining` |
| `auth.two_step_recovery_regenerated` | new recovery codes | none |
| `auth.two_step_admin_reset` | an administrator reset it | `methods`, `sessions_revoked` |
| `auth.two_step_step_up_passed` / `…_failed` | a code for a sensitive action | `action`, `method` |

No row carries a code, a secret, a recovery code or a phone number.

## Codes and logs

- Nothing in `app/services/two_step.py` or `app/api/two_step.py` logs a code, a secret, a
  recovery code or a challenge. Request bodies have no pydantic constraint on a password or
  a code, because FastAPI echoes a rejected value in the 422 (M-101).
- `email_sender.send_email` logs the recipient and the **subject**; the subject of a code
  email is fixed and carries no code.
- `EMAIL_PROVIDER=console` writes the whole message body to the log. That is outside this
  change, so the email method is **refused** on such a deployment rather than handing it a
  code. `SMS_PROVIDER=console` logs a masked number and no body, and is refused as "not
  configured".
- **Not controlled here:** what Resend, an SMTP relay or Twilio keep in their own logs, and
  an SMTP or HTTP debug level set by an operator.

## Screens

- **Settings › Security › 2-step verification**: status, the three methods with why one
  cannot be used, "Set up" (password, then QR code and manual key, or a sent code),
  recovery codes shown once with Copy, Download and an "I saved these codes" tick before
  Done, "Create new recovery codes", "Remove", "Make default", "Turn off". The paragraph
  under the heading states that existing devices stay signed in and that API keys and
  connected apps are separate credentials.
- **Sign-in page**: when the server asks for the second step, a code form with a method
  switcher, "Send code" with the cool-down on the button, "Use a recovery code", and the
  server's sentence for a wrong code, a lockout (with the wait) and an expired sign-in
  (back to the password step). One component serves the web app and the Android build;
  the transport (cookie or body) is chosen in `frontend/src/lib/api/client.ts`.
- **API keys card** and **connector consent page**: when the server answers
  `two_step_required`, the same code fields appear.
- Inputs are labelled, use `autocomplete="one-time-code"`, errors use `role="alert"`.
  Nothing secret is written to `localStorage` or `sessionStorage`; state is dropped on
  `SESSION_ENDED_EVENT` (M-105).

## Choices a founder can change

Each is one constant in `app/services/two_step.py` unless stated.

| Choice made | Alternative |
|---|---|
| Opt-in per account; nobody is required to use it | Require it for admins, or for everyone (needs an enrolment-on-next-sign-in flow that does not exist) |
| Existing sign-ins survive switching it on | Revoke the others on enable |
| Existing API keys and connectors survive | Revoke them on enable, or require a code to keep them |
| Password on *start* of enrolment; the confirming call is bound to that start for 10 minutes | Password on both calls |
| Step-up is a code in the request | A "verified in the last N minutes" marker |
| Email and SMS are full second factors | Offer them only as backup to an authenticator app |
| Email method refused when the mail transport is `console` | Allow it in development |
| 10 recovery codes of about 79 bits | Another count or length |
| Lockout 10 wrong codes / 15 min → 15 min pause | Other numbers; or no account-wide pause (removes the 15-minute lock-out an attacker with the password can cause) |
| 10 sent codes per account per hour | A lower SMS-only cap, since each SMS costs money |
| Admin reset revokes connector sessions too | Web sessions only |
| An admin can reset any user, admins included, with no second admin | Two-person rule |

## Limitations

- **SDK and scripts.** `sdk/src/clienthunter/client.py` signs in with `/auth/login` and was
  not changed: for an account with 2-step on it receives the challenge shape and no tokens.
  Use an API key, or call `/auth/login/2fa`. Recorded in `API_CONTRACTS.md` §7.
- **No admin screen** for the reset route, and no admin view of who has 2-step on.
- **No "trusted device".** Every password sign-in asks for a code.
- **Grant after session.** `/auth/login/2fa` creates the session, then the grant, in two
  commits. A crash between them leaves a session that cannot be renewed (it fails closed;
  the person signs in again).
- **Lost SMS transport.** An account whose only method is SMS, on a deployment whose SMS
  transport is later removed, can sign in only with a recovery code or after an admin
  reset.
- **Phone number changes.** SMS codes go to `users.phone_number` as it is at send time.
  Nothing in the product lets a verified number be changed today; if that is added, it must
  ask for the second factor.
- **Housekeeping is opportunistic.** Expired challenges are deleted when the account next
  starts one, old code rows when it next asks for a code. There is no sweep job.
- **Timing.** `/auth/login` does one more read for an account with the right password. The
  wrong-password path is unchanged.
- **`ARCHITECTURE.md` §8** hard-codes a count of public operations; it was corrected to the
  generated inventory's count on 2026-12-04 and will drift again (M-64).

## Unverified

- **PostgreSQL.** The offline suite is SQLite. The atomic claims are plain `UPDATE … WHERE`
  statements and the migration uses no dialect-specific DDL, but neither has been run on
  PostgreSQL, and concurrency (two requests with the same code at once) has not been
  exercised on any database.
- **A real authenticator app.** The code generator is tested against the RFC 6238
  Appendix B SHA-1 vectors. No QR code from this build has been scanned with a phone.
- **Real delivery.** No code has been sent through Resend, SMTP or Twilio; tests use the
  in-memory transports (R-S6).
- **A browser against a deployed API**, the Android build included.
- **Legal / policy text.** `docs/PRIVACY_POLICY.md` was not changed. Whether using the
  verified phone number and the account email for sign-in codes needs a line there is a
  founder + lawyer question.
