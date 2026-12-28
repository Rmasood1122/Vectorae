# Reading a Microsoft 365 mailbox: replies and bounces (GAP-OUT-22)

**Status:** built, not merged, not verified against a live tenant (R-G6 — the
offline suite fakes every Graph call).
**Needs a reconnect:** `Mail.Read` is requested at connect from this change
on. A mailbox connected before it does **not** gain the scope, so its owner
must disconnect and reconnect, exactly as `Mail.Send` required.

## The problem

Microsoft 365 sits **above** Gmail in the mailbox picker
(`app/workers/outreach_tasks.py` — custom SMTP → Microsoft 365 → Gmail), so
for an owner whose only mailbox is Microsoft it sends **every** email — and
nothing read that mailbox back. `Microsoft365Channel.fetch_replies` raised
`ChannelNotReady`, and `poll_replies` iterated `GmailAccount` and
`smtp_inbox.pollable` only. Three live consequences:

* a reply — including a "stop" written in one — did not end the sequence,
  which R-L2 requires;
* a bounce was never recorded, so the bounce-rate pause could not fire;
* the Analytics reply figures undercounted.

And one worse than invisible. **Graph answers `/me/sendMail` with 202
*Accepted* and Exchange can still refuse the message downstream.** A
`550 5.7.708 Service unavailable. Access denied, traffic not accepted from
this IP` is exactly that: the send is accepted, the delivery is refused, the
notice arrives in this mailbox minutes later. So a run marks messages `sent`
that were never delivered, and the only record of it sits unread. Observed
live: 102 messages recorded `sent`, `0` failed, with delivery notices in the
mailbox.

This is also why classifying the **send response** would not have helped,
and why this reader had to come first.

## What is read

Four folders, by Graph's well-known names:

| Folder | Why |
|---|---|
| `inbox` | where a reply or a notice normally lands |
| `junkemail` | where either gets misfiled |
| `archive` | where a rule files it |
| `deleteditems` | where a rule deletes it |

**Four folders are deliberately not read:** `sentitems`, `drafts`, `notes`,
`conversationhistory`. They hold no inbound mail about our own sends, so
reading them would add nothing a reply or a bounce needs, and
`docs/PRIVACY_POLICY.md` states *"We do not read, store or use other email
in your mailbox for any other purpose."* Both lists are constants
(`FOLDERS`, `FOLDERS_NOT_READ`) and both are asserted, so the omission is a
decision in code rather than an oversight —
`tests/test_microsoft365_inbox.py::TestWhichFoldersAreRead`.

Widening that set is a **legal** decision, not a code one. The policy is
sealed (R-G1) and an agent may not edit it.

## How the privacy promise is kept in code

The Graph permission is necessarily broader than the behaviour — `Mail.Read`
grants the mailbox, exactly as an IMAP login does on the SMTP path. So the
narrowing lives in the triage, and it happens **before any body is
downloaded**:

1. The folder listing passes `$select=id,internetMessageId,conversationId,
   subject,from,receivedDateTime`. `$select` is the control, not an
   optimisation: without it Graph returns `bodyPreview` for every message in
   the folder, so the listing alone would disclose the opening of mail this
   product has no business reading.
2. A message is **opened** only when its sender is a lead this owner has
   emailed (`smtp_inbox.emailed_addresses` — the same owner-scoped join the
   IMAP path and the Gmail channel use, R-C4), or when it looks like a
   delivery notice.
3. A notice is **kept** only if the recipient it names is one of this
   owner's leads. Otherwise it is dropped unstored and unclassified, with a
   log line that carries no mail content.

A stranger's mail in the same inbox is listed and never fetched —
`test_a_stranger_is_never_opened`.

### A known narrowing against the IMAP path

The IMAP triage can also match on the `References` chain. Graph's message
listing carries no `References` header, and this channel's own send records
no `conversationId` (Graph's 202 has no body to read one from), so a reply
sent from an address we never wrote to is **not** recognised here. That errs
toward opening fewer messages, which is the right direction to err in.

### Detecting a notice Exchange did not send from a postmaster

Exchange sends its NDR from the recipient's own server, not from a daemon
address — the live 5.7.708 arrived that way. So the sender test
(`smtp_inbox.is_mailer_daemon`) is not enough and the **shape of the
subject** is tested too, matched on the start only, so an ordinary reply
that uses the word "undeliverable" is not reclassified as a bounce
(`test_a_reply_mentioning_undeliverable_is_not_treated_as_a_notice`).

## One parser, not two

Every MIME decision — is this a delivery notice, which recipient does it
name, what is its status code, how does it thread — is made by the **same**
functions the IMAP path uses, reached through public names on
`app/services/smtp_inbox.py` (`is_delivery_notice`,
`delivery_notice_details`, `emailed_addresses`, `our_message_ids`,
`to_inbound`).

That is why the raw RFC 5322 bytes are fetched (`/messages/{id}/$value`)
instead of using Graph's JSON message object: **Graph's JSON exposes only
the human-readable body, not RFC 3464's structured
`message/delivery-status` part** — the only place a notice states which
recipient failed (`Final-Recipient`) and with what code (`Status`). A
Graph-shaped parser would have had to guess the bounced recipient from
prose while the IMAP path read it from a header, and two channels
disagreeing about which send bounced is a worse outcome than one extra HTTP
call.

`fetch_mime` does not go through `BaseHttpAdapter.call`, which parses JSON
and is typed to return a dict. It shares the circuit breaker and the token,
and deliberately does **not** retry — see the watermark below. A 403 or 404
on **one** message is skipped; anything else stops that folder, so nothing is
silently passed over.

Its error carries **fixed text, never the provider's**. The first version
raised `ExternalAPIError(..., f"{type(exc).__name__}: {exc}")` inside an
except handler, which is what ERRORS.md section 5 forbids and what the AST
scan in `tests/test_gaps_sweep_2.py` exists to catch. Worth recording *how*
that was caught: `quick_gate` reported **PASSED** on the commit that
contained it, because the 60-file cap dropped 290 of the 405 selected files
and that scan was among them (GAP-GATE-07's stated residual). Only the whole
offline suite found it — along with a third test pinning the old limitation,
in `tests/test_microsoft365_oauth.py`. On a diff that touches
`app/db/models.py`, a green quick gate is not sufficient evidence.

## The watermark, and the clock bug it caught

`poll_account` advances `last_read_at` **per message, after that message was
looked at** (M-92), ours or not, and never past one that failed. Folders are read
page by page, `MAX_PAGES_PER_FOLDER` pages of `MAX_PER_FOLDER` at most in one
poll. The four folders share one watermark, so it stops at the folder that was
read least far; a message that is read twice is recognised and not handled twice.

Until 2026-12-28 it moved only for a message of ours and a poll read one page of
50 for each folder, so 50 unrelated emails hid everything behind them for good
(GAP-OUT-40). `docs/features/reply-and-bounce-reading.md` has the present rules.

The received time is taken from **Graph's `receivedDateTime`**, not from the
MIME `Date:` header. The first version used `Date:`, and a test caught what
that costs: `Date:` is written by the sender, so it can be absent, skewed or
dishonest, and `$filter` runs on `receivedDateTime` — a watermark in the
other clock pushed to "now" for a message with no `Date` and would have
skipped everything behind it for ever
(`test_the_watermark_uses_graphs_clock_not_the_senders_date`).

A first poll looks back `FIRST_POLL_DAYS` (2), so a newly connected mailbox
is not read from the beginning of its history.

## A read failure never retires the mailbox

`poll_account` records a **coarse** reason on the row
(`read_last_error`, one of `ms365_inbox.ERRORS`) and returns 0. It never
deactivates: a **send** failure is what retires a mailbox (M-71), and a
missing `Mail.Read` consent must not stop this mailbox sending. A folder
this tenant does not have (Archive is absent in some tenants) answers 404
and the remaining folders are still read.

Since 2026-12-28 the owner is told, once for each outage, in the app, in Slack
and by email, also when `Mail.Read` was never granted, and the Doctor lists the
mailbox for as long as it lasts (`docs/features/doctor-mail-health.md`).

## Compliance

No send-path and no compliance code changed (R-L1). Every message is handed
to the **existing** `route_inbound_impl`, which is what applies suppression,
stop-word handling, unsubscribe-by-reply and bounce recording — and which
already passes reply text through `prompt_safety` before any model sees it
(R-L5).

## Schema

Migration `0129_microsoft365_inbox` adds three nullable columns to
`microsoft365_accounts`: `last_poll_at`, `last_read_at`, `read_last_error`.
Additive, so an existing row is untouched; a NULL `last_read_at` means
"never read", which the service turns into the bounded first-poll window.
`downgrade()` drops all three.

## What this does NOT do

* **It does not act on a tenant-wide block.** A 5.7.708 is *visible* and since
  GAP-OUT-25 it no longer counts as a bounce of the person; nothing yet reads "every recipient is failing with
  5.7.x" and switches the mailbox off, so a resumed campaign can still burn
  sends against a blocked tenant. That is the next change, and it must be
  driven off the **notice**, not off the send response.
* **No warm-up ramp.** A newly connected Microsoft mailbox may still send its
  full `MICROSOFT365_DAILY_CAP` on day one, which is how the live block
  happened.
* **Nothing answers a reply.** Routing a reply is not drafting one.
* **It does not verify a tenant's real behaviour.** Graph's responses are
  faked in the suite. The first live poll is the first real test.
* **It does not categorise all mail in the mailbox.** See the privacy
  section: that is a legal question, not an engineering one.
* **Its test file is not sealed** (GAP-GATE-06).
