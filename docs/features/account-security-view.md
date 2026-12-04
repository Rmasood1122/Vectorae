# Account security view: where an account is signed in, and what happened on it

**Routes** `app/api/account_security.py` · **Service** `app/services/account_security.py`,
`app/services/device_label.py`, labels and the detail allow-list in
`app/services/security_audit.py`, two helpers and two revoke reasons in
`app/services/auth_sessions.py` · **Audit inserts** `app/api/auth.py` (login),
`app/api/api_keys.py` · **Screen** `frontend/src/components/settings/SecuritySettings.tsx`
(Settings, Security tab) · **Client** `frontend/src/lib/api/accountSecurity.ts` ·
**Tests** `tests/test_account_security.py`, `tests/test_device_label.py`,
`frontend/src/tests/accountSecurity.test.tsx`, `frontend/src/tests/accountSecurityApi.test.ts` ·
**Help** `docs/help-center/23-account-security.md` · **Schema** none (no migration)

## Why

Founder requirement (2026-12-04): "Every client can see where, when and on which device
their account was signed in, and can also check the activity."

The data already existed and nobody could read it. `auth_sessions` has held one row per
refresh token since migration 0052, with the IP address and user agent, and
`security_audit_events` records sign-outs, password changes, connector consent and more.
There was no route that listed either, no way to end one sign-in short of changing the
password, and the log did not record a sign-in at all, successful or failed.

## What it does

### `GET /auth/sessions` — where the account is signed in

One item per **sign-in**, newest first. A sign-in is a session *family*: every refresh
rotates the token into a new `auth_sessions` row in the same `family_id`, so the rows are
grouped in SQL and `limit` counts sign-ins, not rotations.

Query: `limit` (1–100, default 20), `offset`, `active_only` (default false). The answer
carries `items`, `total`, `limit`, `offset`, `current_known` and
`access_token_lifetime_seconds`, so a client can never mistake a page for the whole list
(M-97).

Each item: `id` (the family id), `kind` (`sign_in` or `connector`), `connector_name`,
`device`, `user_agent` (first 160 characters of what was stored), `ip`, `first_seen_at`,
`last_active_at`, `current`, `active`, and for an ended sign-in `ended_at`, `ended_reason`
and `ended_label`.

- **Device** is `device_label(user_agent)`: a standard-library parser that recognises a few
  common shapes by their product tokens (`Chrome/131`, not the word "Chrome") and answers
  "Unknown device" for everything else. Every string it returns is a constant; it never
  echoes input.
- **Connector** sign-ins (rows with `oauth_client_id`) are named from
  `oauth_clients.client_name`, cut to 100 characters. That name is whatever an anonymous
  dynamic registration typed; it is shown as text only.
- **Ended reasons**: `logout`, `revoked_by_user`, `revoked_by_user_others`,
  `reuse_detected`, `connector_revoked`, `password_changed`, `password_reset`, `expired`.
- **Last active** is the newest row's creation time, that is the last time the sign-in
  renewed its access token. Nothing records individual requests.

### "This session"

An access token names no session: `auth.issue_access_token` carries `sub`, `typ`, `iat`
and `exp` only. So the current sign-in is read from the **refresh** token:

- web: the HttpOnly refresh cookie. Its path is `AUTH_REFRESH_COOKIE_PATH` (`/auth`), so
  the browser already sends it to these routes, and the API reads it only beside
  `X-Auth-Transport: cookie`, the same CSRF guard `/auth/refresh` and `/auth/logout` use;
- native app, SDK, CLI: the `refresh_token` body field of
  `POST /auth/sessions/revoke-others`, as `/auth/logout` takes it. The two read routes take
  no body, so for those clients no item is marked and `current_known` is false.

The token's signature is checked and its `sub` must be the signed-in person; an expired
token still names its session. Another account's cookie marks nothing.

### `DELETE /auth/sessions/{family_id}` — end one sign-in

Uses the existing `auth_sessions.revoke_family` with the new reason `revoked_by_user`.

- Not this person's family, or unknown: **404 `session_not_found`**, the same body for both
  (R-C4).
- Already ended: **200 `{"status": "already_ended"}`**, nothing changed and no second audit
  row. The call is idempotent.
- The sign-in the request came from: allowed. The refresh cookie is cleared in the same
  response, as `/auth/logout` does, and `current` is true.
- A connector: its access token stops at once, because `connector_session_live` checks the
  family on every call.

### `POST /auth/sessions/revoke-others` — sign out everywhere else

Ends every live sign-in of the person except the current one, **connectors included**
(reason `revoked_by_user_others`). When the current sign-in cannot be identified the
answer is **409 `current_session_unknown`** and nothing is revoked: guessing would sign
the caller out too.

### Access-token lag

Ending a sign-in refuses its next refresh. The access token that device already holds is
a stateless JWT and keeps working until it expires. Every revoke answer carries
`access_token_lifetime_seconds` (read from `JWT_ACCESS_TTL_SECONDS`) and a `message` that
states the lag in words built from that value; the screen does the same. No text
hard-codes the figure.

### `GET /auth/activity` — the person's security events

Newest first, `limit` (1–100, default 20) and `offset`, with `total`.

**Whose events.** `user_id = person OR owner_user_id = person`. `user_id` is the actor
(who signed in); `owner_user_id` is whose data it was. So:

- a workspace member sees what they did, including on the owner's records, and never the
  owner's or another member's events;
- the owner also sees what members did to the owner's data. Those items have
  `by_you: false`, and their `ip` and `device` are **withheld**: the owner learns that it
  happened, not a colleague's address.

Each item: `id`, `action`, `label`, `at`, `by_you`, `ip`, `device`, `details`.

- **Label**: `security_audit.ACTION_LABELS` maps every action constant in that module to
  one sentence. `mcp.<tool>` reads "A connected assistant used the tool <tool>". An action
  with no entry shows its raw name. `tests/test_account_security.py` iterates the
  constants, so a new action without a sentence fails by name.
- **Details**: free-form `details_json` can hold model or lead text, so nothing in it is
  returned unless `SAFE_DETAIL_KEYS` lists the key for that action, and then only a
  number, a true/false or a string of at most 100 characters. The default is no details.

### New audit records (through `security_audit.record`)

| Action | Written when | Details |
|---|---|---|
| `auth.signed_in` | `/auth/login` succeeded | none; target is the session family |
| `auth.sign_in_failed` | wrong password for an address that has an account | `attempts`, `last_attempt_at`, `more_addresses` |
| `auth.session_revoked` | one sign-in ended from the Security page | `current`, `connector` |
| `auth.other_sessions_revoked` | sign out everywhere else | `sign_ins_ended` |
| `api_key.created` / `api_key.revoked` | a personal API key made or revoked | `name` |

Nothing typed into the password field, and no key, hash, prefix or token, is stored.

**Failed sign-ins are coalesced.** `/auth/login` already allows `RATE_LIMIT_AUTH` attempts
per address per `AUTH_WINDOW_SECONDS`, but that limiter fails open when Redis errors
(ERR-D5), so the table carries its own bound: inside one window an account gets one row
per client address and at most `FAILED_SIGN_IN_ROWS_PER_WINDOW` rows in all. Every further
failure increments `attempts` on an existing row.

**No enumeration.** The 401 body and headers are identical for a known and an unknown
address (asserted byte for byte). Nothing is written for an address with no account.

**An audit failure never fails a sign-in.** Both login records are written after the
decision, inside a `try` that rolls back and logs. The API key records do the same: a new
key is shown once, so an audit error must not lose it.

### Who may call these routes

The signed-in **person** (`request.state.actor`), whatever `X-Workspace-Id` says: `/auth`
is a personal prefix. A personal **API key is refused on all four** (403
`security_api_key_refused`), reads included: where an account is signed in is the
person's business, and no integration needs it.

Rate limits, inside the handlers (M-22): reads share `account_security_read`
(`RATE_LIMIT_GET`, per minute); the two revoke routes share `account_security_revoke`
(`RATE_LIMIT_AI_ACTION`, per hour).

### The screen

Settings gains a **Security** tab made of sections, so another security feature is one
more section: **Where you're signed in** (device, address, first seen, last active, a
"This device" badge, "Sign out" with a confirmation, "Sign out everywhere else", "Show
ended sign-ins") and **Recent activity** (paged). Signing out this device calls
`clearSession()`, which fires `SESSION_ENDED_EVENT`; the page state also listens for that
event and resets (M-105). Server error text is shown as sent.

## What it does NOT do

- **No location.** There is no city or country lookup. The address shown is the one
  `request.client.host` holds after the proxy headers are applied
  (`app/core/rate_limiting.py` (client_ip)); it is only as trustworthy as the proxy in
  front of the API.
- **No proof of device.** A user agent is self-reported and can be forged.
- **No retention policy.** Rows are kept as before; this change adds no deletion job and
  states no retention period anywhere. Account erasure already deletes `auth_sessions`
  and scrubs IP, user agent and details from kept security rows.
- **No instant cut-off for a browser.** See "Access-token lag".
- **Sign-up and background refreshes are not activity.** A session started by
  `/auth/signup`, or by exchanging a pre-session refresh token, appears in the sign-in
  list with no `auth.signed_in` row. Only `/auth/login` is recorded.
- **API-key requests are not sign-ins** and are not listed.
- **No alert.** Nothing emails or notifies the person about a new or failed sign-in.
- **No change to how login, refresh, logout or password reset decide anything.**
- **No two-step verification.**

## Limitations

- **Timing.** `/auth/login` skips the password hash for an address with no account (it
  did before this change), so its response time already differs. The failed-sign-in
  record adds one small write on the existing-account path only. The bodies are identical;
  the timing is not, and was not.
- **Growth.** Coalescing bounds the rate of failed-sign-in rows per account, not the total
  over time. With no retention rule, the table still grows with the age of the account.
- **Index.** The activity query filters on `user_id OR owner_user_id`. Only `user_id` is
  indexed; an index on `owner_user_id` needs a migration, which this change was told not
  to add.
- **`last_active_at` resolution** is one access-token lifetime.
- **Revoke-others and connectors.** Ending connectors with the other sign-ins is a choice
  made here, stated in the answer and on the confirmation.
- The device parser covers common browsers only; everything else is "Unknown device".

## Unverified

- Not exercised against PostgreSQL: the offline suite is SQLite. The grouped query uses
  `GROUP BY`, `HAVING SUM(CASE ...)`, `MAX` and a timestamp comparison, nothing
  dialect-specific, but it has not been run there.
- Not exercised in a browser against a deployed API: that the refresh cookie reaches
  `/auth/sessions` cross-origin depends on the deployed cookie domain, path and SameSite
  settings.
