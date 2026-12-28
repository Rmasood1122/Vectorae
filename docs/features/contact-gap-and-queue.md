# One person, one sequence at a time, and a queue that never sends twice

Status: merged #511 (`3e104a9a`), 2026-12-28; whether it is live was not checked here. No migration, no new dependency.

## What was wrong

| # | What happened | Now |
|---|---|---|
| 6 | A person in two sequences got both follow-ups a minute apart. | The second waits. |
| 7 | After the mail server refused an address, the same step was written and refused again. | It is recorded as a bounce and the sequence stops. |
| 8 | An address that bounced stayed mailable as a lead of another strategy. | It is refused in every strategy of the account. |
| 13 | A repeated task sent an email that had been moved to a later day. | The task sees the new time and does nothing. |
| 14 | A failing email was tried on every sweep, for ever, first in line. | It waits 1 hour, 4 hours, 1 day, and is then held. |
| 15 | Mail of a paused person took a sending slot on every sweep. | It is left out until the pause ends. |
| 17 | An email moved to another day did not say why. | Every move made by the send path has a reason. |
| 21 | An email whose sending broke off stayed in "sending" for ever. | See "Sending that broke off". |
| 22-24 | The country check ran only when a domain was looked up, and could not read "Texas", "U.S." or "Hamburg, Germany". | It runs at verification and before every send, and reads them. |
| live | Mail due at 05:00 was moved to the next day, every day. | It goes out later the same local day. |
| live | A dropped database connection left the email in "sending". | It is queued again, or recorded as sent. |

## Contact gap

Setting: `contact_gap_days` in /admin/settings. Default 2. 0 switches it off.
Code: `app/services/contact_gap.py`.

- An email of a sequence waits while another sequence of the same account wrote to this person less than
  that many days ago. "This person" is the same lead, or another lead with the same address.
- It is moved to the first allowed moment after the gap. It is never cancelled or dropped.
- A sequence's own earlier email does not hold it. A Reply Copilot answer is never held.
- An email that may have arrived (still "sending", or never confirmed) counts as one that did.
- The email that was created first goes first. So a sequence with a one-day delay cannot push another one
  back for ever, and two emails never wait for each other. An email that cannot go out (paused campaign,
  sequence or person, or a day past its time) gives up its turn.
- If the check cannot run, the email waits an hour. It is not sent unchecked.
- The first emails of two sequences to one lead stay with `first_touch_guard`: one is sent, one is cancelled.

Two workers: on PostgreSQL the check takes a lock on (account, address) that ends with the transaction.
The check and the claim are in one transaction, so the second worker sees what the first claimed. A session
lock would not be safe behind Neon's pooled endpoint (MEMORY M-99).

## Addresses

- **Refused by the server.** A permanent answer about the address (5.1.1, 5.2.1, "no such user") is a bounce.
  A full mailbox (5.2.2) is not: the email fails and the lead is kept. A temporary answer (4xx) is tried
  again.
- **Our own mailbox refused.** "Sending quota exceeded", 5.7.x and other answers about us say nothing about
  the person. The email is tried again (1 h, 4 h, 1 day, then held and listed), and the mailbox goes behind
  the healthy ones, so the next emails leave from another one.
- **Bounced before.** `sequence_engine.bounced_before` looks at this account's own bounces only. Temporary
  and reputation codes do not count, and neither does a bounce of an address the lead no longer has. The
  email is cancelled and the enrollment stops. Nothing is added to the suppression list, because another
  account's experience must not decide for this one.

## Country

`domain_lookup.other_country` compares a suffix with the lead's country, or with the countries of the
strategy's locations when the lead has none. Verification looks at the email and at the company domain;
a send looks at the email only, because that is the address that is written to.

- At verification the lead is flagged with the reason `other_country`.
- At send time the email is held (`held_other_country`) and looked at again once a day.
- A strategy with city names only, or no locations, declares no country and allows every suffix (M-57).
- One entry can name several countries ("United States / Canada", "US and Canada"): all of them are allowed.
  "North America" names no country. Several US state codes together are US states ("DE and MD").
- .io, .ai, .co, .me and other suffixes sold as generic are never foreign. .eu is fine for the EU and EEA.
- "DE" can be Germany or Delaware. Both are allowed until another location in the list settles it.
- To release a held email, add the country to the strategy's locations. When the lead's own country is the
  reason there is no screen that changes it yet.
- A Reply Copilot answer is not held: that person wrote to us. Customers and email contacts are checked.

## Failures

A try that failed before anything was transmitted waits 1 hour, then 4 hours, then 1 day, inside the sending
hours. The 4th failure holds the email as "Sending failed" (`send_retries: `). The follow-up sweep does not
write a held step again. Emails that failed before, or are held for the country, are last in the sweep, so
healthy mail goes first. Our own limits (rate limit, spend limit, a provider that is down, a lost database)
wait at least an hour and do not use up a try.

## Sending that broke off

An email that may have gone out is never sent again by itself.

| What happened | What the code does |
|---|---|
| It stopped before the email had any text | Back in the queue after 30 minutes (`requeue_never_sent`, run by the dispatch task) |
| The mail service could not be reached, or answered with a 4xx | Tried again, as above |
| It had been handed over and then an error came | `failed`, "did not confirm this send"; the owner decides |
| It stopped while sending and had text | Stays in "sending"; the owner decides after 30 minutes |
| It was sent, and the database dropped | The result is stored on a new connection |

For the owner, in `app/services/interrupted_sends.py` (the page `/interrupted` and its routes:
`docs/features/interrupted-emails.md`):

- `list_interrupted(db, user_id)` lists them with a `state` (`interrupted`, `unconfirmed`,
  `retries_used_up`) and one sentence that explains it.
- `mark_went_out(db, user_id, message_id)` records it as sent, at the time it was sending, and plans the
  next step.
- `send_again(db, user_id, message_id)` puts it back in the queue with the text it already had. Every check
  runs again. A stored text that a copy check refuses is written again.

They raise `InterruptedSendError(status, detail)`: 404 for an unknown email or another account's, 409 when
there is nothing to decide, a copy has gone out, or it changed in the meantime.

## Reasons on the Why page

| Text starts with | Why code |
|---|---|
| `send window: ` | `send_window` |
| `contact gap: ` | `contact_gap` |
| `other country: ` | `other_country` |
| `address bounced before: ` | `bounced_before` |
| `paused for this person: ` | `lead_paused` |
| `send_retries: ` | `send_gave_up` |

## Tests

`tests/test_contact_gap.py`, `tests/test_send_queue.py`, `tests/test_interrupted_sends.py`,
`tests/test_send_country.py`. They are not in the sealed list yet; that needs a gate PR (R-G5).

## Not covered

- WhatsApp: a send that times out is still retried, so it can arrive twice.
- These moves of `scheduled_at` outside the send path still give no reason: re-engagement, conversion
  probability, send-time re-slotting, send windows, the admin route and the connector's reschedule tool.
-
- Not run against a live mail provider.
