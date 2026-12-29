# Test a mailbox by having a conversation with it

Spec for the **Test** button on Settings, Integrations, Custom email accounts (R-C6).
Founder request, 2026-12-29.

## Why

Test opened an SMTP login and said "Connection OK". A mailbox that can send but cannot be
read passed it, and with such a mailbox every reply, bounce and "stop" is missed.

## What it does

Uses the Gmail connected in the same workspace (`gmail_accounts`, one per owner).

| Step | Fails when |
|---|---|
| 1. Log in for sending (SMTP) and for reading (IMAP); get a Gmail token | either login is refused, no Gmail or this same mailbox is connected, Google refuses. **No email has been sent yet** |
| 2. The mailbox emails that Gmail | its server refuses, or nothing arrives in 5 minutes (Spam is searched too) |
| 3. The Gmail replies | Gmail refuses or does not confirm the send |
| 4. Vectorae reads the reply | it is not in the mailbox's INBOX within 5 minutes |
| 5. The mailbox answers it: **passed** | its server refuses |

- Step 4 uses the reply poll's own connection and folder, so a pass means the poll can read
  this mailbox. It does not move the poll's watermark and marks nothing as read.
- An email that Gmail put in Spam passes with a warning.
- Step 5 passes when the server accepts the answer. Its arrival is not checked.
- It works on switched-off mailboxes and leaves them off. "Switch back on" and the connector
  tool `test_smtp_account` still try the login only.

## How

`POST /smtp-accounts/{id}/round-trip` starts it; `POST .../round-trip/{run_id}` does one step.
The page calls the second every 5 s (15 s after a minute). Nothing waits on the server: there
is one worker slot. Closing the page stops the test. State is one Redis key per mailbox for
30 minutes. The stage is stored before each email, and one lock covers a step, so no email is
sent twice; a step that died ends the test.

## Safety

- The three emails carry no unsubscribe link: they are not commercial. Neither sending function
  takes a recipient address. `SmtpChannel.send_to_own_gmail` and `gmail.reply_to_own_mailbox`
  take the connected account of the SAME owner and refuse any other, so they cannot reach a
  lead (R-L1, R-L2). Both are listed in `tests/test_unsubscribe_gate.py` (TRANSMITS).
- Only mail from that sender with the test's own code in its subject is searched for or opened.
- Failure texts carry a numeric code at most, never a server's words (R-S5).
- A failed test never switches a mailbox off.

## Limits

- The two emails a mailbox sends have no `messages` row, so they are not counted in its daily
  limit. The provider counts them.
- A provider without IMAP (Cloudflare Email, custom-SMTP Microsoft 365) fails at step 1. That
  is correct: Vectorae cannot read replies there.
- If the connected Gmail address is also a lead of the same account, the reply poll can take
  the test reply for that lead's reply.
- Not run against a live mailbox (R-S2, R-G6). No result is stored after the page closes.

Tests: `tests/test_mailbox_round_trip.py`, `frontend/src/tests/mailboxRoundTrip.test.tsx`.
