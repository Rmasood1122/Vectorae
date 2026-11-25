# SMTP inbox reading: replies, bounces and opt-outs from custom mailboxes

**Poller** `app/services/smtp_inbox.py` · **Router** `route_inbound_impl` · **Task**
`leadpilot.outreach.poll_smtp_inboxes` (beat `poll-smtp-inboxes`) · **Schema** `0117` · **Tests**
`tests/test_smtp_inbox_reading.py`, `tests/test_smtp_inbox_router.py` · **Switch**
`smtp_inbox_reading_enabled` (**default OFF**)

Since M-70 email leaves from custom SMTP mailboxes and nothing read their inboxes: a reply did
not stop the sequence, a bounce did not count toward the bounce-rate pause, and "stop emailing
me" sent as a reply was never honoured -- a compliance exposure, not a missing feature.

## Off by default

Founder decision 2026-11-25: the feature ships **switched off**. `smtp_inbox_reading_enabled`
defaults to `False`, and while it is off the poll connects to nothing and reads nothing. An
operator turns it on per deployment in `/admin/settings` (no deploy needed). Why: reading a
customer's own mailbox is new processing, and the privacy-policy wording for it is a founder +
lawyer follow-up -- the published text must say it before the product does it. Until it is on,
the exposure in the paragraph above stands for SMTP mailboxes.

## What it does

When the switch is on: every sweep, each **active** mailbox is opened over IMAP (TLS, port 993, its own SMTP username
and password) and what is found goes through the **same** `route_inbound_impl` as Gmail replies.

- **Read-only.** INBOX is opened `readonly=True`; every fetch is `BODY.PEEK`. Nothing is flagged.
- **Endpoint.** `imap_host` / `imap_port` if set; the two Microsoft SMTP hosts map to
  `outlook.office365.com`; `smtp.<x>` becomes `imap.<x>` only when `<x>` is still the user's own
  domain (see Hostile input); otherwise the SMTP host itself is used.
- **What may be opened.** Of each new message only six header fields are read (From,
  Message-ID, In-Reply-To, References, Content-Type, Auto-Submitted). The body (first 256 KiB)
  is fetched only when it (a) answers a Message-ID this owner sent, (b) is from a lead this
  owner has emailed, or (c) is `multipart/report` from a mail-system address. Anything else is
  never fetched, stored, logged or classified; mail from the owner's own mailboxes is skipped.
- **Delivery reports.** Believed only for their **structure** (RFC 3464): `multipart/report`,
  from `mailer-daemon` / `postmaster` / `mail-daemon`, with a `message/delivery-status` part
  saying `Action: failed`, **and** resolving to one of this owner's sends. A returned original
  whose Message-ID is in **our** shape names one send: that one, or the report is discarded.
  With any other id (a provider rewrote ours) or none, it resolves by the failed recipient: an
  owned lead **this very mailbox** emailed in the last 14 days, the most recent send. Such a
  report is a **bounce and nothing else**: the model is not asked, so its text cannot become
  an opt-out, a suppression or a reply. Everything else is discarded unstored.
- **Where it starts.** First poll: the day before the mailbox's first send (at most 14 days
  back), or, never sent, from now. Then by UID; a UIDVALIDITY change restarts a day back.
- **Never twice.** The watermark passes a message only once it is routed or judged not ours. A
  reply already stored (same owner, same Message-ID) is *resumed*: no second row, model call,
  outcome or notification.
- **Nothing is not a reply.** A body fetch answered with no data (a UID that left INBOX after
  its header was read -- imaplib returns `OK, [None]` -- or `NIL`, or an empty literal) is
  never stored or classified; a header answered without a literal, or a UID the server leaves
  out of its answer altogether, cannot be judged. All three are logged
  (`smtp_inbox_message_skipped`, mailbox id + UID, `empty_body` / `no_header` / `no_answer`),
  counted as skipped, and the watermark **passes** them: the message is gone, and retrying it
  every sweep is the F4 failure mode.
- **One worker per mailbox.** An atomic 10-minute claim on `last_poll_at` (two beats, M-37).
- **Failure.** One mailbox failing never stops the next and never changes `is_active`. It gets
  a coarse `imap_last_error` (`auth_failed`, `host_not_allowed`, `connect_failed`, `tls_failed`,
  `timeout`, `protocol_error`, `response_too_large`, `credential_decrypt_failed`,
  `route_failed`, `message_skipped`, `internal_error`), never the server's text; log lines
  carry the mailbox id, a UID and an exception class name only.
- **Budget.** 200 s per run, longest-unpolled first; 200 headers and 25 routed per mailbox,
  and no new message is opened after 45 s in one mailbox. Hitting any of these loses nothing:
  the rest is read on the next sweep. Celery's `SoftTimeLimitExceeded` is re-raised, never
  recorded as a mailbox error.

## Hostile input (security review 2026-11-25, F1-F5)

Sign-up is open and the IMAP host is the user's, so the server and every message are untrusted.

- **One header proves nothing (F1).** `X-Failed-Recipients` is not read at all. See Delivery
  reports above; pinned by `test_f1_*`.
- **The server cannot make us read what we did not ask for (F2).** A FETCH size is only a
  request, so the client itself refuses any literal above 64 KiB (headers) or 256 KiB (a body)
  *before* allocating it, caps one connection at 24 MiB, never opens a message whose
  `RFC822.SIZE` exceeds 25 MiB, and cuts the socket after 60 s of wall clock (TLS handshake
  included) -- a socket timeout is per read, and a dripping server defeats it.
- **One bad message cannot blind a mailbox (F4).** A message that fails to *parse* is skipped
  for good (`smtp_inbox_message_skipped`, `imap_last_error = message_skipped`). One that fails
  to *route* is retried on the next 3 sweeps, the messages behind it still handled, then
  skipped. The attempt count lives in `imap_last_error` (`route_failed uid=<n> attempt=<k>`):
  there is no column for it.
- **Junk cannot starve replies (F3).** In each batch replies and opt-outs are handled before
  report-shaped mail; only *routed* messages count toward the 25; at most 25 report bodies are
  opened per run and the rest are passed over unread.
- **Credentials go only where the user pointed (F5).** `smtp.com` and `smtp.co.uk` are never
  rewritten to `imap.com` / `imap.co.uk`: with no public-suffix list, a bare TLD, a label of
  four letters or fewer under a country code, and a numeric tail are left alone. Before
  connecting, every address the host resolves to must be public (`host_not_allowed` for
  loopback, private, link-local, multicast, unspecified, reserved); TCP goes to the address
  that was checked and TLS still verifies the name.
- **A refused login waits a day.** `auth_failed` and `host_not_allowed` are not retried for
  24 h, so reading cannot lock the provider account that sending also uses. A future settings
  PATCH must clear `imap_last_error` to retry at once.

## How it ships (R-C2)

Four stacked PRs, each inert until the last: the migration alone (the worker deploys beside
the API and only the API migrates, so the model must not name a column before it exists); the
model columns and the router seam; the hostile-input layer; the poller, its task and switch.

## Limits (known, not fixed here)

- **INBOX only.** A reply filed into Junk or another folder by the provider is not seen.
- **Bounces that are not RFC 3464 are not recognised**: Exim-style plain-text bounces, and
  reports sent from a system mailbox other than the three names above (Exchange's
  `MicrosoftExchange...@`). They go unseen rather than being trusted.
- **A forged From is still believed**, exactly as on the Gmail path: mail claiming to be from a
  lead's address is routed as that lead's reply. SPF/DKIM results are not read.
- **Under a flood of report-shaped mail real bounces are passed over** (25 per run), so the
  bounce-rate pause can under-count while it lasts.
- **A server answering just under every cap** can still cost about 24 MiB and 60 s per mailbox
  per sweep.
- **Rewritten Message-IDs.** A provider that replaces our Message-ID breaks (a); replies then
  match by the lead's address and bounces by the failed recipient.
- **Cannot be read at all:** Microsoft 365 with basic-auth IMAP disabled (the default) and SMTP
  relays with no mailbox. They show `auth_failed` / `connect_failed`; sending is unaffected.
- **Inactive mailboxes are not read**; their replies wait until the mailbox is re-enabled.
- **No API or UI yet** for `imap_host` / `imap_port` / `imap_last_error`; they are columns only.
- **Forged reports.** A send's recipient knows its Message-ID and can forge a report that
  drops that one lead. A report with no id of ours needs only the lead's address and a send
  from this mailbox in the last 14 days; it too drops that one lead and nothing else.
- **Privacy wording is a founder + lawyer follow-up**; no published text changes here. The poll
  reads those six header fields of *every* new INBOX message, and reply text goes to the
  model exactly as Gmail replies do.
- **Verified offline only**: a fake IMAP server and SQLite; no real provider, no PostgreSQL.
