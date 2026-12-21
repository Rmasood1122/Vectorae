# Billing hold — stop charging one account, keep it working

Status: built 2026-12-21. **Not merged, not deployed.** Backend on
`claude/billing-hold-admin`; the Admin > Users screen on
`claude/billing-hold-ui`, stacked on it. There is **no connector tool and will
not be one** without a scope decision first — see the open list.

Migration `0142_billing_hold`. Spec and code ship together (R-C6).

## What was asked for

> "Build a Payment stopping system in Admin account in UI in which i can stop
> payment for any account and can keep account working for a month"

Two halves: **stop the money**, and **do not take the product away**. The second
half is why this is not the suspension that already exists.

## Why `is_suspended` was not the answer

`users.is_suspended` already existed, and it does the opposite of what is wanted:
`app/api/deps.py` (require_admin) and the login path refuse a suspended account
outright, so suspending stops the customer working. A hold deliberately never
writes it. The only exception is an expiry the administrator explicitly asked to
end in a suspension (`on_expiry="suspend"`), and the default is not that.

| | `is_suspended` | billing hold |
|---|---|---|
| Can sign in | no | **yes** |
| Charged | yes, Stripe is untouched | **no** (see the honesty rule below) |
| Ends by itself | no | yes, at `access_until` |

## Model

One row per hold in `billing_holds`, kept after release because it is a money
record. At most one LIVE hold per account, enforced by the partial unique index
`uq_billing_hold_live` (`released_at IS NULL`) — the database arbitrates, not the
service's own check, which is a race.

`user_id` is `CASCADE`, deliberately **not** the `RESTRICT` that
`billing_subscriptions` and `billable_meetings` use under decision E1. Those hold
the money itself, which must survive an erasure; a hold is an administrative
decision *about* it, and its durable record is the append-only
`security_audit_events` row (`admin.billing_hold_placed` / `_released` /
`_expired`), which outlives the account by design. So erasing an account may take
its hold rows, but never the evidence that charging was stopped. It also keeps
the **sealed** `tests/test_account_export.py` green without a gate PR (R-G1) —
that file allows `RESTRICT` for exactly two named billing tables.

The two administrator columns are `SET NULL`: a member of staff may be erased,
and losing their id must not destroy the row. The hold is exported as part of the
customer's own data (`account_export.OWNERSHIP`).

States: **live** → **expired** (the window passed; `expired_at`) and, at any
point, **released** (`released_at`) by a person.

## The honesty rule — `still_charging`

Stripe is the source of truth for money, not this table. For a monthly or annual
tier the invoice is raised **by Stripe**, so a local flag alone stops nothing and
the card keeps being debited. The hold therefore calls Stripe:

- `stripe_billing.pause_collection` — `behavior=void`. Stripe raises no invoice
  for the paused periods and voids any it would have raised, and the subscription
  stays `active`, so plan entitlements survive and the account keeps working.
  `keep_as_draft` and `mark_uncollectible` were rejected: they leave invoices to
  settle later, which is a debt, not a hold. Cancelling was rejected: it takes the
  plan away, which is a suspension.
- `stripe_billing.resume_collection` — clears the pause by sending the field
  **empty** (`pause_collection=`), which is how Stripe unsets it; an omitted key
  means "leave as is".

When that call fails the hold is **still placed** — access is already free, and
refusing would leave the operator with neither — but `stripe_paused` stays
`False`, `stripe_error` records why, and every answer carries
`still_charging: true`. **Never report a hold as "payment stopped" while that is
set.** An account with no subscription, or a stub one, reports
`still_charging: false`: nothing was being collected.

## Pay-per-meeting: deferred, not forgiven

`billing._charge_one` returns `held_by_admin` and leaves the row **`pending`**.
That is deliberate: `charge_due_meetings` only ever selects `pending` rows, so
waiving would lose the charge for good. Releasing the hold lets the next sweep
charge it. Pinned by `test_releasing_the_hold_lets_the_deferred_meeting_charge`.

## Expiry

`expire_billing_holds` runs hourly via `_hourly()`, i.e. **inside the beat
burst**; the window is days wide, so the hour it is noticed does not matter and a
missed run catches up. It must not take a minute of its own: a sweep outside the
burst keeps the database awake between bursts, which is what exhausted Neon's
free compute quota (`tests/test_celery_routing.py` enforces this, and caught a
first attempt at `minute=20`).
`expired_at` is the once-only key, so the sweep is idempotent.

It does **not** release the hold or resume charging. Collecting from an account
that has not paid is a decision, not a sweep's job — a person releases it.

`on_expiry` defaults to `notify`: the window closes, the event is logged and
audited, and the account is left alone. `suspend` is opt-in per hold because
ending a customer's access is irreversible from their side (R-S8).

Note `is_on_hold()` returns False the moment `access_until` passes, whatever the
sweep has done — so a sweep that has not run cannot keep an account free for ever.

## Routes

| Route | What it does |
|---|---|
| `POST /admin/users/{user_id}/billing-hold` | place a hold (`reason` required, `days` 1–365 default 30, `on_expiry` notify\|suspend) |
| `DELETE /admin/users/{user_id}/billing-hold` | release it; charging resumes |
| `GET /admin/users/{user_id}/billing-hold` | the live hold, or `{"on_hold": false}` |

Admin-only (`require_admin`, which refuses API keys). Refusals are a plain
sentence with the status carrying the distinction — 409 already held, 404 not
held, 422 a bad body — like the `suspend_user` routes beside them, **not** a
machine-readable `{"error": ...}` code; see the open list. Audit actions:
`admin.billing_hold_placed`, `.._released`, `.._expired` — ids, dates and flags
only, never an address or a name (R-S5).

## Evidence

`tests/test_billing_hold.py`, 23 tests, all red before the service existed
(`ImportError: cannot import name 'billing_hold'`). Three sabotages, each red on
exactly the right test and on nothing else:

| Sabotage | Red |
|---|---|
| `place()` also sets `is_suspended` | `test_a_hold_does_not_suspend_the_account` + both expiry tests |
| the Stripe failure is swallowed and reported as paused | `test_a_failed_stripe_pause_is_recorded_and_never_reads_as_paused` |
| the held charge is waived instead of deferred | `test_a_held_account_is_not_charged_for_a_due_meeting` + the release test |

## The screen (branch `claude/billing-hold-ui`)

Admin > Users gains a **Billing** column, beside — and deliberately separate
from — the Suspend button in the last column.

- No hold: a `Charging` badge and a **Stop payment** button, which opens a dialog
  asking for the reason, the number of days (default 30) and what happens when
  the window ends. The dialog says in plain words that the account keeps working
  and keeps its plan, that this is not a suspension, and that a pay-per-meeting
  charge is deferred rather than cancelled.
- A hold: `Payment stopped` (or `Hold expired`), the date it runs to, the reason,
  a note when it is set to suspend at the end, and a **Resume payment** button.
- **`still_charging` is shown as a destructive alert carrying Stripe's own
  reason**, and placing a hold that failed to pause raises an error toast rather
  than a success one. An operator who reads "held" and walks away must not
  believe the money stopped when it did not. Both halves are sabotage-tested.

`GET /admin/users` carries `billing_hold` on each row (`billing_hold.live_for`,
**one** query for the whole page, pinned by a test that counts the statements —
a column that fanned out per row would be an N+1 on every page load).

Evidence: `frontend/src/tests/billingHoldCell.test.tsx`, 11 tests; two sabotages
(hiding the warning; congratulating anyway) each red on exactly the right test.
Full frontend suite 176 files / 1941 tests green, `tsc --noEmit` clean, no new
lint warning.

## Open, reported not fixed (R-C1)

- **There is deliberately NO connector tool, by founder decision 2026-12-21.**
  Not pending, not a missing third branch — **do not build one.** A billing hold
  is an administrator acting on ANOTHER account, and the connector has no admin
  surface at all: `app/mcp/scopes.py` grants `leadpilot:read` and
  `leadpilot:write` only, both owner-scoped (DECISIONS CONN-WORKSPACE, M-5), and
  a grep of `app/mcp/` for `is_admin` / `require_admin` returns nothing. A
  hold tool on `leadpilot:write` would therefore be the connector's first
  admin-privileged tool, reachable by any token a customer has issued to an MCP
  client — which is exactly what `app/api/deps.py` (require_admin) refuses API
  keys for in its own words ("a key pasted into a Zap must not be able to
  suspend users or read secrets"). Doing it safely needs a new `leadpilot:admin`
  scope, which is a DECISIONS change under CONN-AS, and the founder declined it.
  Reopening this needs that decision first, not a feature task.
- **The screen has no confirmation step.** Stop payment applies on submit; there
  is no second "are you sure", unlike `ConfirmDialog` elsewhere. Releasing has
  none either. Both are reversible, which is why it was left, but a misclick on
  the wrong row stops a paying customer's billing.
- **The column shows only a live hold**, so an account's hold history is not
  visible anywhere in the product; the rows are in the database and the audit
  log.
- **Nothing is sent to the customer.** A hold, its expiry and a suspension at
  expiry are silent to the account owner. Whether a customer must be told that
  charging stopped, and that access ends on a date, is a product and arguably a
  legal question (it touches the auto-renewal disclosure the subscription
  recorded). No notice is built.
- **Nothing reads `stripe_error` on a screen**, so a hold that failed to pause in
  Stripe — the case where the card is still being debited — is visible only in
  the API answer, the log and the row. The UI branch must surface it.
- **No live Stripe call has ever been made** (R-S2 blocks an agent). What IS
  proven, in `tests/test_stripe_wire_format.py`, is the request itself: the real
  `_request` runs through httpx against a mock transport, so the bytes are
  asserted to be `POST /v1/subscriptions/{id}` with `pause_collection[behavior]=void`
  and, for a resume, a bare empty `pause_collection=`. Both are sabotage-tested,
  including the silent killer — `parse_qsl` drops `k=` by default, so an omitted
  empty value would leave a released customer paused for ever while the call
  still answered 200. What remains unproven is Stripe's RESPONSE: that it accepts
  this and that a voided pause behaves as documented on a real subscription.
  **Exercise it once on a Stripe test account before the first real customer.**
- **A hold does not stop usage cost.** It stops what the customer is charged, not
  what the account spends on models and lead data, which `spend_guard` and the
  plan's daily AI cap still govern. An account held for a month keeps costing us
  money; GAP-PRICE-02's shape.
- **No machine-readable error codes, because `ERRORS.md` is full.** It sits at
  exactly its hard 200-line budget (`scripts/agent/check_agent_config.py`
  `check_budgets`), so registering even one code fails the `budgets` check, and
  R-C7 forbids shipping a code unregistered. Rather than weaken the budget
  (R-G2) or prune the file in a feature task (R-C1), the three refusals are
  plain sentences. Giving them codes needs the prune PR that file already needs
  — the same condition STATUS.md records for `MEMORY.md` being at its budget.
  Until then a client branches on the status, which is enough for these three.
- **The test file is not sealed** (GAP-GATE-06).
