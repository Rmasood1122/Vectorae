# Inactive mailboxes: see, test and switch back on a custom SMTP mailbox

**Routes** `app/api/smtp_accounts.py` · **Service** `app/services/custom_smtp_service.py`
(`list_accounts`, `set_password`) · **Card** `frontend/src/components/settings/SmtpAccountsCard.tsx`
(Settings, Integrations tab) · **Client** `frontend/src/lib/api/smtpAccounts.ts` ·
**Tests** `tests/test_inactive_mailboxes.py`, `frontend/src/tests/inactiveMailboxes.test.tsx` ·
**Related** `docs/features/sender-account-priority.md` (M-70, M-71)

## Why

A live account had 36 custom SMTP mailboxes, every one inactive, and could send nothing.
The send path switches a mailbox off after one rejected login (M-71) and nothing switches
it back on. `GET /smtp-accounts` listed active rows only, so in the web app a switched-off
mailbox vanished from the only screen meant to manage it. Re-enabling was possible only
by calling `PATCH /smtp-accounts/{id}` with an id the web app no longer showed, or through
the connector tools.

## What it does

### API (no schema change, no new route, no new error code)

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
  rejected, when it is paused, or when it is removed — it cannot tell which."
- Three actions per switched-off mailbox:
  - **Test login** — calls the test route and shows the result, in the server's words on failure.
  - **Re-enter password** — sends the new password with `PATCH`. Nothing else changes.
  - **Switch back on** — runs the login test first and sends `is_active: true` only when
    the test passes; otherwise it shows "Not switched on: <the server's message>".
- When no mailbox is active and at least one is switched off, the card says: "No custom
  SMTP mailbox can send. Email will go from your connected Gmail if you have one." That is
  the send path's rule: `_account_for_strategy` in `app/workers/outreach_tasks.py` uses
  Gmail only when the user has no active custom mailbox (M-70).
- **Duplicates.** Addresses are compared trimmed and case-insensitively. A switched-off
  row whose address appears on another row is marked "Duplicate". While another row with
  that address is **active**, the duplicate has no "Switch back on": two active rows for
  one real mailbox would double its daily send limit. Test login and Re-enter password
  stay available. When every row for an address is switched off, each of them may be
  switched on; the first one to go on blocks the rest.
- The header count ("N/50 sending") now counts active mailboxes, which is what the
  server's limit of 50 counts.

## What it does NOT do

- **It cannot tell why a mailbox is off.** `custom_smtp_accounts` has one boolean. A
  rejected login, a pause and a removal all leave the same row, and the card says so
  rather than guessing. Recording the reason needs a column, which is a schema change.
- **It re-enables nothing automatically.** A mailbox comes back only when a person
  presses "Switch back on" and the login test passes at that moment.
- **Removed mailboxes reappear here.** `DELETE /smtp-accounts/{id}` is a soft delete that
  only sets `is_active = false`, so a mailbox the user removed is listed under "Not
  sending" and can be switched back on. Nothing in the web app erases a row or its stored
  (encrypted) password.
- **A passed test is not a guarantee.** The test and the switch are two requests. If the
  provider rejects the login on a later send, the send path switches the mailbox off again.
- **The duplicate rule is in the web card only.** `PATCH /smtp-accounts/{id}` and the
  `update_smtp_account_status` connector tool will still activate a duplicate; neither
  tests the login first.
- **Switching on is not checked against the limit of 50.** The limit is enforced when a
  mailbox is added, counting active rows; `PATCH is_active: true` does not re-check it.
- **No bulk action.** Mailboxes are switched on one at a time.
- **The connector is unchanged.** No connector tool can replace a stored password.
- **Username, host, port and TLS cannot be edited.** If one of those is wrong, add the
  mailbox again.
