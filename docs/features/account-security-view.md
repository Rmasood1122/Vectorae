# Account security view: where an account is signed in, and what happened on it

**Routes** `app/api/account_security.py` · **Service** `app/services/account_security.py`,
`app/services/device_label.py`, labels and the detail allow-list in
`app/services/security_audit.py`, two helpers and two revoke reasons in
`app/services/auth_sessions.py` · **Audit inserts** `app/api/auth.py` (login),
`app/api/api_keys.py` · **Screen** `frontend/src/components/settings/SecuritySettings.tsx`
(Settings, Security tab) · **Client** `frontend/src/lib/api/accountSecurity.ts` ·
**Tests** `tests/test_account_security.py`, `tests/test_device_label.py`,
`tests/test_two_step_hardening.py` (classes `TestS1…`, `TestS2…`, `TestS3…`, `TestM3…`),
`frontend/src/tests/accountSecurity.test.tsx`, `frontend/src/tests/accountSecurityApi.test.ts`,
`frontend/src/tests/accountSecurityNative.test.ts` ·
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
  `reuse_detected`, `connector_revoked`, `password_changed`, `password_reset`,
  `two_step_enabled` (ended because 2-step verification was switched on from another
  sign-in), `two_step_admin_reset`, `expired`.
- **Last active** is the newest row's creation time, that is the last time the sign-in
  renewed its access token. Nothing records individual requests.

### "This session"

An access token names no session: `auth.issue_access_token` carries `sub`, `typ`, `iat`
and `exp` only. So the current sign-in is read from the **refresh** token:

- web: the HttpOnly refresh cookie. Its path is `AUTH_REFRESH_COOKIE_PATH` (`/auth`), so
  the browser already sends it to these routes, and the API reads it only beside
  `X-Auth-Transport: cookie`, the same CSRF guard `/auth/refresh` and `/auth/logout` use;
- native app, SDK, CLI: the `refresh_token` body field of
  `POST /auth/sessions/revoke-others` and of `DELETE /auth/sessions/{family_id}`, as
  `/auth/logout` takes it. The two read routes take no body, so for those clients no item is
  marked and `current_known` is false. The shared client sends it on both: when the build
  does not use the cookie transport, `revokeSignIn` and `revokeOtherSignIns` read the stored
  refresh token and put `{"refresh_token": …}` in the body
  (`frontend/src/lib/api/accountSecurity.ts` (revokeSignIn)); on the web the DELETE carries
  no body and the cookie names the sign-in.

The token's signature is checked and its `sub` must be the signed-in person; an expired
token still names its session. Another account's cookie marks nothing.

`app/api/account_security.py` (current_family) is the one function that answers "which
sign-in is this request": the body token, else the cookie, and only when the family is one
of this person's own web or app sign-ins and is **live** -- not signed out, not ended, not
expired, not a connector (`app/services/account_security.py` (live_sign_in)). An ended
sign-in still holds a working access token and its dead refresh token; it is never taken
for "this device", and the list marks no ended sign-in as current. The 2-step enrolment
routes use the same function, because switching 2-step verification on ends every other
sign-in (`docs/features/two-step-verification.md`).

Both routes that end a sign-in refuse with the same body when that function answers nothing
(`app/api/account_security.py` (CURRENT_SESSION_UNKNOWN)): 409, `error`
`current_session_unknown`, and the `message`

> We could not tell which sign-in this request came from, or that sign-in has ended, so
> nothing was signed out. Sign in again and retry.

The screen shows that sentence as sent.

### `DELETE /auth/sessions/{family_id}` — end one sign-in

Uses the existing `auth_sessions.revoke_family` with the new reason `revoked_by_user`.

- Not this person's family, or unknown: **404 `session_not_found`**, the same body for both
  (R-C4).
- The request does not name a **live** sign-in of this person (no refresh cookie and no
  `refresh_token` in the body, or the sign-in it names has ended): **409
  `current_session_unknown`**, nothing ended. The rule is in the service
  (`account_security.end_sign_in` answers `CALLER_UNKNOWN`), so a sign-in that was itself
  ended cannot end the others one by one with the access token it still holds. The body is
  optional (`RefreshIn | None`): a request with none is judged by the cookie alone.
  `end_sign_in` checks "already ended" **before** it checks the caller
  (`app/services/account_security.py` (already_ended)), so a caller with no live sign-in
  still gets 200 `already_ended` for a sign-in of their own that is over; nothing changes
  on that path.
- Already ended: **200 `{"status": "already_ended"}`**, nothing changed and no second audit
  row. The call is idempotent.
- The sign-in the request came from: allowed. The refresh cookie is cleared in the same
  response, as `/auth/logout` does, and `current` is true.
- A connector: its access token stops at once, because `connector_session_live` checks the
  family on every call.

### `POST /auth/sessions/revoke-others` — sign out everywhere else

Ends every live sign-in of the person except the current one, **connectors included**
(reason `revoked_by_user_others`). When the current sign-in cannot be identified, **or
has itself ended**, the answer is **409 `current_session_unknown`** and nothing is revoked:
guessing would sign the caller out too, and an ended sign-in must not sign the live ones
out (`account_security.end_other_sign_ins` raises before anything is ended).

**Pre-session refresh tokens are ended too** (Security-page check S3). A refresh token
issued before migration 0052 has no `jti` and therefore no `auth_sessions` row to revoke; it
used to survive this route. The route already writes `auth.other_sessions_revoked` in the
same transaction as the revocation, and `auth_sessions.legacy_token_ended` now refuses a
pre-session token whose `iat` is not later than the newest such row for its account (or the
newest `auth.two_step_others_signed_out` / `auth.two_step_admin_reset` row). This is
deliberately **not** `users.password_changed_at`: that timestamp also ends the caller's own
session and every access token, which "everywhere *else*" must not do. A pre-session token
of another account is unaffected.

**The rotation grace window ends with the sign-in** (check S2). For 30 seconds
(`AUTH_REFRESH_REUSE_GRACE_SECONDS`) after a refresh, the token that was just rotated still
gets an access token and no refresh token, so two tabs refreshing at once both work. That
answer used to be given even after the family had been revoked -- by this route, by
`DELETE /auth/sessions/{id}`, or by a logout -- because `revoke_family` leaves
already-rotated rows as they were. `auth_sessions.rotate` now refuses the grace answer when
any row of the family was ended for a reason other than rotation
(`auth_sessions.family_ended`), and the loser of a race against a revoke gets 401 as well. A
legitimate double refresh is unchanged (`test_a_legitimate_double_refresh_still_works`, and
the existing `tests/test_persistent_sessions.py` grace-window test).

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
  happened, not a colleague's address;
- the account also sees what a **Vectorae administrator** did to it (`admin.onboarding_email`,
  `admin.verification_email`, `auth.two_step_admin_reset`: rows written with the
  administrator as `user_id` and the customer as `owner_user_id`), with the same withholding.

Each item: `id`, `action`, `label`, `at`, `by_you`, `actor`, `ip`, `device`, `details`.

- **Actor** (Security-page check S1): `you` | `member` | `admin` | `system`. The first build
  had only `by_you`, and the screen said "By a member of your workspace" for everything that
  was not the person -- including an administrator's reset of their 2-step verification.
  `account_security._actor_kind` decides from what the actor **is**, with two lookups per
  page (`_actor_sets`): no actor on the row → `system`; the person → `you`; an account with
  `users.is_admin` → `admin` when the action is one only the admin panel performs
  (`admin.*`, `auth.two_step_admin_reset`) or when that account is not a member of one of
  the person's own workspaces; otherwise → `member`. So an administrator who is also a
  member of the workspace is a member for ordinary work and an administrator for
  admin-panel actions. A former member whose membership row is gone is still shown as
  `member`: acting on another account's data is otherwise possible only for an
  administrator. **Only the kind is returned.** The administrator's identity, address and
  device are never sent to the customer; the screen says "By a Vectorae administrator".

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
| `auth.sign_in_failed` | wrong password for an address that has an account; **also**, since the 2-step security review (M3), any failed sign-in to an address with no account, as a row that names no account | `attempts`, `last_attempt_at`, `more_addresses` |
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
address (asserted byte for byte). **The work is the same too** (security review M3 of
`docs/features/two-step-verification.md`): the first build wrote a row on the
existing-account path only, and skipped the password hash for an unknown address, so the
response time said which addresses have accounts. Now `/auth/login` runs one PBKDF2 on every
refused path (a dummy hash when there is no account) and `note_failed_sign_in` runs on both:
for an unknown address it writes or increments **one row per window with `user_id` and
`owner_user_id` null** that holds a count and nothing else -- not the address typed, not the
caller's IP, not the user agent. Those rows match nobody's `user_id OR owner_user_id`, so
they appear in no one's activity. `tests/test_two_step_hardening.py` asserts one hash and
one bookkeeping call on each path (counted, not timed).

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

- **The address caveat** (check S4) is on the screen, beside the address: it is the one
  reported by the network path and can be inaccurate or forged. Recent activity says the
  same for the person's own events and says what is shown for someone else's.
- **Two charts** under the sign-in list, *Sign-ins per day* and *Sign-ins by device*, from
  `frontend/src/components/analytics/signInCharts.lazy.tsx`. They are loaded lazily, so
  recharts is a separate chunk fetched when the Security tab renders, not part of Settings.
  They are built **only from the page of sign-ins the list already fetched** -- no new
  request, no new aggregate -- with the same "show ended" filter, and a sign-in is counted
  on the day it was first seen, in the browser's time zone. Because that page is one page
  of a longer list whenever `total` is larger, the caption says how many sign-ins were
  counted out of how many and that it is not a full history, and each chart is passed
  `partial` so it says so itself (M-97). Connector sign-ins are counted under the
  connector's name.
- **Who did it** in Recent activity: the person's own events show address and device;
  others show "By a member of your workspace", "By a Vectorae administrator" or "By
  Vectorae, automatically", from `actor`.

## What it does NOT do

- **No location.** There is no city or country lookup. The address shown is the one
  `request.client.host` holds after the proxy headers are applied
  (`app/core/rate_limiting.py` (client_ip)); it is only as trustworthy as the proxy in
  front of the API.
- **No proof of device.** A user agent is self-reported and can be forged.
- **No retention policy.** Rows are kept as before; this change adds no deletion job and
  states no retention period anywhere. Account erasure already deletes `auth_sessions`
  and scrubs IP, user agent and details from kept security rows. Both tables are in the
  account export (`app/services/account_export.py` (OWNERSHIP) lists `auth_sessions` and
  `security_audit_events`), so sign-in history, with its IP address and user agent, is exported.
- **No instant cut-off for a browser.** See "Access-token lag".
- **Sign-up and background refreshes are not activity.** A session started by
  `/auth/signup`, or by exchanging a pre-session refresh token, appears in the sign-in
  list with no `auth.signed_in` row. Only `/auth/login` is recorded.
- **API-key requests are not sign-ins** and are not listed.
- **No alert for a new or failed sign-in.** (Repeated wrong 2-step codes do email the
  account: `docs/features/two-step-verification.md`.)
- **No change to how logout or password reset decide anything.** Login and refresh did
  change after the 2026-12-04 security review: a suspended account is refused at login, the
  grace window ends with the sign-in, and pre-session tokens are cut off (above).
- **2-step verification** is a separate feature on the same tab
  (`docs/features/two-step-verification.md`).
- **No full sign-in history chart.** The charts count the loaded page only (above). A
  per-day aggregate over every sign-in would need a new query on `GET /auth/sessions`; it
  was not added.

## Limitations

- **Timing.** Both refused paths now run one password hash and one bookkeeping write (see
  "No enumeration"). That makes them the same shape; it has not been measured against a
  deployed API, and the two writes touch different rows.
- **Rows for unknown addresses are kept and nothing deletes them.** A failed sign-in to an
  address with no account writes, or increments, one `auth.sign_in_failed` row per
  fifteen-minute window (`AUTH_WINDOW_SECONDS`) that holds a count and names no account, no
  email address, no IP and no device (`app/services/account_security.py`
  (note_failed_sign_in)). No job, route or erasure removes these rows: they belong to no
  account, so account erasure does not reach them. No retention period is set or stated for
  them anywhere.
- **The pre-session cut-off reads the audit log.** If audit rows were ever pruned sooner
  than `JWT_REFRESH_TTL_SECONDS`, a pruned row would stop cutting tokens off. Nothing prunes
  them today.
- **A former member is shown as "member".** The actor kind is computed from today's
  membership and admin flag, not from what they were when the event happened: someone who
  was a member then and is an administrator now is shown as an administrator for it.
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
