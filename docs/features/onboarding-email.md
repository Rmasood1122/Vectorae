# Onboarding email: sent after verification, caught up hourly, sendable by an admin

**Service** `app/services/onboarding_email.py` (`send_once`, `catch_up`, `ineligibility`) ·
**Tasks** `app/workers/notification_tasks.py` (`onboarding_email`, `onboarding_email_catch_up`) ·
**Beat entry** `onboarding-email-catch-up` in `app/workers/celery_app.py` ·
**Routes** `app/api/admin.py` (`send_onboarding_email`, `resend_verification_email`) ·
**Page** `frontend/src/app/(admin)/admin/users/page.tsx` · **Client** `frontend/src/lib/api/admin.ts` ·
**Tests** `tests/test_onboarding_email.py`, `tests/test_onboarding_catch_up.py`,
`tests/test_admin_onboarding_email.py`, `frontend/src/tests/adminUsersOnboardingEmail.test.tsx`

## Requirement

"When any client signs up, the onboarding email is sent automatically", and an admin needs a
way to send it to one named customer.

## When it is sent, and why not at sign-up

A new account gets two automatic emails:

1. **At sign-up:** "Verify your Vectorae account", with the verification link.
2. **After the link is clicked:** the onboarding email, subject
   "Your Vectorae account is ready: what to do next". Its wording is unchanged by this work.

The onboarding email waits for the click because, until then, nobody has shown that the
address belongs to the person who typed it. Sending "your account is ready" to an unproven
address would mail a stranger whenever a sign-up is mistyped or malicious, and the email's own
first sentence ("Your email address is verified") would be false. So a customer who signs up
and never clicks the link receives the verification email and **not** the onboarding email.

It is sent **once per account**. `users.onboarding_email_sent_at` is claimed by a conditional
`UPDATE ... WHERE onboarding_email_sent_at IS NULL` before the send and released if the mail
transport fails. Unverified accounts, suspended accounts and rows with no password are never
mailed. Every path below goes through that one function (`send_once`), so none of them can
produce a second copy.

## The three ways it goes out

| Path | Trigger | Notes |
|---|---|---|
| Normal | `GET /auth/verify` on a successful verification queues the `onboarding_email` task (queue `notifications`) | 3 retries, 120 s apart, on a mail-transport failure only |
| Catch-up | Beat entry `onboarding-email-catch-up`, hourly at minute 4, task `onboarding_email_catch_up` (queue `notifications`) | New. See below |
| Admin | `POST /admin/users/{user_id}/onboarding-email`, the "Send onboarding email" button on Admin > Users | New. See below |

### Catch-up sweep

Before this, if the broker was unreachable when the link was clicked, or the worker was down,
or the three retries were used up, the account kept a NULL marker and nothing ever sent the
email. The sweep (`onboarding_email.catch_up`) finds accounts that are email-verified, not
suspended, have a password, have a NULL `onboarding_email_sent_at`, **and whose
`email_verified_at` is within the last 7 days** (`CATCH_UP_WINDOW`), and sends each one through
`send_once`.

- **Why a window.** Migration 0098 added the marker with no backfill, so every account
  verified before it has a NULL marker. Without the window the first sweep would email every
  long-standing customer. Accounts that migration 0015 marked verified have no
  `email_verified_at` and are never matched.
- **Cap.** At most 50 emails are **sent** per run (`CATCH_UP_LIMIT`), longest-verified
  first. The cap used to be on accounts *tried*, so 50 addresses that fail every time (a dead
  mailbox, a refused domain) were the 50 oldest in every run and no newer sign-up was reached
  for the whole 7-day window. Now up to `CATCH_UP_LIMIT x CATCH_UP_SCAN_FACTOR` (200)
  candidates are read and the run stops once 50 have been sent; `candidates` in the result is
  the number tried. A larger backlog clears over the following hours; the log line says
  `more=True` when some were left.
- **Failures.** One account's failure is counted and does not stop the rest; its claim has
  been released, so the next hourly run tries it again. The task itself has no retries. A
  run in which every address fails makes at most 200 attempts.
- **A claim is never kept with nothing sent.** `send_once` takes the once-only claim and then
  builds and sends the email. Building it (`steps_for`, `render`) used to sit outside the
  `try`, so an exception there left `onboarding_email_sent_at` set for ever and the account
  never got the email. Everything after the claim is now inside it: any failure releases the
  claim and is re-raised.
- **Logs.** `onboarding_email_catch_up_complete candidates= sent= already_sent=
  not_eligible= failed= limit= more=` and `onboarding_email_catch_up_failed user_id=
  error_type=`. User ids and counts only, never an address and never the provider's text.
  The mail gateway's own line (`app/services/email_sender.py`) used to carry `to=<address>
  subject=<subject>` at INFO on every send; it now reads `email sent provider= recipient=
  message_id=`, where `recipient` is a keyed reference (`email_sender.recipient_ref`: twelve
  hex characters of an HMAC of the address under the deployment's signing key), the same for
  the same address and not reversible to it. The subject and the body are never logged
  outside the `console` transport, which exists to show a developer the mail and is refused
  when `APP_ENV` is production, at start-up (`production_guard`) and again at send time.

### Admin actions (Admin > Users)

The users table shows, per account, whether the email address is verified and whether and when
the onboarding email was sent (`GET /admin/users` and `GET /admin/users/{id}` gained
`email_verified`, `email_verified_at`, `onboarding_email_sent_at`). Two buttons per row show
the server's answer under them.

| Operation | Answers |
|---|---|
| `POST /admin/users/{user_id}/onboarding-email` | 200 `status: sent`; 200 `status: already_sent` with `sent_at` and "Already sent on …" (nothing is sent); 409 `onboarding_email_not_eligible` with `reasons` (`email_not_verified`, `suspended`, `no_password`) in plain words; 502 `onboarding_email_send_failed` (the account is not marked sent); 404 unknown account |
| `POST /admin/users/{user_id}/verification-email` | 200 `status: sent`; 409 `verification_email_not_applicable` (`already_verified`, `no_password`); 502 `verification_email_send_failed`; 404 unknown account |

- The onboarding button does **not** bypass the once-only marker and does **not** send to an
  unverified address. For an unverified account the answer says the customer must click the
  verification link first and that "Resend verification email" sends a new one.
- The verification button calls the same function the public `POST /auth/resend-verification`
  uses (`_deliver_verification` in `app/api/auth.py`), under the same two conditions. It issues
  a new link, which cancels earlier ones. It verifies nothing: only the customer's click does.
  There is no admin action that marks an address verified.
- Both need a signed-in admin (`require_admin`); a personal API key is refused, as on every
  admin route. Both are rate limited inside the handler: `RATE_LIMIT_AUTH` (10) per target
  account per 900 s, scopes `admin_onboarding_email` and `admin_verification_email`. The
  admin verification limit is separate from the public route's per-address limit.
- Audit: one `security_audit_events` row per press of the onboarding button on an existing
  account, whatever the outcome (action `admin.onboarding_email`), and one per verification
  email attempted (action `admin.verification_email`; a 409 refusal attempts nothing and
  writes none). `user_id` is the admin, `owner_user_id` and `target_id` the customer,
  `details_json` is `{"result": …}`. No address in the row.

## Ways a sign-up can still receive nothing

1. **The verification link is never clicked.** By design (above). Admin > Users shows the
   account as "Not verified"; "Resend verification email" sends a new link.
2. **The sending domain is rejected or the mail lands in spam.** Whether the sending domain is
   verified with the mail provider (SPF/DKIM) is unconfirmed (STATUS.md, GAP-007). A send the
   provider accepts counts as sent and is never repeated, even if the recipient's server later
   drops it; nothing here reads bounces of account email.
3. **Verified more than 7 days ago with a NULL marker.** The sweep does not reach it: every
   account from before migration 0098, and any account whose sends failed for a full week
   (for example a mail outage longer than 7 days). An admin can send it from Admin > Users.
4. **The provider keeps refusing one address.** The sweep retries hourly for 7 days, then
   stops. Fifty or more such accounts at once would fill the cap and delay newer ones until
   they age out of the window.
5. **The account is suspended or has no password** when the send is attempted.
6. **`EMAIL_PROVIDER` is `console` or `memory`.** Those transports deliver nothing and the
   account is still marked sent.
7. **Beat or the worker is not running.** The sweep is a beat job on the `notifications`
   queue; it resumes when they do, within the 7-day window.

## What it does not do

- No drip or follow-up series: one email, once.
- No marketing consent handling: it is a service message about an account the recipient
  created and verified, with no offers, prices or tracking, and has no unsubscribe.
- No backfill for accounts verified before the window, and no bulk "send to all" action.
- No change to the email's wording, to `GET /auth/verify`, or to the schema.
