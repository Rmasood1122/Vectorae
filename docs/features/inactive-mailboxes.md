# Inactive mailboxes: see, test and switch back on a custom SMTP mailbox

**Routes** `app/api/smtp_accounts.py`, `app/api/admin.py` (admin view) · **Service**
`app/services/custom_smtp_service.py` (`list_accounts`, `set_password`, `remove_account`) ·
**Card** `frontend/src/components/settings/SmtpAccountsCard.tsx` (Settings, Integrations tab) ·
**Client** `frontend/src/lib/api/smtpAccounts.ts` · **Migration**
`alembic/versions/0122_smtp_account_removal.py` · **Tests** `tests/test_inactive_mailboxes.py`,
`tests/test_smtp_account_removal.py`, `tests/test_smtp_account_removal_migration.py`,
`tests/mcp/test_smtp_tools.py`, `frontend/src/tests/inactiveMailboxes.test.tsx`,
`frontend/src/tests/smtpAccountRemoval.test.tsx` ·
**Related** `docs/features/sender-account-priority.md` (M-70, M-71)

This document has two parts: switched-off mailboxes (2026-12-03, below) and **removing a
mailbox**, which changed on 2026-12-04 and is the section "Removing a mailbox". Where the
two disagree, the removal section is the current behaviour.

## Why

A live account had 36 custom SMTP mailboxes, every one inactive, and could send nothing.
The send path switches a mailbox off after one rejected login (M-71) and nothing switches
it back on. `GET /smtp-accounts` listed active rows only, so in the web app a switched-off
mailbox vanished from the only screen meant to manage it. Re-enabling was possible only
by calling `PATCH /smtp-accounts/{id}` with an id the web app no longer showed, or through
the connector tools.

## What it does

### API (as first shipped: no schema change, no new route, no new error code)

| Operation | Change |
|---|---|
| `GET /smtp-accounts` | New optional query parameter `include_inactive` (default `false`). Default response is unchanged: active rows only. With `true` the caller's switched-off rows are returned too; each row already carries `is_active`. Owner-filtered either way. |
| `PATCH /smtp-accounts/{id}` | New optional field `smtp_password`. It is encrypted exactly as on creation (`custom_smtp_service.set_password`) and never returned. The update is partial: only fields that were sent are touched, so a new password does **not** switch the mailbox on and does not test it. Length 1 to 1,024 characters, checked in the handler so that a refused value is not echoed in the 422 body. `is_active: true` already worked and still does. |
| `POST /smtp-accounts/{id}/test` | Already existed. Now rate limited inside the handler: scope `smtp_account_test`, setting `RATE_LIMIT_CRM_WRITE` (600 per hour per user) — sized so one pass over a full set of 50 mailboxes, each tested and then tested again by "Switch back on", fits. It was unlimited before. Answers `{"ok": true}`, or 422 with a fixed sentence; it calls `SmtpChannel.health_check`, the same function the `test_smtp_account` connector tool calls, which reports a bool, so no provider text reaches the response. Changes nothing on the row. |

Another account's mailbox id answers 404 on every route, as before.

### Web card

- The card asks for `include_inactive=true` and splits the list in two.
- **Not sending** group: each switched-off mailbox by address, under the sentence
  "This mailbox is switched off. Vectorae switches a mailbox off when its login is
  rejected or when it is paused — it cannot tell which. A removed mailbox is not listed."
- Three actions per switched-off mailbox:
  - **Test** — runs the full mailbox test (`mailbox-round-trip-test.md`, 2026-12-29; it was a login test).
  - **Re-enter password** — sends the new password or username with `PATCH`. Nothing else changes.
  - **Switch back on** — runs the login test first and sends `is_active: true` only when
    the test passes; otherwise it shows "Not switched on: <the server's message>".
- When no mailbox is active and at least one is switched off, the card says: "No custom
  SMTP mailbox can send. Email will go from your connected Gmail if you have one." That is
  the send path's rule: `_account_for_strategy` in `app/workers/outreach_tasks.py` uses
  Gmail only when the user has no active custom mailbox (M-70).
- **Duplicates.** Addresses are compared trimmed and case-insensitively. A switched-off
  row whose address appears on another row is marked "Duplicate". While another row with
  that address is **active**, the duplicate has no "Switch back on": two active rows for
  one real mailbox would double its daily send limit. Test and Re-enter password
  stay available. When every row for an address is switched off, each of them may be
  switched on; the first one to go on blocks the rest.
- The header count ("N/50 sending") now counts active mailboxes, which is what the
  server's limit of 50 counts.

## What it does NOT do

- **It cannot tell a pause from a rejected login.** Both leave `is_active = false` and
  nothing else, and the card says so rather than guessing. A removal is now recorded
  (`removed_at`, below); the reason a mailbox was switched off still is not.
- **It re-enables nothing automatically.** A mailbox comes back only when a person
  presses "Switch back on" and the login test passes at that moment.
- **Mailboxes removed before 2026-12-04 still appear here.** Until then
  `DELETE /smtp-accounts/{id}` only set `is_active = false`, so those rows look exactly
  like a paused mailbox, keep their encrypted password and can be switched back on. See
  "Rows that were already inactive" below.
- **A passed test is not a guarantee.** The test and the switch are two requests. If the
  provider rejects the login on a later send, the send path switches the mailbox off again.
- **The duplicate rule is in the web card only.** `PATCH /smtp-accounts/{id}` and the
  `update_smtp_account_status` connector tool will still activate a duplicate; neither
  tests the login first.
- **Switching on is not checked against the limit of 50.** The limit is enforced when a
  mailbox is added, counting active rows; `PATCH is_active: true` does not re-check it.
- **No bulk action.** Mailboxes are switched on one at a time.
- **No connector tool can replace a stored password.**
- **Username, host, port and TLS cannot be edited.** If one of those is wrong, add the
  mailbox again.

## Removing a mailbox (2026-12-04, GAP-OUT-15)

Founder decision: "It removes the password from everywhere; only admins can see [the
removed mailbox]; and no analytics will be removed."

### What a removal does

`custom_smtp_service.remove_account`, reached from `DELETE /smtp-accounts/{id}`, the
card's Remove button (on a sending mailbox and on a switched-off one) and the
`delete_smtp_account` connector tool:

| On the row | After removal |
|---|---|
| `smtp_password_ciphertext` | `NULL` — the encrypted password is erased, not hidden |
| `is_active` | `false` |
| `removed_at`, `removed_by_user_id` | when, and the person signed in (in a workspace, the member, not the owner) |
| `id`, `email_address`, `smtp_host`, `smtp_port`, `smtp_username`, `display_name`, `daily_limit` | unchanged |

The row is kept on purpose. History names a mailbox by the string
`messages.sender_ref = "smtp:<id>"` (`custom_smtp_service.sends_today`, mailbox health, send
diagnostics), so deleting the row would orphan every past send from it. Nothing in
`messages`, `outcomes` or any report is touched.

The password ciphertext is the only credential the table holds. Migration 0117's `imap_*`
columns (an endpoint, UID counters, poll times, a coarse error string) hold none; the
model does not declare them and no code on this branch reads or writes them.
`tests/test_smtp_account_removal.py` fails if a column whose name contains `password`,
`ciphertext`, `secret`, `token` or `credential` is added to the model without being erased.

### What a removed mailbox can no longer do

| Attempt | Answer |
|---|---|
| Be picked for a send | never: `list_accounts` filters `removed_at IS NULL` before `is_active`, so even a row forced active by hand is not picked |
| `PATCH /smtp-accounts/{id}` (any field: `is_active`, `smtp_password`, `display_name`, `daily_limit`) | 409 `smtp_account_removed` |
| `POST /smtp-accounts/{id}/test` | 409 `smtp_account_removed`; no connection is opened |
| `update_smtp_account_status`, `test_smtp_account` (connector) | tool error with the same message; audited as `refused_409` |
| `custom_smtp_service.set_password` | raises `SmtpAccountRemoved` |
| `DELETE` again / `delete_smtp_account` again | succeeds, changes nothing, writes no second `smtp_account.removed` row |
| Another account's id, removed or not | 404 on every route, as before (R-C4) |

To use the mailbox again its owner adds it as a **new** mailbox (new id, new warm-up
ramp, sends counted from zero). A removed mailbox does not count toward the limit of 50,
which counts active rows.

`SmtpChannel.send` and `health_check` treat a missing password as an unusable mailbox
(`raw["mailbox_unusable"]`, `False`) without raising and without opening a connection.

### Who can see it

| Surface | Removed mailbox |
|---|---|
| `GET /smtp-accounts`, with or without `include_inactive` | not listed |
| Settings card, both groups, and the "N/50 sending" header | not listed, not counted |
| Needs approval item `mailbox_inactive` | not counted; an account whose only mailboxes are removed ones gets no item |
| `list_smtp_accounts` (connector) | not listed |
| `GET /admin/users/{user_id}/smtp-accounts` | listed, with `removed_at` and `removed_by_user_id` |

The admin route uses `require_admin` like every route in `app/api/admin.py`: a signed-in
admin only; a non-admin and an API key (an admin's included) are refused with 403. It
returns id, user id, address, display name, host, port, TLS flag, daily limit,
`is_active`, `created_at`, `removed_at`, `removed_by_user_id` — no password, no ciphertext
and no username, for any mailbox. Unknown user id: 404. No admin UI page calls it yet.

### Audit

`security_audit_events` gets one row per mailbox added (`smtp_account.added`, details: host
and port) and one per mailbox removed (`smtp_account.removed`, details:
`credentials_erased: true`), written by the service in the same transaction as the change,
so the REST routes and the connector tools both produce them. `user_id` is the person
signed in, `owner_user_id` the account. The connector's own `mcp.<tool>` rows are
unchanged and are written as well. No row carries a password, a username or an address.

### Rows that were already inactive

Migration 0122 changes no data. A mailbox that was inactive before this change keeps its
encrypted password and a NULL `removed_at`, stays under "Not sending" and can still be
switched back on. Nothing on record says whether such a row was removed, paused or
rejected, so none is treated as removed. **A mailbox its owner removed before this change
therefore still holds its password** until the owner presses Remove on it again (the
"Not sending" rows now have a Remove button). Erasing them in bulk would also erase paused
and login-rejected mailboxes; that is a founder decision and has not been taken.

### Account export and erasure

**Erasure** is unchanged in effect: erasing an account deletes every `custom_smtp_accounts`
row of that user, removed ones included, and `removed_by_user_id` is `ON DELETE SET NULL`,
which the erasure scrubs with the other SET NULL references to the erased user. The table is
now listed in `account_erasure.DELETED` instead of `EXCLUDED_USER_TABLES`, because it is
exported.

**In the account export.** The export did not include this table. It sat in
`account_export.EXCLUDED` with the note "exported via the gmail_accounts path as
'connected_email_accounts'", a name that existed nowhere else, so a customer's mailboxes were
in no export. `custom_smtp_accounts` is now in the ownership map (`user_id`): each mailbox's
address, display name, host, port, login name, TLS flag, daily limit, on / off state,
`removed_at` and `removed_by_user_id` for a removed one, and its created and updated dates.
`smtp_password_ciphertext` is in `REDACTED_COLUMNS`: exported as `[redacted]`, or `null` once
the mailbox was removed and the credential erased. Tests:
`tests/test_account_export_mailboxes.py`; the sealed `tests/test_account_export.py` and
`tests/test_account_erasure.py` pass unedited.

### Key rotation

`crypto.rotate_all_secrets` (`POST /admin/rotate-encryption-key`) re-encrypted
`integration_tokens` and the 2-step secrets only. SMTP passwords, Gmail and Microsoft 365
token sets, webhook signing secrets and encrypted tool settings stayed under the old key, so
removing `ENCRYPTION_KEY_PREVIOUS` as `SECURITY.md` instructs made every mailbox
undecryptable. Every such column is now listed in `crypto.ENCRYPTED_COLUMNS` and rotated:
NULLs are skipped, a value that already decrypts under the new key alone is left as it is
(so a second run changes nothing), a value no key can read is counted `failed` and left
untouched, and the result carries a count per column. `tests/test_key_rotation.py` has one
test per column (encrypted under an old key, readable under the new key alone afterwards)
and one that scans the models and fails when a `*_ciphertext` / `*_encrypted` /
`encrypted_*` column is not registered. No rotation was run.

### Limits of the removal

- **The two diagnostic reads no longer count removed mailboxes.**
  `send_diagnostics.smtp_mailbox_counts` (the "switched off" figure) and
  `doctor_pipeline_health._smtp_pool_findings` ("All N connected mailbox(es) are
  deactivated or paused") now filter on `removed_at IS NULL`. Before, an account that
  removed its only SMTP mailbox and sends from Gmail was told "No connected mailbox can send
  right now", and one with no Gmail was told to switch a removed mailbox back on.
  `doctor_fixes._fix_smtp_pool` goes through `list_accounts` and was already correct.
- **The username is kept.** It is often the address itself and is not a secret, but it is
  login material; say so if it should be erased too.
- **A message already claimed by the mailbox** when it is removed fails its send as
  "mailbox has no stored password", stays scheduled and is sent by another mailbox (or
  Gmail, M-70) on the next dispatch.
- **Downgrading migration 0122** writes an empty string into the erased passwords so NOT
  NULL can be restored; it decrypts to nothing and the mailbox fails closed. The record of
  which mailboxes were removed is lost by the downgrade.
- **Not run against PostgreSQL here.** The migration was replayed on SQLite only.
