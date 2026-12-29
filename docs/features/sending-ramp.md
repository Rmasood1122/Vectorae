# Sending ramp for custom SMTP mailboxes (2026-12-29)

**Status:** merged #517, live 2026-12-29. No migration.

Founder instruction, 2026-12-29. It replaces the flat 50 a day.

| Sending day of the mailbox | Emails a day |
|---|---|
| 1 to 3 | 10 |
| 4 to 7 | 15 |
| 8 to 20 | 20 |
| 21 and later | the owner's own daily limit |

- The owner's daily limit always wins when it is lower.
- A **sending day** is a UTC day on which the mailbox really sent an email through Vectorae. The age of the
  mailbox does not count, so one that was idle over a holiday continues where it stopped. A mailbox with 20
  earlier sending days keeps its own limit; one used before on another system starts at 10.
- **No email on a Sunday** from a mailbox in the ramp. The day is the UTC day, the same one that the daily
  count uses. The email waits for the next sending hours, as when a mailbox is full: it is not failed, not
  dropped and never sent through Gmail (M-70). From sending day 21 there is no Sunday rule here.
- The ramp does not open Saturdays. `SEND_WINDOW_EMAIL_SATURDAY` does, for email only
  (`docs/features/saturday-sending.md`).
- The mailbox planner uses the ramp figure of an ordinary day, and the Doctor does not call a mailbox
  broken because it is Sunday.

Code: `app/services/custom_smtp_service.py` (warmup_limits), one query for a whole pool. Microsoft 365 and Gmail
connections are not changed.

## Open

- The scheduled audit (`auditor/domains/sending.py`) still has its own figures: 20 a day for 28 days.
- The tests are not in the sealed list (GAP-GATE-06).

## Tests

`tests/test_sending_ramp.py`.
