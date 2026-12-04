# Account postal address and time zone

**Service** `app/services/account_profile.py` · **Routes** `app/api/onboarding.py`
(`PUT /onboarding/identity`), `app/api/auth.py` (`GET` / `PATCH /auth/me`),
`app/api/client_workspaces.py` (`POST /clients`, `PATCH /clients/{id}`) · **Footer**
`app/services/sequence_engine.py` (`compliance_footer`, `build_compliant_email`),
`app/services/compliance_audit.py` (`region_notice`, `checks_for`) · **Time zone**
`app/services/daily_send_approval.py` (`account_timezone`), `app/services/lead_timezone.py` ·
**Migration** `alembic/versions/0121_account_address_timezone.py` · **Web**
`frontend/src/app/(app)/onboarding/verify/page.tsx`, `frontend/src/app/(app)/profile/page.tsx`,
`frontend/src/components/profile/AddressTimezoneFields.tsx`, `frontend/src/lib/timezones.ts`,
`frontend/src/lib/postalAddress.ts` · **Tests** `tests/test_account_address_timezone.py`,
`tests/test_account_address_timezone_migration.py`,
`frontend/src/tests/accountAddressTimezone.test.tsx` · **Gaps** GAP-OPS-04, GAP-OUT-12

## Why

Two founder requirements, 2026-12-03:

1. "When a client signs up it asks for a postal address, which Vectorae will use in the
   mail footer."
2. "Set the default time to EST, and at sign-up ask for the time zone."

Before this the postal line in every email footer was `settings.sender_identity`, one string
for the whole deployment, whoever sent the email and whichever client it was sent for
(GAP-OPS-04). An account had no time zone of its own: its "day" for the daily send approval
came from a calendar-availability row, or was UTC (GAP-OUT-12).

## What it does

### Schema (migration `0121_account_address_timezone`)

| Table | Columns added | Notes |
|---|---|---|
| `users` | `address_line1`, `address_line2`, `address_city`, `address_region`, `address_postal_code`, `address_country`, `timezone` | all nullable, no default, no backfill |
| `client_workspaces` | the same six `address_*` columns | all nullable, no default, no backfill |

`address_country` is an ISO 3166-1 alpha-2 code (the list in `app/services/countries.py`).
`timezone` is an IANA zone name. The downgrade drops the columns. Code running before the
migration never reads them, and every existing row reads "not set".

### The footer's postal line

`account_profile.postal_line_for_strategy(db, strategy)` returns `(line, source)`, the first
of these that is set:

| Order | Source value | Where it comes from |
|---|---|---|
| 1 | `client` | the address on the client the campaign is assigned to (`Strategy.client_workspace_id`) |
| 2 | `account` | the address on the account that owns the campaign |
| 3 | `deployment` | `settings.sender_identity`, the string every email carried before |

The owner and the client are found by `sender_identity.owner_and_client`, the same walk
that decides the name an email is signed with, so the name and the address under it come
from the same account and client. Only the strategy's own owner and client are read (R-C4).

The line is one line of plain text, for example
`410 Example Avenue, Suite 12, Austin, TX 78701, United States`.

How it reaches the email: the four email renderers in `app/workers/outreach_tasks.py` wrap
their `build_compliant_email(lead, subject, body)` call in
`account_profile.footer_address(session, strategy)`, a context variable. The call itself is
unchanged because the sealed `tests/test_deliverability_autopilot.py` replaces that function
with a three-argument stand-in. `compliance_footer` and the CASL notice
(`compliance_audit.region_notice`, "Sent by ...") both read the same line, so they always
name the same sender. `build_compliant_email` and `compliance_footer` also accept an explicit
`postal_line`; the debug harness routes in `app/api/debug.py` pass it.

A caller with no strategy (the deliverability preflight probe in
`deliverability_autopilot.check_one_click`) and an account with no address on file get the
deployment string, byte for byte what they got before.

The compliance audit row (`compliance_audit.record`) checks the line that was resolved for
the lead's campaign and records which source it was in
`checks_json["sender_identity_source"]`. The address itself is not copied into the audit row.

`build_compliant_email` is called from four render functions in
`app/workers/outreach_tasks.py` (sequence step, Reply Copilot answer, saved opener,
win-back), each inside `account_profile.footer_address(session, strategy)`. The tests call
the last three directly and assert the account's line (and a client's, when there is one)
in each footer; a structural test fails if a fifth call site appears or one loses its
block. The line is carried in a context variable for one build and reset in a `finally`:
a build that raises leaves nothing behind, and the next email built prints the deployment
line (tested through the context manager and through a render path that raises).

**No send is held for a missing address.** Existing accounts keep the deployment footer.
`account_profile.missing_fields(user)` returns `postal_address` and / or `timezone`;
`GET /auth/me` returns it as `profile_missing`, and the profile page shows "Add your postal
address — until you do, your emails carry the deployment's default address."

### User-entered text in every email

The address is typed into a form and printed in every email the account sends, so it is
checked twice.

- On the way in (`account_profile.clean_address`): control characters, line breaks, Unicode
  format characters (bidi overrides, zero-width), `<`, `>` and anything that looks like a
  link (`://`, `www.`, `http:`) are refused, **and so is a bare domain** (below); each
  field is capped at its column length;
  `line1`, `city`, `postal_code` and `country` are required; `region` is required for the
  United States and Canada; the country must be a real ISO code.
- On the way out (`account_profile.format_line`): the stored columns go through the same
  check again, because a row can be written around the form. An address that fails is
  treated as not set and the next source is used. It is never repaired into the footer.
- `compliance_footer` folds whatever it is given onto one line.
- The HTML part of an email is built from the plain body by `open_tracking.html_body`,
  which escapes all of it, footer included. The address is never interpreted as HTML.
- A refusal is a 422 with one sentence. The rules live in the service and not in pydantic
  `Field` constraints, so the answer is a sentence the form can show and never echoes the
  rejected value.

**A bare domain is a link too.** Mail clients turn `evil.com` into a link with no scheme and
no `www.`, so a domain typed into an address field would be a link in the footer of every
email. A piece of the text is refused when it reads `name.suffix` (two or more
dot-separated labels, none empty) and the suffix is a country code or one of a short list of
common generic endings (`account_profile._GENERIC_SUFFIXES`): `evil.com`, `EVIL.COM`,
`bit.ly/abc`, `pay@evil.com`, `sub.evil.co.uk`, `evil.com:8080`. The answer is "cannot
contain something that reads as a web address (put a space after a full stop, as in
"St. Louis")" and never echoes the value; the same check runs on the way out.

Ordinary address text stays accepted, and the tests list it as negative controls written
before the rule: `St.`, `Ave.`, `P.O. Box`, `P.O.Box`, `No. 5`, `No.5`, `Bldg. 2`, `Apt. 4B`,
`N.W.`, `D.C.`, `U.S.A.`, `Co., Ltd.`, `Km. 12.5`, and `St.Louis` / `Ft.Worth` without a
space. A trailing full stop ends a word, a one-letter last label is an initial, a last label
with a digit is a number, and "Louis" is not a suffix on the list. Two known costs: the
list is deliberately not every registered ending (`.ltd`, `.inc` and `.box` exist, and each
one added refuses real addresses), so a domain under an unlisted ending is not caught; and
an abbreviation run into a two-letter word that is also a country code (`Av.de la Paz`) is
refused until it is written with a space.

Nothing verifies that an address is real or that mail can be received there.

### Sign-up

Sign-up itself (`POST /auth/signup`) still takes an email and a password. Every new account
is then sent through the identity form (`PUT /onboarding/identity`), which now also
**requires** `postal_address` (`line1`, `line2`, `city`, `region`, `postal_code`, `country`)
and `timezone`. Both are validated before anything is stored and are written in the same
commit as the identity answers; a refusal of either stores nothing.

The form's time-zone select is preselected to **America/New_York**. The browser's own zone
is never applied silently: when it differs, a "Use my browser's time zone (…)" button offers
it in one click. The list of zones is `frontend/src/lib/timezones.ts`; a backend test checks
every zone in it against Python's `zoneinfo`.

Accounts that completed the identity form before this change are **not** sent back through
it: `identity.identity_complete` is unchanged and does not look at the address.

### Profile (`PATCH /auth/me`)

`PATCH /auth/me` takes `full_name`, `postal_address` and `timezone`. It is a partial update
(M-75): only the keys the caller sent are written. An explicit `null` clears that field. An
address is one value and is replaced whole. Everything is validated before anything is
written. `GET /auth/me` (and the sign-in responses that share its shape) gain
`postal_address`, `timezone`, `default_timezone` and `profile_missing`.

Behaviour change: a `PATCH /auth/me` body without `full_name` used to clear the name; it now
leaves it alone. The web app always sent `full_name`, so nothing it does changes.

### Client workspaces

`POST /clients` and `PATCH /clients/{id}` accept `postal_address`. In a PATCH an object
replaces the address, `null` clears it and an absent key leaves it alone. The response adds
`postal_address` and `postal_line` (the line the footer prints, or `null` when the agency's
address is used). Managing clients still needs a manager, and another agency's client is a
404.

A refused client address is answered with the service's own sentence.
`client_workspaces._apply` gets it from `account_profile.address_problem`, which returns
`(cleaned address, None)` or `(None, the sentence)` and never raises, so the error is not
built from exception text inside an `except` (the scan in `tests/test_gaps_sweep_2.py`).

**There is no web form for a client's address.** The Clients page has a two-field "add a
client" form and no edit form for any client field; the address is reachable through the API
only. The TypeScript types carry the new fields.

### Time zone

`daily_send_approval.account_timezone(db, user_id)` now resolves in this order:

| Order | Source value | Zone |
|---|---|---|
| 1 | `account` (new) | `users.timezone`, when set and valid |
| 2 | `calendar_availability` | the owner's earliest active calendar-availability row |
| 3 | `utc_fallback` | UTC |

An account with no `users.timezone` (every account created before this change, until it sets
one) resolves exactly as before. An invalid stored zone is logged and falls through.

What follows the account's zone, through that one function: the daily send approval's "today"
and `valid_until`, the time a message held for approval is released (the account's next
local midnight), the LinkedIn task day in `app/services/linkedin_tasks.py`, and the send
window of a lead that has no zone of its own and whose strategy declares no region
(`lead_timezone`, source `account`). That fallback is never written onto the lead.

The web app's approval banner (`frontend/src/lib/sendApproval.ts`) names the new source.

## What it does not do

- **"Default EST" is a form default, not a system default.** An account that has no zone
  stored still resolves to its calendar row and then **UTC**, not Eastern time, and a lead
  with no zone anywhere still gets `settings.send_window_timezone` (default `UTC`). Both are
  pinned by sealed tests (`tests/test_daily_send_approval.py`, `tests/test_compliance.py`),
  so changing either is a gate PR and a founder decision.
- **These "days" are still UTC midnight to UTC midnight** and were not changed:
  - custom SMTP mailbox daily cap — `app/services/custom_smtp_service.py` (sends_today)
  - Gmail daily cap and warm-up ramp — `app/services/sequence_engine.py` (sends_today)
  - WhatsApp daily count — `app/services/sequence_engine.py` (whatsapp_sends_today)
  - mailbox health volume — `app/services/mailbox_health.py` (volume)
  - re-engagement daily counts and its send-time hold — `app/services/reengagement.py`
    (sent_counts, send_time_hold)
  - Autopilot's retry after a spend refusal — `app/services/autopilot.py` (_next_utc_midnight)
  - the AI spend cap's day (`app/services/spend_guard.py`), not read for this change.
- No send is held, and no launch is refused, for a missing address.
- No backfill: existing accounts and clients have no address and no zone until someone
  enters one. Existing accounts are not prompted at sign-in; only the profile page says so.
- No address verification, no geocoding, no check that the address belongs to the sender.
- No per-mailbox or per-sequence address. One per client, one per account.
- No web form for a client's address (API only).
- `claim_verification`, `adversarial_review` and `production_guard` still read the
  deployment's `settings.sender_identity`; the production guard still requires a real
  deployment address, because it remains the fallback.
- The connector (MCP) has no tool that reads or writes the address or the zone.

## Legal note

Whether a per-account or per-client address satisfies CAN-SPAM's "valid physical postal
address of the sender" for a given campaign, and whose address a client's campaign should
carry, **has had no lawyer review** (GAP-OPS-04). This change makes a per-sender address
possible; it does not establish that any particular address is the lawful one. The
deployment's own production address is still unknown (GAP-OPS-01), and it is still what
every account without an address of its own sends.

## Decisions made while building (founder-changeable)

| Decision | Chosen | Alternative |
|---|---|---|
| Missing address at send time | send with the deployment address | hold the send until an address is on file (needs a gate PR: sealed tests assert the deployment footer) |
| Existing accounts | not forced back through the identity form | require the address at next sign-in |
| Clearing | an account or client may clear its address (`null`) and falls back | refuse to clear once set |
| Region | required for US and CA only | required everywhere / a per-country table |
| Zone when none is stored | unchanged: calendar row, then UTC | fall back to America/New_York (gate PR) |
| Browser zone | offered as one click | auto-selected |
| Client precedence | client address, else the agency account's, else deployment | never lend the agency's address to a client campaign (as `sender_identity` does for the sender's name) |
| Stored address that fails the check | treated as not set | print a sanitised version |

## Export and erasure

The new `users` columns are nullable, so `account_erasure._tombstone` clears them with every
other personal column, and the account export (`account_export`) includes the `users` row
whole. `client_workspaces` was already an owned, exported and erased table. No change was
needed in either service; `tests/test_account_address_timezone.py` asserts both for the new
columns.

## Rollout

Additive migration, no backfill, no flag. Until the migration has run, the new code's
queries on `users.timezone` and the `address_*` columns fail, so the migration must be
applied before the new code serves traffic — which the API entrypoint does at boot. The
worker runs the previous code until it redeploys; the previous code reads none of the new
columns. The reverse order is the risk, as for every additive migration here: a worker that
redeploys with the new code before the API has applied the migration fails on the `users`
row until it has.
