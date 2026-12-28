# Reading a custom SMTP mailbox's inbox (GAP-OUT-19)

Spec for `app/services/smtp_inbox.py`, the IMAP half of `SmtpChannel`.
Tests: `tests/test_smtp_inbox.py` (23). Migration: `0117_smtp_inbox_reading`
(already on `master`; this change is the code that uses it).

## 1. What was broken

Custom SMTP mailboxes are the **first-choice sender** — Gmail is used only
when the user has no active custom SMTP mailbox (M-70) — and nothing read
their inboxes:

* `SmtpChannel.fetch_replies` returned `[]` with the comment "Custom SMTP
  accounts do not poll for replies in this version";
* `outreach_tasks.poll_replies` iterated `GmailAccount` only.

So, on the only sender this account actually uses:

* a prospect who **replied** did not stop the sequence and kept receiving
  follow-ups;
* a prospect who replied **"stop"** or **"unsubscribe"** was invisible — a
  CAN-SPAM exposure (R-L2), not merely a bug;
* a **bounce** was never recorded, so `bounce_pause_threshold` could not
  fire and a dead domain kept being mailed;
* the Analytics reply figures undercounted.

## 2. What this adds, and what it deliberately does not

It adds **transport only**. Every inbound message is handed to
`outreach_tasks.route_inbound_impl` — the same router the Gmail poll uses —
so the stop, the suppression, the out-of-office hold and the bounce outcome
are the **existing** ones (R-L1). There is no second way to stop a sequence
here, no new compliance decision, and no new send path. The classifier it
reaches (`reply_classification.classify_reply`) already wraps the sender,
subject and body in `prompt_safety` before any model sees them (R-L5).

Not in scope, and still open: nothing *answers* a reply, and there is no
per-mailbox reply dashboard beyond the existing unified inbox.

## 3. The endpoint and the credentials

| Field | Meaning |
|---|---|
| `imap_host` | optional override. Unset ⇒ derived from `smtp_host` |
| `imap_port` | optional. Unset ⇒ 993 (implicit TLS); 143 ⇒ IMAP4 + STARTTLS |

Derivation is one substitution: a leading `smtp.` becomes `imap.`, and a host
without that prefix is used unchanged. A wrong guess costs a failed
connection and an `imap_last_error` — never a wrong mailbox, because the
credentials are the user's own and the server either answers or does not. An
operator sets `imap_host` explicitly when the derivation is wrong
(`POST`/`PATCH /smtp-accounts`).

**There is no IMAP password column, on purpose.** IMAP logs in with
`smtp_username` and `smtp_password_ciphertext`, which is what every provider
this product connects to uses. A provider needing different credentials needs
its own encrypted column **and** an entry in
`app.core.crypto.ENCRYPTED_COLUMNS` — GAP-SEC-03 is what happens when a
ciphertext column is missed: key rotation silently makes it undecryptable.
Adding one without that entry is the defect, not the column.

A **removed** mailbox (migration 0122) has no password at all, so
`smtp_inbox.pollable` excludes it along with switched-off ones: it is never
connected to again.

## 4. What is read — and what is never downloaded

The privacy policy section 3 says "We do not read, store or use other email
in your mailbox for any other purpose", and the sealed
`tests/test_privacy_docs_truth.py` asserts that text. So:

* the mailbox is `SELECT`ed **read-only**: nothing is marked `\Seen`, nothing
  is moved, nothing in the user's mailbox changes;
* for each candidate UID only the **headers** are fetched
  (`BODY.PEEK[HEADER]`);
* the full message is downloaded only when those headers show it is ours:
  1. its `References` / `In-Reply-To` name a `messages.rfc_message_id` of an
     email Vectorae sent **for this mailbox's owner**; or
  2. it is **from** an address of a lead this owner has emailed; or
  3. it is a delivery-status notification (RFC 3464 `multipart/report;
     report-type=delivery-status`, or a mail-daemon sender) — fetched because
     the recipient it is about exists only in the body, and **discarded
     without being stored or classified** when that recipient is not one of
     this owner's leads.

Every other message is never downloaded, so it can never be stored, counted
or sent to a model. Both lookups use the same ownership join as
`_route_inbound` and the Gmail channel (R-C4), so another tenant's lead or
send can never match.

## 5. How an inbound mail is matched to a lead, and what happens when it is not

An IMAP mailbox has **no provider thread id**, so `thread_ref` is `None` and
the router's Gmail branch does not apply. In order:

1. **References.** `Message.rfc_message_id ∈ message_ids(References +
   In-Reply-To)`, scoped to the owner's leads. This is the precise match: it
   is the id the SMTP send recorded (`SendResult.rfc_message_id`). It also
   gives `matched_message`, so the reply is stored against the step it
   answers.
2. **Sender address.** `Lead.email == from_address` (lowercased, then raw),
   scoped to the owner's leads.
3. **The address the bounce names.** Only for a DSN, and only an address the
   notice itself carries in `raw["bounce"]["recipient"]` (parsed from
   `Final-Recipient` / `Original-Recipient`, or the embedded original's `To`).
   Scoped to the owner's leads.

**When none matches, nothing is guessed.** `_route_inbound` returns
`unmatched_<classification>`: the message is stored as an `InboundReply` with
`lead_id = NULL` for a human to look at, no sequence is stopped, no lead
status changes and no outcome is written. A DSN that matches nobody is not
even stored (section 4). The failure mode is "a human sees an unrouted
reply", never "the wrong lead was stopped or dropped".

## 6. Bounces

A bounce notice arrives **from a mail daemon**, so neither of the first two
matches can see it. `_dsn_details` reads RFC 3464's `message/delivery-status`
part — whose per-recipient blocks Python's email parser returns as
sub-Messages with empty bodies, so the fields are read off those headers —
and falls back to the embedded `message/rfc822` part's `To`, which many
servers send instead. It also lifts that original's own `Message-ID`, which
is set as the notice's `In-Reply-To`; that is what lets match (1) find the
send and mark it `BOUNCED`.

From there the path is the existing one: `classify_reply` returns `bounce`,
`_route_inbound` calls `sequence_engine.record_bounce`, which writes the
`BOUNCED` outcome, drops the lead, stops its enrollments and runs
`check_bounce_rate` — so the bounce-rate auto-pause now has data on the
mailboxes that actually send.

## 7. The watermark, and catching up

| Column | Meaning |
|---|---|
| `imap_uidvalidity` | the UIDVALIDITY the UID below was taken under |
| `imap_last_uid` | the highest UID looked at, ours or not |
| `last_poll_at` | when a poll last ran |
| `last_read_at` | when a poll last stored something |
| `imap_last_error` | the last failure, as a **coarse** reason only |

The watermark is used only while the server's UIDVALIDITY still matches: a
UID means nothing under a new one (RFC 3501 2.3.1.1), so the poll falls back
to a `SINCE` date window. It advances **per message**, after that message was
looked at, so a failure part-way through loses nothing — M-92's shape: the
stored cursor is what a stage has settled, not what it set out to do. It never
passes a message that failed. At most `MAX_UIDS_PER_POLL` UIDs and
`POLL_SECONDS` seconds go to one mailbox in one poll; the next poll reads on.

Until 2026-12-28 the cursor moved only for a message of ours and a poll took
200 UIDs, so 200 unrelated emails hid everything behind them for good
(GAP-OUT-40). `docs/features/reply-and-bounce-reading.md` has the present rules.

## 8. Failure handling

A mailbox that cannot be read records a coarse reason
(`smtp_inbox.ERRORS`: no stored password, no IMAP host, credential decrypt
failed, login rejected, connection failed, INBOX could not be opened) and
returns 0. **It is never deactivated.** A *send* failure is what retires a
mailbox (M-71); a wrong or unreachable IMAP host must not stop the mailbox
sending, and deactivating every mailbox would send from Gmail again (M-70,
M-71). `poll_replies` logs and moves to the next mailbox either way.

Since 2026-12-28 the owner is told, once for each outage, in the app, in Slack
and by email, and the Doctor lists the mailbox for as long as it lasts
(`docs/features/doctor-mail-health.md`).

## 9. Where it runs

`poll_replies` (`leadpilot.outreach.poll_replies`) gained the SMTP loop.
**No new beat entry**: beat runs in the API container and exactly one
container may run it (M-37), so a second schedule entry would be a second
place to get that wrong. The existing `poll-gmail-replies` entry is the home.

## 10. Logging

No address, subject, body, password or lead PII is logged — asserted with
**both** `caplog.at_level(...)` and `structlog.testing.capture_logs()`,
because `app.core.logging.get_logger` is structlog and its events do not
reach `caplog` at all (M-108). A server's own reply is never stored or
logged either: it names the mailbox and can quote the message (R-S5), which
is why `imap_last_error` holds one of six fixed strings.
