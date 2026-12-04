# SECURITY.md — Vectorae

This document covers every secret the system holds, where it is stored, how to rotate it, what to do if it is compromised, and the recommended rotation schedule.

---

## Secrets Inventory

| Secret | Storage Location | Encrypted at Rest | Notes |
|---|---|---|---|
| `ENCRYPTION_KEY` | `.env` file + server env | N/A — this IS the encryption key | Must never touch the DB |
| `SECRET_KEY` | `.env` file | No | Used for JWT signing — rotate immediately if compromised |
| `LINK_TOKEN_KEYS_RETIRED` | server env, API and worker | N/A — these are keys | Every key that used to be `ENCRYPTION_KEY`, comma-separated; reads links in delivered mail and nothing else (`app/core/crypto.py` (retired_link_keys)) |
| `LINK_TOKEN_KEY` | server env, API and worker | N/A — this is a key | Optional; new link tokens are minted under it when set (`app/core/crypto.py` (_link_mint_fernet)) |
| Gmail OAuth `refresh_token` | PostgreSQL `integration_tokens.encrypted_value` | Yes (Fernet) | Per user |
| Gmail OAuth `client_secret` | `.env` file | No | Shared across all users |
| WhatsApp `access_token` | PostgreSQL `integration_tokens.encrypted_value` | Yes (Fernet) | Expires ~60 days |
| WhatsApp `app_secret` | `.env` file | No | For webhook signature verification |
| Apollo API key | PostgreSQL `integration_tokens.encrypted_value` | Yes (Fernet) | Per user |
| Hunter API key | PostgreSQL `integration_tokens.encrypted_value` | Yes (Fernet) | Per user |
| Calendly OAuth token | PostgreSQL `integration_tokens.encrypted_value` | Yes (Fernet) | Per user |
| Gmail and Microsoft 365 token sets | PostgreSQL `gmail_accounts.token_ciphertext`, `microsoft365_accounts.token_ciphertext` | Yes (Fernet) | Per connected mailbox; listed in `app/core/crypto.py` (ENCRYPTED_COLUMNS) |
| Custom SMTP mailbox password | PostgreSQL `custom_smtp_accounts.smtp_password_ciphertext` | Yes (Fernet) | Erased (set to NULL) when the mailbox is removed; a mailbox switched off before migration 0122 keeps it (`docs/features/inactive-mailboxes.md`) |
| Webhook signing secret | PostgreSQL `webhook_targets.secret_encrypted` | Yes (Fernet) | Per webhook target |
| Encrypted tool settings | PostgreSQL `tool_integration_settings.config_value` where `is_encrypted` | Yes (Fernet) | |
| 2-step authenticator secret | PostgreSQL `two_step_settings.secret_encrypted`, `pending_secret_encrypted` | Yes (Fernet) | Rotated with every other column (`ENCRYPTED_COLUMNS` in `app/core/crypto.py`). Recovery codes are stored as SHA-256 hashes; emailed and texted codes as an HMAC keyed by `SECRET_KEY` (`docs/features/two-step-verification.md`) |
| Firebase service account JSON | `.env` as `FIREBASE_CREDENTIALS_JSON` | No | Keep off disk |
| Android signing keystore | `SIGNING.md` | Externally | Stored offline |
| Database password | `.env` file | No | Used in `DATABASE_URL` |
| Redis password | `.env` file | No | Used in `REDIS_URL` |
| `WHATSAPP_VERIFY_TOKEN` | `.env` file | No | Meta webhook verification |
| `CALENDLY_WEBHOOK_SECRET` | `.env` file | No | Calendly webhook HMAC |

---

## ENCRYPTION_KEY: Rotation Procedure

`ENCRYPTION_KEY` (a Fernet key) encrypts every stored secret in the inventory above marked "Yes (Fernet)". Rotate it when the key may have been seen by someone who should not have it, when a person with access leaves, or on the schedule below. Specification: `docs/features/key-rotation.md`.

**Read this first: two rules that are never broken.**

1. **An old key is MOVED, never deleted.** The unsubscribe link in every email already delivered is encrypted under the key that was current when it was sent. Rotating re-encrypts the database; it cannot reach an email in someone's inbox. So after a rotation the old key goes into `LINK_TOKEN_KEYS_RETIRED`, where it is used only to read those links, and it stays there for as long as any email sent under it can exist -- in practice, for ever. A retired key does not decrypt anything in the database. Deleting it instead breaks the unsubscribe link in mail already sent (CAN-SPAM), and nothing in the product will tell you: recipients see "invalid link", you see nothing.
2. **Every variable below is set to the SAME value on BOTH services**: `leadpilot-api` and `leadpilot-worker`. The worker creates the unsubscribe links and decrypts the mailbox passwords; the API reads the links and runs the rotation.

The four variables (names only -- never paste a value into a ticket, a chat or a commit):

| Variable | Holds | Used for |
|---|---|---|
| `ENCRYPTION_KEY` | the current key | encrypts and decrypts stored secrets; creates link tokens unless `LINK_TOKEN_KEY` is set |
| `ENCRYPTION_KEY_PREVIOUS` | one other key, **during a rotation only** | also decrypts stored secrets and reads links |
| `LINK_TOKEN_KEYS_RETIRED` | every key that used to be `ENCRYPTION_KEY`, comma-separated | reads links in mail already delivered. Nothing else |
| `LINK_TOKEN_KEY` | optional, see "Optional" below | creates new link tokens, so later rotations do not touch them |

The two admin routes used below never return, log or store a key or a secret: every answer is a variable name, a count, a state word or a row id. Both are admin-only (an API key is refused) and rate limited; the rotation asks for your own 2-step code when you have 2-step on.

- `GET /admin/encryption-key/preflight` -- read-only report.
- `POST /admin/rotate-encryption-key` -- body `{"dry_run": true}` reports and writes nothing; `{"dry_run": false}` (or no body) re-encrypts. With 2-step on, add `"two_step_code": "<your current code>"`.

There is no screen for these yet: they are called with `curl` and an admin sign-in token (`Authorization: Bearer <token>`). Ask an engineer to run the two calls if that is unfamiliar; the variable changes in Render need no engineer.

### The runbook (Render)

Do the steps in order. Do not skip the checks. Each "set on both services" step is: Render dashboard -> the service -> **Environment** -> edit the variable -> **Save, rebuild and deploy**; do it for `leadpilot-api`, wait until it shows **Live**, then do `leadpilot-worker` and wait again.

1. **Check before you change anything.** Call `GET /admin/encryption-key/preflight`. Go on only when it says `"safe_to_rotate": true`. If it lists `problems`, fix those first -- each one says which variable or which row (table and id) is wrong. A row listed under `unreadable` is a stored credential that already does not work; rotating neither fixes nor loses it.

2. **Make a new key.** On a trusted computer run:
   ```bash
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
   Keep it in your password manager as "Vectorae ENCRYPTION_KEY, <date>". Keep the old key's entry too -- you will need the old key for ever (rule 1).

3. **Let both services READ the new key before either one WRITES with it.** Set `ENCRYPTION_KEY_PREVIOUS` to the **new** key on both services. Leave `ENCRYPTION_KEY` alone. (This step is what removes the window in which one service has written something the other cannot read.)

4. **Switch.** On both services, set `ENCRYPTION_KEY` to the **new** key and `ENCRYPTION_KEY_PREVIOUS` to the **old** key. Either service may go first: from step 3 on, both can read both keys.

5. **Dry run.** `POST /admin/rotate-encryption-key` with `{"dry_run": true}`. It answers with a count per table and column and changes nothing. Go on only when `"failed": 0` and `"errors": []`. If `failed` is not 0, the rows are named under `unreadable` (table and row id): each is a credential its owner must enter again (reconnect the mailbox or the integration). That is not caused by the rotation, and those rows are never overwritten or emptied.

6. **Rotate.** `POST /admin/rotate-encryption-key` with `{"dry_run": false}`. The counts equal the dry run's. It is safe to run again -- a second run answers `"rotated": 0`. One column is one transaction, so a run that stops part-way has finished the columns before it and not touched the rest; run it again. The answer ends with `next_steps`, which repeat steps 7 to 10.

7. **Check that sending still works**: `GET /health/channels`, or send one test email.

8. **Move the old key to the retired list.** On both services, add the **old** key to the END of `LINK_TOKEN_KEYS_RETIRED` (a comma between keys; if the variable does not exist, create it with just the old key). Do this BEFORE step 9. Then call `GET /admin/encryption-key/preflight` once more and go on only when it says `"pending": 0`: after step 9 a value still under the old key can no longer be read, and would show as unreadable instead of pending.

9. **Clear `ENCRYPTION_KEY_PREVIOUS`** on both services (API first, then worker).

10. **Check again.** `GET /admin/encryption-key/preflight` must say `"safe_to_rotate_again": true`, `"pending": 0` and `"delivered_links": {"unverifiable": 0}`. `delivered_links` reads the unsubscribe links stored with the newest and oldest emails sent and tries each against the configured keys: if it reports any `unverifiable`, a key is missing from `LINK_TOKEN_KEYS_RETIRED` -- put it back.

Self-hosted without Render: the same variables go in `.env`, and "deploy" is restarting the API, the worker and beat.

### Rolling back

Nothing in the runbook destroys anything, so every step can be undone.

- **After step 3 only** (the new key is readable but nothing has been written with it): clear `ENCRYPTION_KEY_PREVIOUS` on both services.
- **After step 4, 5, 6, 7 or 8**: do NOT simply remove the new key -- from step 4 on, anything saved (a newly connected mailbox, a refreshed sign-in token) is under it. Swap the two variables on both services (`ENCRYPTION_KEY` = old key, `ENCRYPTION_KEY_PREVIOUS` = new key), deploy both, and run step 5 and step 6 again. The rotation works in either direction: it re-encrypts everything under whatever `ENCRYPTION_KEY` now holds. Links created under the new key in the meantime keep working while it is in `ENCRYPTION_KEY_PREVIOUS`; when you later clear that, move the new key to `LINK_TOKEN_KEYS_RETIRED` first, exactly as in step 8.
- **After step 9**: the old key is still in `LINK_TOKEN_KEYS_RETIRED` and in your password manager. Do the line above with it.
- **A service will not start** after a variable change: production start-up refuses a key variable that is set but is not a valid Fernet key (`app/core/production_guard.py` (_check_rotation_keys)), and Render keeps the previous deploy running. Read the deploy log -- it names the variable, never the value -- and paste the key again.

### What a rotation does NOT do

- **It does not invalidate links already delivered.** That is the point of rule 1. If the old key was *stolen*, whoever has it can still read (and forge) unsubscribe, WhatsApp opt-in and video-page tokens made under it until you remove it from `LINK_TOKEN_KEYS_RETIRED` -- and removing it breaks the unsubscribe link in every email sent under it. An unsubscribe token contains a lead id and the recipient's address; forging one lets someone unsubscribe an address. Whether to remove a stolen key is therefore a legal decision (CAN-SPAM requires the mechanism to work for at least 30 days after the send; this product's rule is that it never stops), not an engineering one. **No lawyer has reviewed this.**
- **It does not re-encrypt backups.** A database backup taken before the rotation is readable only with the old key. That is one more reason the old key is kept.
- **It does not rotate `SECRET_KEY`**, and nothing here was built to. `SECRET_KEY` is a different key with a different blast radius. Changing it signs every person and every connected assistant out, makes emailed and texted 2-step and phone codes in flight stop matching, changes the recipient references in the mail log, changes the key the activity audit trail is signed with when `AUDIT_SIGNING_KEY` is not set (`app/services/audit_trail.py` (AUDIT_SIGNING_KEY)) -- and breaks two things in mail ALREADY DELIVERED, because they are signed with it and there is no retired list for them: the open-tracking pixel, and, when click tracking is on (it is off by default), every **tracked link** (`app/services/open_tracking.py` (make_click_token)), which answers "Link not found" instead of taking the reader to the booking page. Unsubscribe links are not affected by `SECRET_KEY`. Rotate it only for a compromise, and know that cost first.
- **It does not change any provider credential.** After a suspected compromise, also follow "Compromise Response" below: the attacker may already have decrypted the stored tokens.

### What the start-up check can and cannot see

Production start-up refuses to boot when `ENCRYPTION_KEY_PREVIOUS`, `LINK_TOKEN_KEY` or an entry of `LINK_TOKEN_KEYS_RETIRED` is set but unusable, or when `ENCRYPTION_KEY_PREVIOUS` equals `ENCRYPTION_KEY`. It **cannot** see a key that was deleted: a process has no way to know what a variable used to hold, so a deleted old key looks exactly like a deployment that never rotated. Only step 10's `delivered_links` check sees that, and only from the API (the worker runs no start-up check for these variables).

### Optional: a dedicated key for links

Set `LINK_TOKEN_KEY` (a new Fernet key, both services, API first) and new unsubscribe, opt-in and video links are created under it instead of under `ENCRYPTION_KEY`. From then on a rotation of `ENCRYPTION_KEY` does not concern new mail at all, and the retired list stops growing. Two cautions: mail sent *before* it was set still needs its old key in `LINK_TOKEN_KEYS_RETIRED` (or as the current key); and once set, `LINK_TOKEN_KEY` must never be removed or changed -- to replace it, add the old value to `LINK_TOKEN_KEYS_RETIRED` first.

---

## SECRET_KEY: Rotation Procedure

`SECRET_KEY` signs JWTs. Rotating it immediately invalidates all active sessions. It also keys the hash of emailed and texted 2-step codes (`app/services/two_step.py`), so a code sent before the rotation stops matching, and the recipient reference in the mail log (`app/services/email_sender.py` (recipient_ref)), so the same address logs under a different reference afterwards. It also keys the open-tracking pixel and tracked-link tokens (`app/services/open_tracking.py` (_key)), which are checked against the current key only: after the rotation the pixel in mail already delivered records nothing and, where click tracking is on, a tracked link in it no longer reaches its destination. There is no previous-key setting for `SECRET_KEY` (GAP-SEC-08).

1. Generate a new value: `python -c "import secrets; print(secrets.token_hex(64))"`
2. Update `.env`: `SECRET_KEY=<NEW_VALUE>`
3. Restart the server. All users are logged out and must log in again.
4. If this was a compromise response, also invalidate any long-lived refresh tokens you suspect were stolen (currently requires a DB query to clear specific user tokens).

---

## WhatsApp Access Token: Rotation Procedure

WhatsApp access tokens expire approximately every 60 days (system user tokens can be set to never-expire — use those in production).

1. In Meta Business Suite → System Users → generate a new token.
2. Update the token via the settings UI: `Settings → Integrations → WhatsApp → Update Token`.
3. The new token is encrypted and stored via `TokenStore.set()`.
4. Verify: trigger a test WhatsApp template send from the admin panel.

---

## Gmail OAuth refresh_token: Rotation Procedure

Gmail refresh tokens do not expire unless the user revokes access or there is a long period of inactivity (6 months).

1. If a refresh token is compromised: go to https://myaccount.google.com/permissions → revoke ClientHunter access.
2. The user re-authenticates via `Settings → Integrations → Gmail → Re-connect`.
3. The new refresh token is encrypted and stored automatically.

---

## Compromise Response

If you believe **any** secret has been compromised:

1. **Immediately rotate the affected secret** using the procedure above.
2. **Check logs** at `/admin/task-errors` for any unusual activity in the past 24h.
3. **Check the suppression list** for unexpected additions.
4. **For ENCRYPTION_KEY compromise**: rotate the key immediately (above). Then rotate all downstream integration credentials (Gmail, WhatsApp, Apollo, Hunter, Calendly) because the attacker could have decrypted and read them.
5. **For SECRET_KEY compromise**: rotate immediately. All active user sessions are invalidated. Inform users to log back in.
6. **Notify affected users** if their personal data may have been accessed.
7. **GDPR obligation**: if EU user data was potentially exposed, you have 72 hours to notify your supervisory authority.

---

## Recommended Rotation Schedule

| Secret | Frequency | Trigger |
|---|---|---|
| `ENCRYPTION_KEY` | Every 6 months | Calendar reminder or team member departure |
| `SECRET_KEY` | Every 6 months | Calendar reminder or any compromise |
| WhatsApp access token | Every 60 days (or use never-expire system user token) | Meta expiry |
| Apollo / Hunter API keys | On plan change or team member departure | — |
| Database password | Every 6 months | Calendar reminder |
| Android signing keystore | Never (immutable — losing it means publishing a new app) | See SIGNING.md |

---

## What Is NOT in This Document

- **User passwords**: stored as PBKDF2-HMAC-SHA256 hashes (`app/services/auth.py` (hash_password)). Not recoverable — users reset via email.
- **Lead PII**: covered by GDPR procedures in `docs/compliance.md`.
- **Backup encryption**: covered in `BACKUP.md`.

## Personal data in application logs

Application logs replace anything shaped like an email address with `[email]` (`app/core/logging.py` (RedactedLogRecord); `docs/features/log-redaction.md`). This does not apply to the hosting platform's own request logs, to stored error rows (`task_errors`), or to personal data that is not an email address (names, phone numbers, message text).
