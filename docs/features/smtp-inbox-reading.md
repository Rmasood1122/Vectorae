# SMTP inbox reading: replies, bounces and opt-outs from custom mailboxes

**Poller** `app/services/smtp_inbox.py` · **Router** `route_inbound_impl` · **Task**
`leadpilot.outreach.poll_smtp_inboxes` (beat `poll-smtp-inboxes`) · **Schema** `0117` · **Tests**
`tests/test_smtp_inbox_reading.py`, `tests/test_smtp_inbox_router.py` · **Kill switch**
`smtp_inbox_reading_enabled` (default on)

Since M-70 email leaves from custom SMTP mailboxes and nothing read their inboxes: a reply did
not stop the sequence, a bounce did not count toward the bounce-rate pause, and "stop emailing
me" sent as a reply was never honoured -- a compliance exposure, not a missing feature.

## What it does

Every sweep, each **active** mailbox is opened over IMAP (TLS, port 993, its own SMTP username
and password) and what is found goes through the **same** `route_inbound_impl` as Gmail replies.

- **Read-only.** INBOX is opened `readonly=True`; every fetch is `BODY.PEEK`. Nothing is flagged.
- **Endpoint.** `imap_host` / `imap_port` if set; else `smtp.<x>` becomes `imap.<x>`, other hosts
  are kept, and the two Microsoft SMTP hosts map to `outlook.office365.com`.
- **What may be opened.** Of each new message only seven header fields are read (From,
  Message-ID, In-Reply-To, References, Content-Type, Auto-Submitted, X-Failed-Recipients). The
  body (first 256 KiB) is fetched only when it (a) answers a Message-ID this owner sent, (b) is
  from a lead this owner has emailed, or (c) is shaped like a delivery report. Anything else is
  never fetched, stored, logged or classified; mail from the owner's own mailboxes is skipped.
- **Delivery reports.** Routed only when `Action: failed` (or `X-Failed-Recipients` with no
  status part) **and** the report resolves to one of this owner's sends: by the returned
  original's Message-ID, or, with none, by a failed recipient this very mailbox emailed in the
  last 14 days. Somebody else's bounce, a delay notice and an unresolvable report are discarded
  unstored. The classifier gets the human-readable part only, never the returned original.
- **Where it starts.** First poll: the day before the mailbox's first send (at most 14 days
  back), or, never sent, from now. Then by UID; a UIDVALIDITY change restarts a day back.
- **Never twice.** The watermark passes a message only once it is routed or judged not ours. A
  reply already stored (same owner, same Message-ID) is *resumed*: no second row, model call,
  outcome or notification.
- **One worker per mailbox.** An atomic 10-minute claim on `last_poll_at` (two beats, M-37).
- **Failure.** One mailbox failing never stops the next and never changes `is_active`. It gets
  a coarse `imap_last_error` (`auth_failed`, `connect_failed`, `tls_failed`, `timeout`,
  `protocol_error`, `credential_decrypt_failed`, `internal_error`), never the server's text;
  the log line carries the mailbox id only.
- **Budget.** 200 s per run, longest-unpolled first; 200 headers and 25 routed per mailbox.

## Why one PR (R-C2)

Two commits, each under the limit and reviewable as two PRs: the seam (migration, model, the
router's two optional arguments), inert on its own, and the poller, which cannot store or
resume a reply without it. Neither half is useful in production without the other.

## Limits (known, not fixed here)

- **INBOX only.** A reply filed into Junk or another folder by the provider is not seen.
- **Rewritten Message-IDs.** A provider that replaces our Message-ID breaks (a); replies then
  match by the lead's address and bounces by the failed recipient.
- **Cannot be read at all:** Microsoft 365 with basic-auth IMAP disabled (the default) and SMTP
  relays with no mailbox. They show `auth_failed` / `connect_failed`; sending is unaffected.
- **Inactive mailboxes are not read**; their replies wait until the mailbox is re-enabled.
- **No API or UI yet** for `imap_host` / `imap_port` / `imap_last_error`; they are columns only.
- **Forged reports.** A send's recipient knows its Message-ID and can forge a report that
  drops that one lead.
- **Privacy wording is a founder + lawyer follow-up**; no published text changes here. The poll
  reads those seven header fields of *every* new INBOX message, and reply text goes to the
  model exactly as Gmail replies do.
- **Verified offline only**: a fake IMAP server and SQLite; no real provider, no PostgreSQL.
