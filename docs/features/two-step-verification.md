# 2-step verification

**Routes** `app/api/two_step.py`, the `login` and `change_password` handlers in
`app/api/auth.py`, one block in `app/api/admin.py`, step-up checks in `app/api/api_keys.py`,
`app/api/oauth.py` and `app/api/workspaces.py` ·
**Service** `app/services/two_step.py`; refresh enforcement in
`app/services/auth_sessions.py`; actions and labels in `app/services/security_audit.py`;
key rotation in `app/core/crypto.py` · **Schema** migration `0123_two_step_verification`
(five new tables) · **Screens** `frontend/src/components/settings/TwoStepSection.tsx`
(Settings, Security tab), `frontend/src/components/auth/TwoStepSignIn.tsx` (sign-in page),
`frontend/src/components/settings/TwoStepCodeFields.tsx` (API keys card, connector consent
page, Team page, Profile page) · **Client** `frontend/src/lib/api/twoStep.ts` · **Tests**
`tests/test_two_step.py`, `tests/test_two_step_hardening.py` (the security review's findings
and the mutants it left alive), `tests/test_two_step_migration.py`,
`frontend/src/tests/twoStep.test.tsx`, `frontend/src/tests/twoStepApi.test.ts`,
`frontend/src/tests/teamStepUp.test.tsx` · **Help** `docs/help-center/23-account-security.md`

**Status: built on an unmerged branch on 2026-12-04. Not deployed. Not exercised against
PostgreSQL, a real authenticator app, a real mailbox or a real phone (see "Unverified").**

**Security review, 2026-12-04: the first build FAILED an independent review** (one High, five
Medium, six Low findings, and ten protections whose removal no test noticed). This document
describes the feature as it is after those findings were fixed; the section "Security review"
near the end lists each finding and what changed. A re-review the same day found two more
(N1 and N2 in that table; `tests/test_account_security.py` (TestAnEndedSignInEndsNothing),
`tests/test_two_step_hardening.py` (test_n2_an_attacker_rotating_addresses_stops_at_the_base_cap)),
fixed in commit `51f4b96`. The build after those two fixes has not been reviewed again.

## Why

Founder requirement (2026-12-04): "Add 2-step verification" with "all options — the user can
use any": authenticator app, email code and SMS code. Before this, a password was the only
thing between anyone and an account.

## Threat model, in plain words

What it is for: **someone else knows the password** (reused on a breached site, phished,
guessed). With 2-step verification on, the password alone no longer creates a session.

What it stops:

- signing in with a stolen password and nothing else;
- **a stolen password plus a device that was already signed in**: switching 2-step on ends
  every other sign-in of the account, and once it is on, nothing about it can be changed
  with the password alone -- adding a method, changing the default one, new recovery codes,
  removing a method and turning it off all need a current second factor;
- turning a stolen password into a standing credential or standing access: creating an API
  key, approving a connected assistant, inviting someone to the workspace, changing a
  member's role and changing the password each need a current code too;
- guessing codes: five wrong codes end a sign-in attempt, ten within fifteen minutes pause
  the second step for fifteen minutes, and every such count is a database row updated by a
  conditional `UPDATE` **before** the code is looked at, so it holds when the Redis rate
  limiter is down (it fails open, ERRORS.md ERR-D5) and when two requests race.

What it does **not** protect, stated here, in the help article and on the enable screen:

| Not protected | Why |
|---|---|
| **API keys that already exist** (`lpk_…`) | A key authenticates on its own and never meets the sign-in page. Existing keys keep working when 2-step is switched on and are **not revoked** (a product choice, below); the enable screen says so and links to the key list. Revoke them to end them. While 2-step is on a key cannot mint another key, invite, change a role or change the password. |
| **A connected assistant approved after 2-step is on** | Approving it needs a code once. After that its session renews through the OAuth token endpoint without one, until it is disconnected. (Connector sessions that existed **before** 2-step was switched on are ended at that moment, with every other sign-in.) |
| **An access token already issued** | Access tokens are stateless and live `JWT_ACCESS_TTL_SECONDS` (900 s by default). Switching 2-step on, signing a device out or an admin reset cannot recall one: a web or app access token that was already issued keeps working until it expires, up to 15 minutes later. It cannot be renewed, and it cannot change 2-step, mint a key, invite or change the password (all need a factor). It **can** do everything else the account can do for those minutes. A connector's access token is checked against its session on every call and stops at once. |
| **A stolen session** (malware on the device, a copied refresh token of a sign-in that passed the second step) | 2-step verification is checked at sign-in and on the listed step-ups, not on every request. |
| **Settings that are not stepped up** | Webhook targets, share links, sending mailboxes, device registration for push, send pre-authorisation and everything else a signed-in session may do. See "Step-up" for the list and why each is as it is. |
| **SMS codes against SIM swap** | A phone number can be moved to another SIM without the phone. SMS is the weakest method and costs money per message. |
| **Email codes against a compromised mailbox** | Whoever reads the mailbox reads the code, and can reset the password with the same mailbox. Email as a second factor is only as strong as that mailbox. |
| **An attacker who knows the password locking the owner out of signing in for 15 minutes at a time** | Ten wrong codes **at sign-in** pause the sign-in second step for the account, the owner included. Reaching it needs the password. The pause is time-boxed, repeats only while the attacker keeps going, and the owner is emailed after the third wrong code. A stolen session or API key **cannot** cause it: wrong codes on step-ups are counted separately and an API key never gets to guess. |
| **An attacker who knows the password spending the hourly allowance of emailed codes** | Bounded, not prevented: see "Code rules". An attacker stops at the base allowance of 10 whatever addresses they use, because the reserve past it goes only to an address the account signed in from **with its second step** in the last 90 days (`app/services/two_step.py` (_known_address)). The owner on such an address still gets a code; the owner on an address they never signed in from uses an authenticator app or a recovery code, or waits up to an hour. |
| **The administrator** | An admin can reset a user's 2-step verification. That is the recovery path, and it is also a way in for anyone who controls an admin account. It is audited and the user is emailed. |

## Data (migration `0123_two_step_verification`)

Five new tables, each `user_id → users.id ON DELETE CASCADE`. No existing table is touched,
so code that predates the migration is unaffected and an account with no row signs in
exactly as before.

| Table | Holds |
|---|---|
| `two_step_settings` | One row per account that started or finished enrolling. `secret_encrypted` (the authenticator secret, Fernet ciphertext), `pending_secret_encrypted` + `pending_secret_at` (a secret shown and not yet confirmed), `totp_last_step` (replay), `totp_enabled_at` / `email_enabled_at` / `sms_enabled_at`, `preferred_method`, the **sign-in** lockout (`failed_attempts`, `failed_window_started_at`, `locked_until`), the separate **step-up** lockout (`step_up_failed_attempts`, `step_up_window_started_at`, `step_up_locked_until`) and `failure_notice_sent_at` (when the account was last emailed about wrong codes). **No row, or no `*_enabled_at`, means 2-step is off.** |
| `two_step_recovery_codes` | `code_hash` (SHA-256 of the account id and the code), `used_at`. |
| `two_step_codes` | Emailed / texted codes: `purpose` (`login`, `enroll`, `action`), `method`, `binding`, `code_hash` (HMAC-SHA-256 keyed by the signing secret), `expires_at`, `attempts`, `consumed_at`, and `ip` (the network address a **sign-in** code was asked from; only counted, never shown; null for codes asked for while signed in). |
| `two_step_challenges` | A verified password waiting for the second step: `persistent` ("keep me signed in"), `attempts`, `sends`, `consumed_at`, `expires_at`. Not a session. |
| `two_step_session_grants` | Which sign-ins (`auth_sessions.family_id`) may renew themselves while 2-step is on, and why: `second_step` (it passed the second step) or `enrolled_here` (it is the one sign-in that switched 2-step on). |

**Why not reuse `phone_verification_codes`.** That table has no purpose column, and
`phone_verification._latest` treats the newest row per account as *the* code. A sign-in code
stored there would displace a pending phone-verification code (and the reverse), and adding a
purpose would mean changing a table and a service this change does not own. What **is**
reused is the sender: SMS codes go through `app/integrations/sms.py` (`send_sms`), to the
account's **verified** phone number, and the "is SMS configured" answer is
`identity.sms_transport_state()`. There is no second SMS sender.

**Secrets at rest.** The authenticator secret is encrypted with `app.core.crypto.encrypt`
(MultiFernet, `ENCRYPTION_KEY`). `crypto.rotate_all_secrets`
(`POST /admin/rotate-encryption-key`) re-encrypts every column listed in
`app/core/crypto.py` (ENCRYPTED_COLUMNS), and the two secret columns here are in that list
(`app/core/crypto.py` (two_step_settings)), so they get the same dry run, "already current"
check and per-row report as every other column; `ROTATED_ELSEWHERE` in that module is empty.
`two_step.rotate_secrets` still exists and nothing calls it
(`grep -rn rotate_secrets app scripts tests` finds its definition and one comment). On
`master` before this branch the rotation covered `integration_tokens` only (GAP-SEC-03).
Emailed and texted codes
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

**Only the very first enrolment is password-only.** Starting a method needs the **account
password**, re-entered (`400 two_step_password_incorrect`; 400, not 401, so the web client
does not try to refresh). **Once any method is on**, starting another one also needs a valid
**existing** second factor or a recovery code, sent as `two_step_code` (and optionally
`two_step_method`) in the same request: 403 `two_step_required` without it, 400
`two_step_code_invalid` for a wrong one, counted towards the step-up lock. The same proof
(`two_step.step_up(..., must_be_enabled=True)`) guards every other change. Why: with the
password alone, whoever knew it and held any live session -- one from before 2-step was
switched on, or a stolen access token -- could enrol an authenticator of their own, sign in
with it and turn 2-step off (security review H1).

The confirming call needs the code that the proved start produced, inside ten minutes. An
enrolment that was **started while 2-step was off** cannot be finished after it is on: when
the first method is switched on, every other half-finished enrolment is discarded (the
pending authenticator key is deleted, pending emailed and texted enrolment codes are
expired).

**A phone number verified after 2-step is on does not become a factor by itself.**
`/onboarding/phone/send` and `/onboarding/phone/verify` need only a session, so SMS enrolment
is behind the same proof as any other added method. (`/onboarding/phone/send` refuses an
account whose phone is already verified, so the number an enabled SMS method sends to cannot
be swapped through it.)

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
- **Changing it.** Regenerate, `POST /auth/two-step/methods/{method}/disable`,
  `PUT /auth/two-step/preferred` and `POST /auth/two-step/disable` each need the password
  **and** a valid second factor (any method that is on, or a recovery code). Removing the
  last method turns 2-step off. Turning it off deletes the settings row (the secret with
  it), every code, every recovery code, every challenge and every grant.
- `GET /auth/two-step` returns the status: which methods are on, whether each can be used
  here and why not, the masked destination, how many recovery codes are left, and the two
  locks (`locked_until` for step-ups on signed-in devices, `sign_in_locked_until` for the
  sign-in second step). Never a secret.

### Switching it on ends every other sign-in

*Project-manager decision, 2026-12-04, after security review M1. Founder-changeable: see
"Choices a founder can change".*

When the **first** method is switched on, every **other** refresh-token family of the account
is revoked -- web, mobile and connector sessions -- with `revoked_reason = two_step_enabled`,
and the one sign-in that switched it on is the only one given a grant (`enrolled_here`). A
session that existed before never met the second step, so it must not go on renewing itself:
before this fix it did, for ever, which is what made H1 reachable.

- **Which sign-in is "this one"** is read exactly as `POST /auth/sessions/revoke-others`
  reads it (`app/api/account_security.py` `current_family`): the refresh cookie beside
  `X-Auth-Transport: cookie` (web), or `refresh_token` in the request body (native app, SDK).
  It must be a live, non-connector session of this account.
- **If it cannot be identified, nothing is guessed:** the start and the confirm both answer
  409 `two_step_session_unknown`, before a key is shown or a code is sent or used. The
  caller is neither signed out nor left with every session alive.
- The answer of the first enable carries `other_sign_ins_ended` (a count). The enable screen
  says, before the password is typed and again beside the recovery codes, that other devices
  and connected apps were signed out and must sign in again, and that **API keys were not
  signed out**, with a link to the API keys list. The notification email says the same.
- **API keys are not revoked.** They are separate credentials (see the threat-model table).
- A **pre-session refresh token** (no `jti`; see "Bypasses closed") names no session row to
  revoke. The enable writes `auth.two_step_others_signed_out`, and
  `auth_sessions.legacy_token_ended` refuses any pre-session token issued before the newest
  such row -- including after 2-step is later turned off again.
- An access token already held by another device lives out its lifetime (threat-model table).
- Adding a second method signs nobody out.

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
  account with 2-step, one without, a suspended one and an address with no account. Whether
  2-step is on, and whether the account is suspended, is only learnt with the right password.
- **The same work on every refused path** (security review M3). An address with no account,
  or with no password yet, is checked against a dummy PBKDF2 hash computed once at import
  with the real algorithm and iteration count (`auth.verify_login_password`), so the
  response time no longer says which addresses have accounts. The failed-sign-in record is
  written on both paths too (`account_security.note_failed_sign_in`): for an unknown address
  it is one coalesced row per window that names no account and keeps no email address, IP or
  device. Asserted by counting calls, not by timing.
- **Suspended or erased account** (security review M2): refused **after** the password is
  verified, with the 403 `account suspended` (or the erased account's 401) that
  `/auth/refresh` gives the same account (`auth_sessions._live_user`). No session row, no
  tokens, no challenge, no emailed or texted code, no `auth.signed_in` record. An account
  suspended between the password and the code gets the same 403 from `/auth/login/2fa` and
  `/auth/login/2fa/send`.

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
that challenge. A code asked for on one challenge does not expire the code sent for
another: anyone who knows the password can start a challenge, and before this fix that
cancelled the code the owner was typing.

Refusals on both are 400 / 409 / 429 / 502 with `detail.error`, never 401 -- except the
suspended account's plain 403 `account suspended`.

### Code rules

| Rule | Value | Where |
|---|---|---|
| Digits | 6 | `CODE_DIGITS` |
| Authenticator window | current 30-second step, one before, one after | `TOTP_WINDOW_STEPS` |
| Authenticator replay | a step is accepted once; an older step is never accepted after a newer one (`totp_last_step`, claimed in one `UPDATE`) | `_totp_accept` |
| Emailed / texted code life | 10 minutes, single use, only the newest for a purpose | `CODE_TTL_SECONDS` |
| Comparison | `hmac.compare_digest`; every authenticator step is computed and compared, with no early exit | `_matching_step`, `_sent_code_accept` |
| Wrong codes per sign-in attempt | 5, then the challenge is dead | `CHALLENGE_MAX_ATTEMPTS` |
| Guesses per sent code | 5 | `CODE_MAX_ATTEMPTS` |
| Sign-in lock | 10 wrong codes **at sign-in** inside 15 minutes pause the sign-in second step for 15 minutes (429 `two_step_locked`, `retry_after`). Time-boxed; a right code is refused during the pause. Counted on `failed_attempts` / `locked_until` | `LOCK_THRESHOLD`, `LOCK_WINDOW_SECONDS`, `LOCK_SECONDS` |
| Step-up lock | The same three numbers, counted **separately** on `step_up_failed_attempts` / `step_up_locked_until`, for wrong codes on a step-up or an enrolment confirm made with a signed-in session. It pauses step-ups; it never pauses sign-in, and the sign-in lock never pauses step-ups | `lock_scope`, `_LOCK_COLUMNS` |
| Failure notice | When the wrong codes in the current window reach 3, the account is emailed once per hour, fixed wording, no code | `FAILURE_NOTICE_THRESHOLD`, `FAILURE_NOTICE_WINDOW_SECONDS` |
| Resend cool-down | 60 seconds per purpose, method and binding (a sign-in code's binding is its challenge) | `RESEND_COOLDOWN_SECONDS` |
| Codes sent per sign-in attempt | 5 | `CHALLENGE_MAX_SENDS` |
| Codes sent per account per hour | 10, email and SMS together | `SENDS_PER_HOUR` |
| Reserve for sign-in codes | Past the 10, a **sign-in** code is still sent only when it is asked for from a **known** network address: one stored on an `auth_sessions` row (not a connector's) created in the last 90 days whose sign-in holds a `two_step_session_grants` row for this account. Each known address gets 2 sign-in codes an hour past the 10, and the account never gets more than 20 codes an hour in all. No address, the `unknown` bucket, an address that was never signed in from, and codes asked for while signed in get no reserve | `_known_address`, `KNOWN_ADDRESS_DAYS`, `SENDS_RESERVED_PER_ADDRESS`, `SENDS_PER_HOUR_CEILING`, `_send_cap_reached` |
| Recovery code | single use (`used_at`, claimed in one `UPDATE`) | `_recovery_accept` |

**Every limit is counted before the code is looked at, atomically** (security review L1). The
first build read a count, compared it, verified the code and then incremented -- so two
requests that read the same row could both guess. Now each guess is reserved by one
conditional `UPDATE … SET n = n + 1 WHERE n < limit` (`_reserve_attempt` for the two locks,
and the same shape for a challenge's attempts, a sent code's attempts and a challenge's
sends); a request whose `UPDATE` matches no row gets no guess. A reserved guess that turns
out not to be one (the code had expired, the account was locked) is given back. This is
atomic on SQLite and PostgreSQL alike; `SELECT … FOR UPDATE` was not used because SQLite
ignores it, so the offline suite could not have tested it.

**Which lock counts what.** Sign-in (`/auth/login/2fa`) is the only thing that counts on the
sign-in lock, and it needs the password. Everything done with a signed-in session -- API-key
creation, connector consent, invitations, role changes, a password change, every change to
2-step, an enrolment confirm -- counts on the step-up lock. There is one step-up counter per
**account**, not per session: an access token names no session (it carries `sub`, `typ`,
`iat`, `exp` only), so a per-session counter cannot be keyed. Consequence: a stolen session
can pause the account's step-ups for 15 minutes at a time. It cannot pause sign-in.
A personal API key never reaches either counter: with 2-step on it is refused **before**
`step_up` on key creation, invitations, role changes and a password change.

**The reserve, and what it does not do.** Someone who knows the password can start sign-in
challenges and ask for codes. Without a reserve, ten such requests left the owner with no
emailed code for an hour (security review L3). The first fix kept two codes an hour for
*every* address with few codes this hour; the address is `request.client.host` as the proxy
chain reports it (`app/core/rate_limiting.py` (client_ip)), so a caller who rotated addresses
collected the whole ceiling of 20 and the owner was refused for an hour (re-review N2).
Now `_send_cap_reached` looks at nothing but the count below `SENDS_PER_HOUR`, and past it
sends only a **sign-in** code to an address `_known_address` accepts: an `auth_sessions.ip`
of this account, on a non-connector row created within `KNOWN_ADDRESS_DAYS` (90), whose
family has a `two_step_session_grants` row of this account. A grant is written only for a
sign-in that passed the second step or for the one that switched 2-step on, so a password
alone cannot make an address known. Asserted by the `test_n2_*` tests in
`tests/test_two_step_hardening.py` (class `TestL3SendingCannotBeTurnedOnTheOwner`).

**Residual, as the code is today:**

- **A forged address that is also a known one.** The address is whatever the proxy chain
  reports. A caller who has the password, can choose the reported address and knows an
  address the owner signed in from can take that address's two reserved codes an hour; with
  enough known addresses the account ceiling of 20 is reachable again. Nothing in
  `_known_address` can tell the owner from someone presenting the owner's address.
- **The owner on an address they never signed in from** (a new network, a new phone
  connection) is refused once the 10 are spent, until the oldest of them is an hour old:
  429 `two_step_send_limit` with `retry_after`, at most an hour
  (`test_n2_the_owner_on_a_brand_new_address_is_refused_after_the_cap`).
- **The hourly cap is not atomic.** `_send_cap_reached` counts `two_step_codes` rows and
  `_issue_code` inserts the new row afterwards; it is not one conditional `UPDATE`, unlike
  the guess limits below. Two requests that count at the same moment can both be sent, so
  the 10 and the 20 can each be passed by the number of requests in flight. The per-challenge
  send count (`CHALLENGE_MAX_SENDS`) and the resend cool-down are checked separately.

The authenticator app and recovery codes are not sent, so no send cap affects them.

The locks and every cap above are database rows or counters updated in SQL. The Redis
limiter is an extra first line: `two_step_login` and `two_step_send` per network address,
`two_step_enrol` / `two_step_change` / `two_step_read` per person, `admin_two_step_reset`
per administrator.

## Bypasses closed (each has a test in `tests/test_two_step.py`, class `TestBypasses`)

- **Legacy refresh tokens** (no `jti`, still exchanged while
  `AUTH_ACCEPT_LEGACY_REFRESH_TOKENS` is on) are refused for an account with 2-step on: such
  a token names no sign-in, so nothing can show it passed the second step. One issued before
  2-step was switched on (or before an admin reset, or before "sign out everywhere else")
  stays refused afterwards as well (`auth_sessions.legacy_token_ended`).
- **`POST /auth/refresh`** works, for an account with 2-step on, only for a sign-in that has
  a grant: one created by `/auth/login/2fa`, or the one that switched 2-step on. A session
  created any other way cannot renew. The grant is a row, not a timestamp comparison, so it
  does not depend on two clocks agreeing, and it counts only for the account it was given to.
- **The rotation grace window** (two tabs refreshing at once: the late one gets an access
  token and no refresh token for 30 seconds) no longer outlives the sign-in. Once any session
  of the family has been ended for a reason other than rotation -- a logout, "sign out
  everywhere else", 2-step switched on, a reuse detection -- the late copy gets 401
  (`auth_sessions.family_ended`).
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

Every route below takes optional `two_step_code` and `two_step_method` (`totp`, `email`,
`sms`, `recovery`; default: the preferred method). With 2-step on and no code: 403
`two_step_required` with `methods` and `preferred`. Wrong code: 400 `two_step_code_invalid`,
counted on the step-up lock. With 2-step off the fields are ignored and nothing changes.
`POST /auth/two-step/code/send` (`method` = `email` | `sms`) sends the code for a step-up.
Each passed or failed step-up is audited with which action it was for.

**Routes that create a standing credential or grant standing access -- with a step-up:**

| Route | What it grants | Notes |
|---|---|---|
| `POST /me/api-keys` | a key that acts as the account and never meets the sign-in page | An API key is refused (403 `two_step_api_key_refused`) **before** `step_up`: a key must not mint keys, and must not get to guess codes |
| `POST /oauth/requests/{id}/decision` (approve) | a connector session that renews by itself | Declining needs no code |
| `POST /workspaces/current/invitations` | another account gets standing access to this workspace's data | The **inviter's** 2-step. API key refused first |
| `PATCH /workspaces/current/members/{user_id}` | raises (or changes) what a member may do | The **changer's** 2-step. API key refused first |
| `POST /auth/change-password` | whoever sets the password owns the account | The current password alone was enough before. API key refused first. The sealed password-**reset** test is about the emailed-link route, which is unchanged |
| `POST /admin/users/{id}/two-step/reset` | removes someone's second factor | The **administrator's own** code when the administrator has 2-step on; rate limited per administrator inside the handler |
| `POST /admin/rotate-encryption-key` (the dry run too) | re-encrypts every stored secret | The **administrator's own** code when the administrator has 2-step on, checked before anything is read (`app/api/admin.py` (rotate_encryption_key), action `admin_rotate_encryption_key`). `GET /admin/encryption-key/preflight` is read-only and asks for none |
| `POST /auth/two-step/{totp,email,sms}/start` once 2-step is on, `PUT /auth/two-step/preferred`, `…/recovery-codes/regenerate`, `…/methods/{m}/disable`, `…/disable` | the second factor itself | Password **and** factor |

**Routes that grant something lasting and have NO step-up, and why.** These were enumerated
for security review M4/L4. None of them is in a file this change owned; each is listed with
what a signed-in attacker gets from it, so the gap is on the record rather than implied away.

| Route | What it grants | Why no step-up here |
|---|---|---|
| `POST /auth/password-reset/confirm` | a new password | Unauthenticated by design: possession of the mailbox is the proof. It leaves 2-step **on**, so the reset alone signs nobody in |
| `POST /workspaces/invitations/accept` | the **accepting** account joins a workspace | It gives the caller access to someone else's data, not the reverse; the inviter's step-up is the gate |
| `DELETE …/members/{id}`, `DELETE …/invitations/{id}`, `DELETE /me/api-keys/{id}`, `DELETE /auth/sessions/{id}`, `POST /auth/sessions/revoke-others`, connector disconnect | removes access | Reducing access is never stepped up: it must stay easy for the owner to do in a hurry. The two `/auth/sessions` routes ask for no code, but since re-review N1 they answer 409 `current_session_unknown` unless the request names a **live** sign-in of the caller, by the refresh cookie or `refresh_token` in the body (`app/services/account_security.py` (live_sign_in)); `DELETE /auth/sessions/{id}` on a sign-in that is already over still answers 200 `already_ended` |
| `POST /me/data-export`, `DELETE /me` | a one-off copy of the data / deletion | Password re-entered; not a standing credential. **Not** stepped up: an attacker with the password and a live session can export once. Open |
| `POST /webhooks/targets`, `POST /webhooks/outbound/register` | events about the account's leads and replies are POSTed to a URL of the caller's choosing, with a signing secret, until removed | **Open gap.** This is standing data egress. Not changed here (`app/api/webhook_targets.py` is outside this change) |
| `POST /share-links` | anyone with the link reads what it shares until it is revoked | **Open gap**, same reason (`app/api/share_links.py`) |
| `POST /smtp-accounts`, `PATCH /smtp-accounts/{id}` (password set) | Vectorae sends the account's outreach through a mailbox the caller names | Gives Vectorae a credential, not the caller one; but it does let an attacker route the account's mail through their mailbox. **Open** (`app/api/smtp_accounts.py`) |
| `POST /devices/register` | push notifications about the account go to the caller's device | **Open** (`app/api/devices.py`) |
| `POST /send-approval/pre-authorize` | standing approval for sends | A send-compliance control with its own rules; **open** as a 2-step question |
| Provider OAuth connects (`/integrations/*/auth-url` + callback) | Vectorae gets access to the caller's Gmail, CRM or calendar | The grant runs towards Vectorae and is proved at the provider. Open only in the sense that an attacker could connect **their** mailbox |
| `PUT /integrations/slack/channel` (and the Slack connect, `/integrations/slack/auth-url` + callback) | notifications about the account's leads and replies are posted to a Slack channel the caller picks, until changed | **Open gap**: standing egress (`app/api/slack_integration.py` has no reference to 2-step) |
| `GET /integrations/hubspot/auth-url`, `GET /integrations/salesforce/auth-url` (+ callbacks), `PUT /integrations/{hubspot,salesforce}/settings`, `POST /integrations/{hubspot,salesforce}/sync` | the account's leads are synced **outward** to a CRM the caller connected, and keep syncing | **Open gap**: standing egress of lead data to a CRM an attacker controls (`app/api/crm_integrations.py`) |
| `POST /clients`, `POST /clients/{client_id}/domains` | a client workspace, and a sending domain reserved for it: the first domain added restricts that client's campaigns to it | **Open gap**: standing change to who the account sends as and from where; manager-only, no code (`app/api/client_workspaces.py`) |
| `PUT /admin/integrations/{provider}` | the deployment's system credential for a provider: every account's calls to that provider then run on the credential the caller set | **Open gap**: `require_admin` only, no code even when the administrator has 2-step on (`app/api/admin_integrations.py`) |
| `PATCH /workspaces/current`, `PUT /workspaces/current/branding` (custom domain, white label) | changes how the workspace presents itself | Owner-only; no credential or access is created |
| `POST /oauth/register` | an OAuth client record | Anonymous by RFC 7591; it grants nothing until a signed-in person approves it, which is stepped up |

There is **no change-email route**: `PATCH /auth/me` writes the name, postal address and time
zone only. If one is added it must be stepped up -- the email address is the email factor's
destination and the password-reset destination.

**Existing API keys keep working; existing connector sessions do not.** Switching 2-step on
does not revoke an API key and does not put a code in front of one. An existing API key
cannot create another key, invite, change a role or change the password while 2-step is on,
and it cannot read or change the 2-step settings. Connector sessions that existed when 2-step
was switched on are ended with every other sign-in; approving one again needs a code.

## Recovery

- **Recovery codes** at the second step (`method: "recovery"`), and as the factor for any
  step-up.
- **Admin reset.** `POST /admin/users/{user_id}/two-step/reset` (`require_admin`; API keys
  refused there already) turns 2-step off for that user, revokes every session of that
  account (connector sessions included), emails the account, and writes
  `auth.two_step_admin_reset` with the administrator as `user_id` and the account as
  `owner_user_id`, so it appears in the account's Recent activity -- shown there as "By a
  Vectorae administrator", never with the administrator's name, address or device
  (`docs/features/account-security-view.md`). 404 for an unknown user, 409
  `two_step_not_enabled` when there is nothing to reset. It is rate limited per administrator
  inside the handler (`admin_two_step_reset`, `RATE_LIMIT_AUTH`), and an administrator who
  has 2-step on must send their **own** current code (`two_step_code` in the body; 403
  `two_step_required` without it): a stolen administrator session must not be able to strip
  second factors. An administrator without 2-step is not asked. There is no admin screen for
  it yet: an operator calls the route.
- **Notices.** The account is emailed, with fixed wording and no code, when 2-step is
  switched on (the email says every other device and connected app was signed out and that
  API keys were not changed) or off, a method is added or removed, recovery codes are
  regenerated, an administrator resets it, or wrong codes add up (three in the current
  window, at most one such email an hour; the sign-in wording says someone has the
  password). A failed notice is logged and does not undo the change or alter the answer.

## Audit (`security_audit_events`, shown in Recent activity)

| Action | When | Shown details |
|---|---|---|
| `auth.two_step_method_enabled` / `…_method_disabled` | a method switched on / removed | `method` |
| `auth.two_step_others_signed_out` | the first method was switched on and every other sign-in was ended | `sign_ins_ended` |
| `auth.two_step_disabled` | turned off by the person | `methods` |
| `auth.two_step_passed` | second step accepted at sign-in | `method` |
| `auth.two_step_challenge_failed` | wrong code at sign-in | `method`, `attempts_left` |
| `auth.two_step_recovery_code_used` | a recovery code was accepted | `remaining` |
| `auth.two_step_recovery_regenerated` | new recovery codes | none |
| `auth.two_step_admin_reset` | an administrator reset it | `methods`, `sessions_revoked` |
| `auth.two_step_step_up_passed` / `…_failed` | a code for a sensitive action | `action` (`api_key_create`, `connector_consent`, `workspace_invite`, `workspace_role_change`, `password_change`, `admin_two_step_reset`, `method_add`, `preferred_change`, `recovery_codes_regenerate`, `method_remove`, `disable`), `method` |

No row carries a code, a secret, a recovery code or a phone number.

## Codes and logs

- Nothing in `app/services/two_step.py` or `app/api/two_step.py` logs a code, a secret, a
  recovery code or a challenge. Request bodies have no pydantic constraint on a password or
  a code, because FastAPI echoes a rejected value in the 422 (M-101).
- `email_sender.send_email` logs the provider, a keyed reference to the recipient
  (`app/services/email_sender.py` (recipient_ref)) and the message id: no address, no
  subject, no body (GAP-SEC-01; `tests/test_email_sender_logging.py`). The subject of a code
  email is fixed and carries no code in any case.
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
  under the heading states that switching it on signs out every other device and connected
  app, and that API keys are not signed out, with a link to the API keys list
  (Settings › Integrations). The first "Set up" form repeats it before the password is
  typed; the recovery-codes step says how many were signed out. Once a method is on, "Set
  up" for another and "Make default" ask for the password and a current code. The status
  line names which of the two locks is running.
- **Sign-in page**: when the server asks for the second step, a code form with a method
  switcher, "Send code" with the cool-down on the button, "Use a recovery code", and the
  server's sentence for a wrong code, a lockout (with the wait) and an expired sign-in
  (back to the password step). One component serves the web app and the Android build;
  the transport (cookie or body) is chosen in `frontend/src/lib/api/client.ts`.
- **API keys card**, **connector consent page**, **Team › Members** (invite, role change)
  and **Profile › Change password**: when the server answers `two_step_required`, the same
  code fields appear and the server's own sentence is shown; an account without 2-step sees
  nothing new.
- **Sign-in page**: a suspended account is told so in a sentence, at the password step or,
  if it was suspended in between, on return from the code step.
- Inputs are labelled, use `autocomplete="one-time-code"`, errors use `role="alert"`.
  Nothing secret is written to `localStorage` or `sessionStorage`; state is dropped on
  `SESSION_ENDED_EVENT` (M-105).

## Choices a founder can change

Each is one constant in `app/services/two_step.py` unless stated.

| Choice made | Alternative |
|---|---|
| Opt-in per account; nobody is required to use it | Require it for admins, or for everyone (needs an enrolment-on-next-sign-in flow that does not exist) |
| Switching it on ends every other sign-in, connectors included (project-manager decision 2026-12-04, security review M1) | Keep them: that was the first build, and it left every earlier session renewable for ever |
| The enabling request must identify its own sign-in, or it is refused | Sign the caller out too, or keep every session (both were rejected: the first surprises the owner, the second is M1) |
| Existing API keys survive switching it on | Revoke them on enable, or require a code to keep them |
| Adding a method needs an existing factor | Password only (that was H1) |
| Sign-in lock and step-up lock are separate, one step-up counter per account | One shared lock (that was M5); a per-session step-up counter (needs a session id in the access token) |
| Step-up on invitations, role changes, password change and admin reset | Add webhook targets, share links, sending mailboxes, device registration and data export (listed under "Step-up" as open) |
| The owner is emailed after 3 wrong codes, at most once an hour | Other numbers; no email |
| A reserve of 2 sign-in codes an hour for each address the account signed in from with its second step in the last 90 days, ceiling 20 an hour (`SENDS_RESERVED_PER_ADDRESS`, `KNOWN_ADDRESS_DAYS`, `SENDS_PER_HOUR_CEILING`) | Other numbers; no reserve (that was L3); a reserve for any address (that was N2) |
| Password on *start* of enrolment; the confirming call is bound to that start for 10 minutes | Password on both calls |
| Step-up is a code in the request | A "verified in the last N minutes" marker |
| Email and SMS are full second factors | Offer them only as backup to an authenticator app |
| Email method refused when the mail transport is `console` | Allow it in development |
| 10 recovery codes of about 79 bits | Another count or length |
| Lock 10 wrong codes / 15 min → 15 min pause, for each of the two locks | Other numbers; or no sign-in pause (removes the 15-minute lock-out an attacker with the password can cause) |
| 10 sent codes per account per hour | A lower SMS-only cap, since each SMS costs money |
| Admin reset revokes connector sessions too | Web sessions only |
| An admin can reset any user, admins included, with no second admin; an admin with 2-step must give their own code | Two-person rule; require 2-step of every administrator |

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
- **Timing.** `/auth/login` does one more read for an account with the right password. On the
  refused path both sides now run one PBKDF2 and one bookkeeping write (security review M3);
  that makes them the same shape, not identical to the microsecond -- the two writes touch
  different rows, and no wall-clock measurement has been made against a deployed API.
- **Rows for unknown addresses.** Failed sign-ins to addresses with no account now leave one
  `auth.sign_in_failed` row per fifteen-minute window (count only, no address of any kind,
  no account). Nothing prunes them; under a sustained attack that is at most 96 rows a day.
- **Step-up lock is per account.** A stolen session can pause the account's step-ups
  (see "Code rules").
- **Legacy-token cut-off reads the audit log.** `auth_sessions.legacy_token_ended` compares
  a pre-session token's `iat` with the newest `auth.other_sessions_revoked`,
  `auth.two_step_others_signed_out` or `auth.two_step_admin_reset` row for the account. If
  audit rows are ever pruned sooner than `JWT_REFRESH_TTL_SECONDS`, a pruned row stops
  cutting off tokens. No pruning job exists today.
- **Other articles.** Help article 24 says that sending an invitation and changing a
  member's role ask for a current code (`docs/help-center/24-workspaces-and-agency-mode.md:72`),
  and article 23 states the 90-day known-address rule for sign-in codes. Help-center text is
  owned by the `help-center-fact-checker` agent, not by this document.
- **`ARCHITECTURE.md` §8** hard-codes a count of public operations; it was corrected to the
  generated inventory's count on 2026-12-04 and will drift again (M-64).

## Residual risks the founder accepts

Each is what the code does today, stated plainly. None is closed by this feature.

1. **Whoever has the password and a live session can switch 2-step on first and lock the
   real owner out.** The first method needs only the password and a session that can be
   identified ("Enrolment"). Switching it on ends every other sign-in, the owner's included,
   and the owner holds no factor and no recovery code. A password reset does not help: it
   leaves 2-step on ("Bypasses closed"). Only `POST /admin/users/{user_id}/two-step/reset`
   recovers the account.
2. **Whoever has the password can keep the owner from signing in for as long as they keep
   trying.** Ten wrong codes at sign-in pause the sign-in second step for `LOCK_SECONDS`
   (900 s) and the attacker can renew the pause each time it ends; a right code is refused
   during it, and a **recovery code is refused too**, because it is a method of the same
   second step. Separately they can use up the hour's base allowance of emailed and texted
   codes (`SENDS_PER_HOUR`, 10). After that the owner gets a sign-in code only from an
   address the account signed in from with its second step in the last 90 days
   (`_known_address`); from any other address the authenticator app and recovery codes are
   the only methods until the oldest code is an hour old.
3. **Sustained guessing is slowed, not stopped.** With the password, `LOCK_THRESHOLD` (10)
   wrong codes per `LOCK_SECONDS` (900 s) is at most 10 x 96 = 960 authenticator guesses a
   day against a six-digit code, of which three are valid at any moment
   (`TOTP_WINDOW_STEPS`). The owner is emailed at most once an hour
   (`FAILURE_NOTICE_WINDOW_SECONDS`), not once per attempt.
4. **A stolen signed-in session can block password change and every 2-step change.** Wrong
   codes on step-ups count on one counter per account, so a session thief can keep the
   step-up lock running and the owner cannot change the password, add or remove a method or
   regenerate recovery codes until the thief's session is ended. "Sign out everywhere else"
   needs no code and ends it, from a sign-in of the owner's that is itself still live (409
   `current_session_unknown` otherwise); an access token already issued lives out its
   lifetime.
5. **An administrator who has not switched 2-step on can reset anyone's second factor with
   no code.** The reset asks for the administrator's own code only when that administrator
   has 2-step on (`app/api/admin.py` calls `two_step.step_up` for the administrator, which
   asks nothing of an account with 2-step off); nothing requires administrators to enable it.
6. **The atomic limits have not been exercised under real PostgreSQL concurrency.** The
   offline suite is SQLite and the race is simulated ("Unverified").

## What it does NOT do

The short list; each item is detailed where named.

- **It is not required of anyone.** It is opt-in per account, administrators included
  ("Choices a founder can change").
- **It does not protect a credential that never meets the sign-in page**: an existing API
  key, an already issued access token, a connector approved after it was switched on, a
  stolen session (threat-model table).
- **It does not step up every route that grants something lasting.** Webhook targets, share
  links, sending mailboxes, device registration, send pre-authorisation, the Slack channel,
  CRM connections and sync, client workspaces and their sending domains, the admin system
  credentials, the data export and account deletion take no code (the second table under
  "Step-up"; GAP-SEC-06).
- **It does not remember a device.** Every password sign-in asks for a code.
- **It does not work with the Python SDK's password sign-in**
  (`sdk/src/clienthunter/client.py` posts to `/auth/login` and reads tokens; GAP-SEC-07).
- **It has no admin screen** for the reset route and no admin view of who has it on.
- **It has no sweep job**: expired challenges and codes are deleted opportunistically.

## Unverified

- **PostgreSQL.** The offline suite is SQLite. The atomic claims are plain `UPDATE … WHERE`
  statements and the migration uses no dialect-specific DDL, but neither has been run on
  PostgreSQL. Concurrency is **simulated** in `tests/test_two_step_hardening.py`
  (`TestL1LimitsAreAtomic` changes the row between one request's read and its write); two
  real connections racing have not been exercised on any database.
- **A third review.** The fixes for N1 and N2 were made in response to the re-review and have
  not been reviewed again.
- **A real authenticator app.** The code generator is tested against the RFC 6238
  Appendix B SHA-1 vectors. No QR code from this build has been scanned with a phone.
- **Real delivery.** No code has been sent through Resend, SMTP or Twilio; tests use the
  in-memory transports (R-S6).
- **A browser against a deployed API**, the Android build included.
- **Legal / policy text.** `docs/PRIVACY_POLICY.md` was not changed. Whether using the
  verified phone number and the account email for sign-in codes needs a line there is a
  founder + lawyer question.

## Security review (2026-12-04) and what changed

An independent review of the first build failed it. Each finding has a regression test in
`tests/test_two_step_hardening.py` (class named after the finding) that was run against the
first build and failed, and each protection has been removed in turn to confirm its test
fails (mutation by removal).

| Id | Finding | Fix |
|---|---|---|
| H1 | Password + any live session could enrol a new factor on an account that already had 2-step on, then sign in with it and turn 2-step off | Adding a method, changing the default and regenerating recovery codes need the password **and** an existing factor; an enrolment started while 2-step was off is discarded when the first method goes on; SMS enrolment is behind the same proof, so a phone verified afterwards is not a factor |
| M1 | Sessions that existed before 2-step was switched on renewed for ever (`pre_existing` grants) | Switching it on ends every other sign-in; only the enabling one is granted; refused when that one cannot be identified |
| M2 | A suspended account received tokens, challenges and emailed codes | Refused after the password check in `/auth/login`, and in `_load_challenge` for both second-step routes |
| M3 | An unknown address answered ~40 times faster than a wrong password | Dummy PBKDF2 hash on the no-account path; the same bookkeeping write on both |
| M4 / L4 | No step-up on workspace invitations (or role changes, or a password change) | Step-up added on all three; every other standing-access route enumerated above |
| M5 | An API key, or a stolen session, could lock the owner out of sign-in by guessing codes on a step-up | API keys refused before `step_up`; separate sign-in and step-up locks |
| L1 | Attempt limits were read-then-increment | One conditional `UPDATE` reserves each guess before the code is looked at |
| L2 | Nobody was told about repeated wrong codes | Email after three, at most once an hour |
| L3 | A password holder could expire the owner's in-flight code and spend the hourly send cap | Expiry scoped to the same challenge; a reserve past the cap under an account ceiling. The reserve's first form (any address with fewer than 2 sign-in codes this hour) was itself finding N2 |
| L5 | Admin reset had no limit and no second factor | Rate limit inside the handler; the administrator's own code when they have 2-step on |
| L6 | The lockfile diff looked larger than one package | Checked, not edited: `git diff origin/master -- frontend/package-lock.json` is 37 added lines and none removed. Ten are `qrcode.react` 4.2.0 (the dependency line and its lock entry); 27 are a `"dev": true` flag added to entries that already existed. No version, resolved URL or integrity value of an existing package changed |
| S1 | Admin actions on a customer's account showed as "By a member of your workspace" | The activity item carries `actor`; see `docs/features/account-security-view.md` |
| S2 | A refresh inside the 30-second rotation grace window returned an access token after the family was revoked | Refused once any session of the family was ended for a reason other than rotation |
| S3 | "Sign out everywhere else" did not end a pre-session refresh token | Cut off by the audit row the revocation writes |
| N1 (re-review) | A sign-in that had been ended still held a working access token and its dead refresh token, and "the family exists" was enough to name itself as the caller: it could end the live sign-ins one by one, or all at once, and be shown as "this device" | Only a **live**, non-connector sign-in of the person counts as the caller (`app/services/account_security.py` (live_sign_in)). `end_sign_in` answers `CALLER_UNKNOWN` and `end_other_sign_ins` raises before anything is ended; both routes answer 409 `current_session_unknown`, and `current_family` (shared with the 2-step enrolment routes) returns nothing for an ended sign-in. The native app names its sign-in in the DELETE body (`frontend/src/lib/api/accountSecurity.ts` (revokeSignIn)). Tests: `tests/test_account_security.py` (TestAnEndedSignInEndsNothing) |
| N2 (re-review) | The reserve past the hourly send cap went to any address with few codes this hour, and the address is whatever the proxy chain reports: rotating addresses collected 20 codes and the owner was refused for an hour | The reserve goes only to an address on a sign-in of this account that holds a `two_step_session_grants` row and was created in the last `KNOWN_ADDRESS_DAYS` (90) (`app/services/two_step.py` (_known_address), `_send_cap_reached`). Residuals under "Code rules" |

Mutants the review left alive, each now killed by a test in `TestSurvivingMutants`: the
`typ` check on a challenge; the challenge row ↔ account binding; `totp_last_step` at
enrolment confirm; the five-guess cap on a sent code; the per-challenge send cap; the code ↔
challenge binding; the pending-secret lifetime; the lock during enrolment confirm; the grant
↔ account binding; the erased-account check on a challenge. Two of them are protected twice
(the sent-code cap by a read and by the conditional `UPDATE`; the code ↔ challenge binding
by the lookup and by the HMAC). The outer layer hides the inner one from every request, so
the inner layers are pinned by a direct test
(`test_4_and_6_each_layer_of_the_two_double_protections_holds_alone`) and the outer ones by
requests. The per-challenge send cap cannot bind at the shipped cool-down (a challenge
expires before its sixth send); its test removes the cool-down.
