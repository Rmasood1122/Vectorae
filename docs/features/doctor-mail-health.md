# The Doctor on late mail, unread mailboxes and tests that write to people

GAP-OUT-43. Branch `wip/dashboard-memory`. Not merged, not deployed.

Four things went on for days with nothing on any screen: about 900 emails were late, five
mailboxes could not be read, a campaign paused for bounces had been resumed over its limit,
and nothing noticed a sequence called "diagnostic test" with real people in it.

## Findings

`app/services/doctor_mail_health.py`, read-only, in the account's own Doctor report.

| Code | When | What it says to do |
|---|---|---|
| `queue_overdue` | a running campaign has overdue mail (`send_queue_state`'s word: due, not waiting for a person, missed by more than two sending rounds) | how many, how old the oldest is, when the next round is |
| `mailbox_unreadable` | one for **each** connected mailbox that cannot be read | "Replies and stop requests here are being missed", and the repair for that kind of mailbox |
| `bounce_rate_over_limit` | a campaign is running and its bounce rate is over its limit. The monitor pauses at the next bounce, so a running one was resumed | pause it, clean the addresses, resume |
| `sequence_named_test` | the **whole** name of a running sequence is test wording and people are enrolled | pause or delete it, or give it another name |

None has a button: each needs something only the owner can do or decide
(`doctor_fixes.REPORT_ONLY`).

**Which mailboxes count.** SMTP mailboxes that are switched on and not removed, Microsoft
365 mailboxes that send, and Gmail. The reason is the one the poll stored; Gmail has no
column for it, so its reason is kept with the notice's counters in Redis, and with Redis
down the Doctor cannot report a Gmail mailbox. A server that did not answer once is not an
outage: it counts after three polls, as for the notice.

**Which names count.** Every word must be test wording (test, demo, diagnostic, dummy and
their forms) or say nothing (email, sequence, campaign, new, a number). "Test sequence 2"
is reported. "Free backflow test offer" and "Demo request follow-up" are not. It warns and
never blocks.

`messages_stuck_sending` named the Gmail Sent folder only. It now names the mailbox each
email was sent from and links to the Interrupted emails page
(`docs/features/interrupted-emails.md`).

Leads that were looked up again in the last 30 days with the same answer are no longer
called recoverable: `docs/features/lead-recovery.md`.

## The notice about late mail

`app/services/queue_overdue.py`, task `app.workers.health_tasks.queue_overdue_notices`,
hourly. Each owner with overdue mail gets one notice in 24 hours, in the app and Slack: how
many, since when, when the next round is. One for all their campaigns, none for a paused
campaign or for mail that waits for an approval (that has its own notice). The mark is in
Redis; without Redis the process remembers. No email is sent and no migration is needed.

## The notice about a mailbox

`app/services/mailbox_unreadable.py` already told the owner once per outage in the app and
Slack. It now also sends the same words by email, because an owner with neither heard
nothing. It goes to the account's own proven address, never to a suspended account, and
holds no marketing. A mail that fails is tried at the next poll without repeating the app
notice.
