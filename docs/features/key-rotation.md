# Key rotation: the encryption key can be changed without breaking anything

**Keys and tokens** `app/core/crypto.py` · **Pre-flight and run** `app/services/key_rotation.py` ·
**Routes** `app/api/admin.py` (`encryption_key_preflight`, `rotate_encryption_key`) ·
**Start-up check** `app/core/production_guard.py` (`_check_rotation_keys`) · **Runbook**
`SECURITY.md` ("ENCRYPTION_KEY: Rotation Procedure") · **Tests** `tests/test_key_rotation.py`,
`tests/test_link_token_keys.py` · Added 2026-12-04

## Why

Founder instruction, 2026-12-04: "Fix it so the user can rotate [the encryption key]."

Two things stood in the way.

1. **A rotation broke every unsubscribe link already delivered** (GAP-SEC-04). The token in
   an unsubscribe link is Fernet ciphertext under `ENCRYPTION_KEY`. Re-encrypting database
   columns cannot change a link in someone's inbox, and the documented procedure ended with
   "remove `ENCRYPTION_KEY_PREVIOUS`" -- after which the link answered "invalid link". An
   unsubscribe mechanism must keep working (CAN-SPAM: at least 30 days after the send; this
   product's rule: always).
2. **The rotation could not be rehearsed or checked.** One route, no dry run, no report of
   what could not be read, no refusal when there was no old key configured, an `async`
   handler doing blocking database work, and the administrator's email address in its log
   line.

## 1. Two kinds of ciphertext, two key sets

| | Data at rest | Link tokens |
|---|---|---|
| What | the columns in `crypto.ENCRYPTED_COLUMNS` | tokens inside links that leave the system |
| Helpers | `crypto.encrypt` / `decrypt` / `encrypt_json` / `decrypt_json` | `crypto.encrypt_link_json` / `decrypt_link_json` |
| Written under | `ENCRYPTION_KEY` | `LINK_TOKEN_KEY` when set, else `ENCRYPTION_KEY` |
| Read with | `ENCRYPTION_KEY`, `ENCRYPTION_KEY_PREVIOUS` | `LINK_TOKEN_KEY`, `ENCRYPTION_KEY`, `ENCRYPTION_KEY_PREVIOUS`, then every key in `LINK_TOKEN_KEYS_RETIRED`, in that order (OAuth state: never a retired key, see below) |
| A rotation | re-encrypts every value | cannot reach them; the old key is **moved** to `LINK_TOKEN_KEYS_RETIRED` |

- OAuth state is never in delivered mail, so it reads with
  `decrypt_link_json(..., allow_retired=False)`: `LINK_TOKEN_KEY`, `ENCRYPTION_KEY` and
  `ENCRYPTION_KEY_PREVIOUS` only, **never** a retired key. Otherwise a holder of a
  compromised retired key could forge connect state for any user, and Gmail's state has no
  expiry. A state started during the rotation window still completes under the previous key.
- A retired key reads link tokens **only**. `crypto.decrypt` never tries it, and the
  rotation counts a stored value that only a retired key could read as unreadable. Data at
  rest must end up under the current key or be reported.
- The token **format did not change** (Fernet). A link minted before this change by
  `encrypt_json` is read by `decrypt_link_json` unchanged, and no route changed what it
  verifies.
- An unusable optional key (a mistyped `ENCRYPTION_KEY_PREVIOUS`, `LINK_TOKEN_KEY` or
  retired entry) is skipped when **reading** a link, so one bad entry does not break every
  other link. An unusable `LINK_TOKEN_KEY` **refuses to mint**: creating links under a key
  other than the one configured would hide the mistake.

### New settings (names only)

Both are read through `app.config.settings`, are empty by default, and must be set to the
same value on **the API and the worker** (`render.yaml` lists them for both; `.env.example`
and `.env.production.example` document them).

| Setting | Meaning |
|---|---|
| `LINK_TOKEN_KEYS_RETIRED` | comma-separated Fernet keys that used to be `ENCRYPTION_KEY`. Verification only. |
| `LINK_TOKEN_KEY` | optional dedicated Fernet key for **new** link tokens. |

`ENCRYPTION_KEY_PREVIOUS` already existed; it is now listed in `render.yaml` too.

### How long a retired key must stay

**For ever, unless every email sent under it is gone.** An unsubscribe token has no expiry
and is not re-issuable: the copy that matters is in the recipient's inbox. The operator is
told to move the old key, never to delete it, in three places: the route's `next_steps`,
`SECURITY.md`, and the comments beside the variables.

### The dedicated link key, and why it is a Fernet key and not an HMAC

The structural fix the gap register proposed was to sign unsubscribe tokens with a separate
long-lived key. That is `LINK_TOKEN_KEY`, and it is built: once it is set, new links are
minted under it and later rotations of `ENCRYPTION_KEY` do not concern new mail. It is
**optional and unset by default**, so this change alters nothing for a deployment that does
not set it, and no sealed send-path test's expectation moved.

It is a second Fernet key rather than an HMAC signature because the unsubscribe token
carries the **recipient's address** (`make_unsubscribe_token`, so an unsubscribe still
reaches the suppression list after the lead or the whole account has been erased). A signed
token is readable by anyone who holds the link; an encrypted one is not. Keeping Fernet also
kept the token format, so no route and no stored token changed.

It does **not** retire the retired list: mail sent before `LINK_TOKEN_KEY` was set is still
under whichever `ENCRYPTION_KEY` was current then.

## 2. Every token and every ciphertext, classified

Found by reading every use of `encrypt`, `decrypt`, `encrypt_json`, `decrypt_json`,
`encrypt_str`, `decrypt_str`, `Fernet` and `crypto.` under `app/`.

### Delivered tokens under the encryption key (now link tokens)

| Token | Minted / verified | Carries | Lifetime | Verified by |
|---|---|---|---|---|
| Unsubscribe link | `sequence_engine.make_unsubscribe_token` / `parse_unsubscribe_payload` | lead id, purpose, recipient address | none: for ever | `GET` and `POST /unsubscribe/{token}`; `deliverability_autopilot` preflight |
| WhatsApp opt-in page | `whatsapp_optin.make_optin_token` / `parse_optin_token` | lead id, purpose | none | `/optin/whatsapp/{token}` |
| Video page | `loom_video.make_token` / `parse_token` | lead id, purpose | none | `GET /public/video?t=` |
| OAuth state (HubSpot, Salesforce, Slack, Microsoft 365) | `oauth_state.make` / `parse` | user id, purpose, nonce, expiry | 15 minutes | each provider's callback |
| Gmail OAuth state | `gmail.make_state` / `parse_state` | user id, nonce | none (no expiry in the token) | `/integrations/gmail/callback` |

`tests/test_link_token_keys.py` walks each of these through the procedure and fails if any
of the mint or verify functions goes back to a data helper, or if a new
`encrypt_json({"purpose": ...})` appears anywhere in `app/`.

### Data at rest under the encryption key (rotated)

| Column | Written by |
|---|---|
| `integration_tokens.encrypted_value` | `app/integrations/token_store.py` |
| `gmail_accounts.token_ciphertext` | `app/integrations/gmail.py` |
| `microsoft365_accounts.token_ciphertext` | `app/integrations/microsoft365.py` |
| `custom_smtp_accounts.smtp_password_ciphertext` | `app/services/custom_smtp_service.py` (read by `smtp_channel.py`) |
| `webhook_targets.secret_encrypted` | `app/services/webhook_delivery.py` |
| `tool_integration_settings.config_value` where `is_encrypted` | `app/services/tool_integrations.py` |
| `two_step_settings.secret_encrypted`, `pending_secret_encrypted` | `app/services/two_step.py` |

The 2-step columns used to be handed to `two_step.rotate_secrets`, which re-encrypts every
value on every run (so a second run was never "nothing to do") and cannot count without
writing. They are now in `ENCRYPTED_COLUMNS` and get the same treatment as the rest.
`two_step.rotate_secrets` still exists and is no longer called by the rotation.

`messages.unsubscribe_token` holds a copy of each sent email's link token. It is **not**
rotated -- re-encrypting the copy would not change the link that was delivered -- and it is
what the pre-flight samples (section 4).

### Delivered tokens that do NOT depend on the encryption key

| Token | Keyed by | A rotation of `ENCRYPTION_KEY` |
|---|---|---|
| Open-tracking pixel `/t/o/{token}.gif`, tracked link (click tracking, off by default) | HMAC under `SECRET_KEY` (`open_tracking._key`) | no effect |
| Sessions, connector tokens, 2-step challenge | JWT under `SECRET_KEY` | no effect |
| Emailed and texted 2-step and phone codes | HMAC under `SECRET_KEY` | no effect |
| Email verification, password reset, workspace invitation, share links | random token, stored as a hash | no effect |

## 3. The rotation

`crypto.rotate_all_secrets(db, dry_run=False)`, reached through `key_rotation.run` and
`POST /admin/rotate-encryption-key`.

- **Refuses to start** (`crypto.RotationRefused`, HTTP 409) when `ENCRYPTION_KEY_PREVIOUS`
  is not set (`rotation_no_previous_key`), is not a Fernet key
  (`rotation_previous_key_invalid`) or equals the current key
  (`rotation_previous_key_is_current`). The dry run refuses the same way. The message names
  variables, never a value.
- **Dry run** (`{"dry_run": true}`): writes nothing, returns the counts the real run
  returns -- the same function classifies the rows either way.
- **Per value**: decrypts under the current key alone -> `current`, untouched. Decrypts only
  with the previous key -> `rotated`. Decrypts under no data key -> `failed`: named by
  table, column and row id under `unreadable` (at most 200 rows listed; the count is always
  complete), **never overwritten and never set to NULL**. NULL and empty values and
  non-encrypted tool settings are skipped.
- **One column, one transaction.** A column that raises is rolled back, reported under
  `errors` (the exception's type only) and the run goes on; running again finishes it.
- **Idempotent**: a second run reports `rotated: 0`.
- **Answer**: `dry_run`, `rotated`, `failed`, `tables`, `unreadable`, `unreadable_truncated`,
  `errors`, `status` (`ok` or `incomplete`) and `next_steps` -- the operator's remaining
  steps in order, by variable name: move the old key to `LINK_TOKEN_KEYS_RETIRED` **before**
  clearing `ENCRYPTION_KEY_PREVIOUS`, on both services, never delete it. When anything
  failed, `next_steps` says not to clear the previous key.

### The route

`POST /admin/rotate-encryption-key`, body optional: `dry_run` (default `false`, as before:
the existing client function sends no body), `two_step_code`, `two_step_method`.

- `require_admin`: administrators only; an API key is refused with 403.
- `enforce_rate_limit` inside the handler (`RATE_LIMIT_AUTH` per administrator, scope
  `admin_rotate_encryption_key`).
- `two_step.step_up`: an administrator with 2-step on must send their own current code
  (403 `two_step_required` without one). The step-up is checked before anything is read.
- One `security_audit_events` row per run that started: action
  `admin.encryption_key_rotated` or `admin.encryption_key_rotation_dry_run`, details =
  counts only (`rotated`, `failed`, `column_errors`, `columns`, `dry_run`). A refused run
  writes none.
- Log lines carry the administrator's **id** and the same counts.

## 4. The pre-flight

`key_rotation.preflight(db)` / `GET /admin/encryption-key/preflight` -- read-only, admin
only, API keys refused, rate limited. Run before changing any variable and again at the end.

| Field | Meaning |
|---|---|
| `safe_to_rotate` | no problems and no rotation in progress |
| `rotation_in_progress` | `ENCRYPTION_KEY_PREVIOUS` is set and usable |
| `safe_to_rotate_again`, `pending` | after a rotation: nothing left under the previous key |
| `keys` | per variable NAME: `valid` / `invalid` / `not_set` / `same_as_current` / `ready`; for the retired list, how many entries are usable and how many are not |
| `columns` | per column: `values`, `under_current_key`, `under_previous_key`, `unreadable` |
| `unreadable` | table, column and row id of each value no data key reads |
| `link_tokens` | a token minted now verifies now; how many keys links are verified with |
| `delivered_links` | of the newest and oldest 50 sent emails that kept their unsubscribe token: how many were checked, how many **no configured key can read** |
| `problems` | plain sentences; each names the variable or the row |

`delivered_links` is the only place a key deleted too early can be **seen**. It is a
sample, not a proof, and it reads tokens deployment-wide but returns counts only.

## 5. The start-up check

`production_guard._check_rotation_keys` (production only) refuses to boot when
`ENCRYPTION_KEY_PREVIOUS`, `LINK_TOKEN_KEY` or an entry of `LINK_TOKEN_KEYS_RETIRED` is set
but is not a Fernet key, or when `ENCRYPTION_KEY_PREVIOUS` equals `ENCRYPTION_KEY`. The
problem line names the variable and never echoes the value.

**It cannot detect a key that was deleted.** A process has no record of what a variable
used to hold, so "the old key was removed while mail sent under it still exists" is
indistinguishable, at start-up, from a deployment that never rotated. This is stated
rather than approximated; the pre-flight's `delivered_links` is the detection, and it runs
when an administrator asks, not at boot. The worker does not run `production_guard` at all
(`app/worker_health.py` is its check and was not changed).

## 6. What a rotation does NOT do

- **It does not invalidate tokens already delivered.** That is the design. If the old key
  was stolen, its holder can read and forge link tokens made under it for as long as it is
  in `LINK_TOKEN_KEYS_RETIRED`; removing it breaks the unsubscribe link in every email sent
  under it. Which of those two harms to accept is a legal decision, **unreviewed by a
  lawyer**.
- **It does not re-encrypt backups.** A backup from before the rotation needs the old key.
- **It does not rotate `SECRET_KEY`**, and no such rotation was built. Changing `SECRET_KEY`
  would: sign out every person and every connected assistant; make emailed and texted
  2-step and phone codes in flight stop matching; change the recipient references in the
  mail log (`email_sender.recipient_ref`); change the key the activity audit trail is
  signed with, on a deployment that has not set `AUDIT_SIGNING_KEY` (only then is the
  signing seed derived from `SECRET_KEY`: `app/services/audit_trail.py`
  (AUDIT_SIGNING_KEY)); invalidate the LinkedIn consent HMAC
  (`linkedin_consent.py`); and break, in mail **already delivered**, the open-tracking
  pixel and -- when click tracking is on -- every tracked link, which would answer "Link
  not found". There is no previous-key or retired-key mechanism for any of those:
  `app/services/open_tracking.py` (_key) derives one key from the current `SECRET_KEY` and
  `parse_token` / `parse_click_token` compare against that key alone (GAP-SEC-08).
- **It does not change provider credentials**, and it does not tell anyone a credential was
  exposed.
- **It does not change the variables.** A person does, in the hosting dashboard, on both
  services. The API cannot set its own environment and should not hold the means to.

## 7. Limitations

- **No screen.** `frontend/src/lib/api/admin.ts` has a `rotateEncryptionKey` function that
  no page calls, and nothing calls the pre-flight. The routes are called with `curl`; an
  administrator with 2-step on must put their code in the body (GAP-SEC-10).
- The two-phase order in the runbook (make the new key readable on both services before
  either writes with it) depends on the operator following it. Nothing enforces that the
  API and the worker hold the same keys; a worker that lacks a key the API has fails at the
  first decrypt, and nothing compares the two. `validate_production_config` is called from
  `app/main.py` only, so the worker also starts with a key variable the API would refuse
  (GAP-SEC-09).
- `RATE_LIMIT_AUTH` fails open when Redis is down (ERR-D5); the 2-step step-up and
  `require_admin` do not.
- A rotation run by a deploy still in progress (old and new instances side by side) is safe
  only because of the two-phase order.
- Gmail's OAuth `state` has no expiry of its own. It is never read under a retired key, so
  a rotation ends it once the old key leaves `ENCRYPTION_KEY_PREVIOUS`; under a key that is
  never rotated it stays readable for ever.
- Tokens are read cross-tenant by the pre-flight (admin only, counts only).
