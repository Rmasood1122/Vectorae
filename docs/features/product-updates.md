# Product updates and the one-month feedback email

**Routes** `/admin/product-updates` (list, create, publish, delete draft),
`/product-mail/unsubscribe/{token}` (`app/api/product_updates.py`) · **Services**
`app/services/product_updates.py`, `app/services/feedback_email.py`,
`app/services/account_mail.py` · **Pages** Admin > Product Updates, `/feedback` ·
**Migration** `0147_product_updates` · **Beat** `product-mail-sweep`, hourly ·
**Tests** `tests/test_product_updates.py`,
`frontend/src/tests/productUpdates.test.tsx`

## Product updates

An administrator writes what changed, when, what it affects, what is better and
what is weaker than the last version, and optionally how it compares with
competitors. They read the preview and press Send. Every user and administrator
gets it once.

**It is not sent automatically when code ships.** Several changes merge on a
normal day; an automatic email for each would train people to mark Vectorae as
spam, and nobody would have checked the claims. The founders can change this.

Two fields are enforced, not suggested:

- **Weaker** is required. "Nothing we know of" is an allowed answer.
- **A comparison needs a source URL**, which the email prints. DECISIONS D1 and
  D4 forbid claims the product cannot back.

Delivery: 50 per batch, a minute apart, with one `product_update_deliveries` row
per person, unique. A failed address is tried 3 times and never holds up others.
Accounts created after the update was published are not told about it.

## Feedback after one month

Sent once, 30 to 45 days after the address was verified
(`users.feedback_email_sent_at`). The upper end stops the first run from emailing
every older account. The answer on `/feedback` is stored as a support ticket, so
it lands in Admin > Support Tickets. `feedback_email_enabled` in System Settings
switches it off.

## Who is never mailed

Unverified, suspended and unclaimed accounts, and anyone who opted out.
Administrators get product updates even if they opted out.

Both emails carry the postal address and an opt-out link. Opening the link only
shows a button, because mail scanners open links; pressing it opts out. Service
messages (mailbox plan, security) ignore the opt-out.

## Not done

- No `List-Unsubscribe` header: `send_email` takes no headers. Google and Yahoo
  require it from senders of 5,000 or more a day.
- No screen to opt back in.
- The privacy policy does not mention these emails (sealed, R-G1).
