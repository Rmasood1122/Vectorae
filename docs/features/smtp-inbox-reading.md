# SMTP inbox reading: replies, bounces and opt-outs from custom mailboxes

**Poller** `app/services/smtp_inbox.py` · **Untrusted-input layer**
`app/services/imap_untrusted.py` · **Router** `route_inbound_impl` · **Task**
`leadpilot.outreach.poll_smtp_inboxes` (beat `poll-smtp-inboxes`) · **Schema** `0117` · **Tests**
`tests/test_smtp_inbox_reading.py`, `tests/test_imap_untrusted.py`,
`tests/test_smtp_inbox_router.py`, `tests/test_smtp_inbox_migration.py` · **Switch**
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
- **Endpoint.** `imap_host` / `imap_port` if set. Otherwise an IMAP host is derived **only for
  providers named in the code** (table under Hostile input); every other mailbox is read on its
  SMTP host. A known relay with no mailbox (`smtp-relay.gmail.com`) is `no_inbox`.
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
- **A recipient-only bounce is weaker evidence, and is treated so.** With no Message-ID of
  ours the report proves only that its sender knows the lead's address. It still **drops that
  one lead** -- accepted, because whoever wrote it either received our mail to that address or
  controls it, and an address that answers a cold email with a failure report is one we should
  stop mailing. But it says nothing about the campaign: its outcome is marked
  `evidence: recipient_only`, it **never counts toward the bounce-rate pause**, at most 3 are
  accepted per mailbox per sweep (the rest wait, in order, unpassed), and a lead that has
  already bounced is never bounced again, by any report.
- **Where it starts.** First poll: the day before the mailbox's first send (at most 14 days
  back), or, never sent, from now. Then by UID; a UIDVALIDITY change restarts a day back.
- **Never twice.** The watermark passes a message only once it is routed or judged not ours. A
  reply already stored is *resumed*: no second row, model call, outcome or notification. A
  Message-ID is the sender's to choose, so "already stored" means the same owner, Message-ID,
  sender, arrival time, text and lead -- and, for a report, a stored verdict of `bounce`. A
  different mail that reuses an id is routed as the new mail it is.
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
  `timeout`, `protocol_error`, `response_too_large`, `credential_decrypt_failed`, `no_inbox`,
  `route_failed`, `judge_failed`, `message_skipped`, `internal_error`), never the server's text; log lines
  carry the mailbox id, a UID and an exception class name only.
- **Budget.** 200 s per run, longest-unpolled first; 200 headers and 25 routed per mailbox,
  and no new message is opened after 45 s in one mailbox. Hitting any of these loses nothing:
  the rest is read on the next sweep. Celery's `SoftTimeLimitExceeded` is re-raised, never
  recorded as a mailbox error.

## Hostile input (security review 2026-11-25, F1-F5; re-audit N1-N4, L1)

Sign-up is open and the IMAP host is the user's, so the server and every message are untrusted.

- **One header proves nothing (F1).** `X-Failed-Recipients` is not read at all. See Delivery
  reports above; pinned by `test_f1_*`.
- **The server cannot make us read what we did not ask for (F2).** A FETCH size is only a
  request, so the client itself refuses any literal above 64 KiB (headers) or 256 KiB (a body)
  *before* allocating it, caps one connection at 24 MiB, never opens a message whose
  `RFC822.SIZE` exceeds 25 MiB, and cuts the socket after 60 s of wall clock (TLS handshake
  included) -- a socket timeout is per read, and a dripping server defeats it.
- **Headers are read, not parsed (N4).** The standard address grammar is quadratic in a `From`
  of commas (60 KB: about 30 s), so no header goes through it. One linear pass takes the first
  value of each wanted field from the first 8 KiB, keeps 1 KiB of it, and drops control
  characters (N3: PostgreSQL refuses a NUL in a bound string). The same reader supplies the
  sender and ids of an opened message. The deadline is checked between headers and the
  watermark moves after each, so a time limit never leaves it behind what was judged.
- **One bad message cannot blind a mailbox (F4).** A message that fails to *parse* is skipped
  for good (`smtp_inbox_message_skipped`, `imap_last_error = message_skipped`). One that fails
  to *route* is retried on the next 3 sweeps, the messages behind it still handled, then
  skipped; so is one whose *header* cannot be judged because the database refused or was away
  (`judge_failed`, N3). The attempt count lives in `imap_last_error`
  (`route_failed uid=<n> attempt=<k>`): there is no column for it.
- **Junk cannot starve replies (F3).** In each batch replies and opt-outs are handled before
  report-shaped mail; only *routed* messages count toward the 25; at most 25 report bodies are
  opened per run and the rest are passed over unread.
- **Credentials go only where the user pointed (F5, L1).** `smtp.<x>` is **never** guessed into
  `imap.<x>`: under a suffix anyone can register (`herokuapp.com`, `github.io`, `uk.com`,
  `vercel.app`) that host is a stranger's. The whole derivation is this table:

  | SMTP host | IMAP host read |
  |---|---|
  | `smtp.gmail.com` | `imap.gmail.com` |
  | `smtp.zoho.com` / `.eu` / `.in` / `.com.au` | `imap.zoho.<same>` |
  | `smtppro.zoho.com` / `.eu` / `.in` | `imappro.zoho.<same>` |
  | `smtp.office365.com`, `smtp-mail.outlook.com` | `outlook.office365.com` |
  | `smtp-relay.gmail.com` | none: `no_inbox`, retried daily |
  | anything else | the SMTP host itself, or the mailbox's `imap_host` |

  The Zoho rows are from memory of Zoho's documentation, **not re-checked against Zoho's pages**;
  `smtppro.zoho.com.au` and the `zoho.jp` / `zohocloud.ca` / `zoho.sa` / `zoho.uk` data centres
  are unverified and deliberately absent. Before connecting, every address the host resolves
  to must be public (`host_not_allowed` for loopback, private, link-local, multicast,
  unspecified, reserved); TCP goes to the address that was checked and TLS verifies the name.
- **A refused login waits a day.** `auth_failed`, `host_not_allowed` and `no_inbox` are not retried for
  24 h, so reading cannot lock the provider account that sending also uses. A future settings
  PATCH must clear `imap_last_error` to retry at once.

## Before the switch may be turned ON

- [ ] These fixes are merged and deployed (the whole stack, re-audit included).
- [ ] One poller run against **PostgreSQL**. Everything here ran on SQLite, which accepts what
      PostgreSQL refuses (N3 was exactly that). No test under `tests/integration/` exercises the
      poller: none could be executed where this was written (no PostgreSQL), and an unexecuted
      test is not evidence. Missing: a `tests/integration` case that sends one message from a
      `CustomSmtpAccount`, runs `poll_all` against the fake IMAP server and asserts the reply row.
- [ ] Privacy-policy wording for reading a customer's mailbox signed off (founders + lawyer).
- [ ] An alert on `smtp_inbox_poll_failed` / a non-null `imap_last_error`: today nobody is told.
- [ ] The cost accepted: up to 200 s of one worker per sweep, 60 s per mailbox.

## How it ships (R-C2)

Five stacked PRs, each inert until the last: the migration alone (the worker deploys beside
the API and only the API migrates, so the model must not name a column before it exists); the
model columns and the router seam; the hostile-input layer; the poller, its task and switch;
the beat entry with this spec.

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
- **Forged reports.** The "mail-system sender" test is a shape, not a proof: anyone can send
  from `mailer-daemon@` their own domain. A forged report drops the one lead it names (see
  recipient-only bounces above) and can do nothing else.
- **Most providers need `imap_host`**, which has no API or UI yet: outside the table above a
  mailbox whose IMAP host differs from its SMTP host shows `connect_failed` and is not read.
- **A flood of recipient-only reports holds the watermark** at 3 per sweep; mail behind it is
  still read each sweep, but only within the 200-header window.
- **Privacy wording is a founder + lawyer follow-up**; no published text changes here. The poll
  reads those six header fields of *every* new INBOX message, and reply text goes to the
  model exactly as Gmail replies do.
- **Verified offline only**: a fake IMAP server and SQLite; no real provider, no PostgreSQL.
