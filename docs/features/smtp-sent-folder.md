# Sent copies for custom SMTP mailboxes

**Status:** built 2026-12-15 on `claude/exciting-davinci-sdtl68`. Not merged,
not deployed. Not verified against either live mailbox (R-S2 blocks an agent
from using the stored credentials).

## The defect

A founder reported that mail Vectorae sends does not appear in the Sent folder
of their Outlook or Private Email mailboxes.

It never did, and it never could. **SMTP hands a message to the recipient's
side and writes nothing to the sender's own mailbox** — the protocol has no
concept of a Sent folder. `SmtpChannel.send` calls
`smtplib.SMTP.send_message` and stops there; a search of `app/` for an IMAP
`APPEND`, a `saveToSentItems`, or any "sent folder" handling returned nothing.

What hid it is Gmail: Gmail's own SMTP server files a copy in the sender's
Sent folder by itself, so for the Gmail mailboxes this product started with,
sent mail appeared without anyone writing code for it. Microsoft 365's SMTP
AUTH and Namecheap Private Email do not. The owner therefore had no record in
their mailbox of what went out, and a bounce notice arrived with no sent
message to sit under.

Measured on this account through the connector (`list_smtp_accounts`,
2026-12-15): both mailboxes are **custom SMTP**, so both were affected.

| Mailbox | SMTP host | Sends today | `test_smtp_account` |
|---|---|---|---|
| `carladuggan@toplines.online` | `smtp.office365.com:587` | 0 | **login FAILS** |
| `akash@toplines.online` | `mail.privateemail.com:587` | 5 | login accepted |

The Microsoft mailbox's SMTP login was tested through the connector on
2026-12-15 and **failed**, which is a larger problem than its Sent folder:
that mailbox is not sending at all, and `sends_today: 0` agrees. Nothing can
appear in its Sent folder because nothing leaves it. Microsoft disabling SMTP
AUTH basic authentication is the likely cause and fits the reported
end-of-December-2026 default-off, but the failure is a connection-or-login
error and this product stores only a coarse reason, so the exact cause is
unconfirmed. Either way the remedy is the same: connect that mailbox through
Microsoft 365 OAuth, which restores sending, files its own Sent copy and lets
`ms365_inbox` read bounces back.

Neither is connected through Microsoft 365 OAuth, so the Graph send path
(`app/integrations/microsoft365.py`) — which does not have this problem, see
below — was not in use for either.

## What was built

After a send has **already succeeded**, the exact bytes that were transmitted
are filed in the mailbox's own Sent folder by IMAP `APPEND`
(`app/services/smtp_sent_folder.py`). `APPEND` is legal in the authenticated
state (RFC 3501 6.3.11), so no folder is `SELECT`ed.

Load-bearing decisions:

- **The sent bytes, not a rebuild.** `file_sent_copy` takes the `msg.as_bytes()`
  the SMTP conversation sent. A second render could differ from what the
  recipient received, and the compliance headers — R-L2's one-click
  unsubscribe pair among them — are already on those bytes. This module adds
  no header and changes no byte.
- **This is not a send path (R-L1).** It runs only after success, it transmits
  to nobody, and every failure is swallowed. A mailbox whose IMAP refuses the
  credentials still sends; the only consequence is an uncopied message and a
  coarse reason on the row. It must never fail a message or cause a resend —
  the recipient already has it. Asserted by
  `test_a_failing_copy_does_not_fail_the_send`.
- **The server says which folder, not a name list.** RFC 6154 SPECIAL-USE
  first: the server flags its own `\Sent`, which no name list can know
  (localised names, `INBOX.` prefixes, "Sent Items" vs "Sent"). Only if the
  server advertises none are `SENT_FOLDER_CANDIDATES` tried, and only names
  the server's own `LIST` reply contains — never a blind `APPEND`, which on
  some servers **creates** the folder it was given. Measured shapes: Microsoft
  names it `Sent Items`; Private Email puts it at `INBOX.Sent` under a `.`
  delimiter, so a bare `Sent` does not exist there.
- **A `\Noselect` folder is never chosen.** It is a container, not a mailbox,
  and an `APPEND` to it fails.
- **Filed `\Seen`.** The owner did not receive this message; an unread count
  that grows with every send is noise.
- **The folder is cached** on `custom_smtp_accounts.sent_folder`, so the
  discovery `LIST` runs once per mailbox and not once per send. A cached name
  that stops working is re-discovered **once**, so a renamed folder costs one
  failed append and not every future copy.
- **Short timeout.** `APPEND_TIMEOUT = 15`. The message is already delivered,
  so a slow IMAP server must not hold the send task.
- **It commits nothing.** `SmtpChannel.send` is called by `send_message_impl`
  with work already pending on that session and inside a `try` whose handlers
  call `session.rollback()` — the GDPR erasure branch among them. A commit
  here would persist the caller's half-finished transaction and put part of it
  beyond that rollback's reach. So `_record` sets the two attributes and the
  caller's next commit carries them; a transaction that rolls back loses the
  cached folder and re-discovers it next time, which costs one `LIST`. The
  first version of this module did commit, which is the M-99 shape; pinned by
  `test_nothing_is_committed_by_the_bookkeeping`.

### Microsoft mailboxes cannot be served this way

`outlook.office365.com` has **refused basic authentication for IMAP and POP
since 2022**. A Microsoft mailbox added as custom SMTP would therefore get a
rejected login on every send — a guaranteed failed connection plus its
timeout, once per message. So it is not dialled at all: `IMAP_NEEDS_OAUTH`
skips it and records `ERROR_NEEDS_OAUTH`, which names the route that does
work.

That route is connecting the mailbox through **Microsoft 365**
(`/integrations/microsoft365/auth-url`). Graph's `/me/sendMail` files its own
Sent copy — `saveToSentItems` defaults to true, and a MIME send carries no
JSON wrapper that could set it false — so nothing needed fixing on that path,
and the same connection is what lets `ms365_inbox` read bounces back
(GAP-OUT-22). **Unverified:** whether Sent Items is in fact populated for
this product's MIME sends has not been observed against a live tenant.

Separately, and founder-side: Microsoft is turning **SMTP AUTH basic
authentication off by default** in existing Exchange Online tenants, reported
as end of December 2026. The `carladuggan@` mailbox sends with a password, so
it is on a deadline regardless of this change. I could not confirm the date
against Microsoft's own post — treat it as a prompt to check, not a fact.

### A second defect found on the way

`smtp_inbox.imap_endpoint` derives the IMAP host by turning a leading `smtp.`
into `imap.`. For `smtp.office365.com` that gives **`imap.office365.com`,
which is not a Microsoft endpoint at all**, so the inbox poll for that mailbox
could never have connected — it was failing on a hostname, before
authentication was ever reached. `KNOWN_IMAP_HOSTS` now maps it to
`outlook.office365.com`. That host still needs OAuth, so this does not make
the mailbox readable; it makes the failure honest.

## Settings

`smtp_save_to_sent_enabled`, **default True** — unusual here, where flags
default off. Filing runs only after a successful send and every failure is
swallowed, so switching it on cannot cost a message; switching it off costs
the owner their own Sent folder. Operator-settable in `/admin/settings` with
no deploy.

## Schema

Migration `0138_smtp_sent_copy`, two nullable columns on
`custom_smtp_accounts`:

- `sent_folder` — the discovered folder. NULL means "not discovered yet".
- `sent_copy_last_error` — a **coarse** reason from `smtp_sent_folder.ERRORS`,
  never the server's own reply, which names the mailbox and can quote the
  message (R-S5). NULL means the last attempt did not fail.

Neither gates a send.

## Bounces

Nothing was changed, because nothing is broken there. A bounce (an NDR) is
delivered **by the remote server into the mailbox's Inbox**, like any other
mail; this product reads that mailbox read-only and never moves or hides
anything. What was missing was the other half of the conversation: with a Sent
copy now filed, a bounce has the message it refers to sitting in the same
mailbox. Reply and bounce *recording* inside Vectorae is GAP-OUT-19 (IMAP,
shipped) and GAP-OUT-22 (Microsoft 365, built, unmerged).

## Tests

`tests/test_smtp_sent_folder.py` — 30, all executed. Two sabotages, each red
on the right test:

1. Dropping the `KNOWN_IMAP_HOSTS` lookup → `imap.office365.com` is derived
   again, caught by `test_office_365_does_not_derive_imap_office365_com`.
2. Removing the call from `SmtpChannel.send` → caught by
   `test_a_successful_send_files_the_bytes_it_sent`, which drives `send()`
   itself. An **earlier version of that test called the helper directly and
   passed with the call removed** — the M-80 shape, a wiring test that does
   not test the wiring. It was rewritten.

`tests/conftest.py` gains an autouse `no_sent_copy_imap`, because a successful
send now opens an IMAP connection and the offline-network guard fails any test
that reaches for one (R-G6). It is stubbed at `file_sent_copy` and **not** at
`smtp_inbox.login`, which the inbox tests drive through the real `connect`.

## Open

- Not verified against either live mailbox. Whether `mail.privateemail.com`
  accepts this `APPEND`, and under which folder name, is unproven until a real
  send runs (R-S2).
- Every send now opens one extra IMAP connection. Sends are paced and capped
  at 25/day per mailbox, so the cost is small, but it is not free and no
  connection is pooled or reused across the messages of one sweep.
- `sent_copy_last_error` is written but surfaced nowhere: no screen or
  connector tool reads it, so an owner whose copies are failing learns it from
  the worker log. Reported, not fixed (R-C1).
- The Microsoft 365 path's Sent Items behaviour is assumed from Microsoft's
  documented default, not observed.
- A folder whose name is not ASCII is decoded from IMAP UTF-7 for the
  comparison but handed back to `APPEND` as a plain string, which `imaplib`
  does not re-encode to UTF-7 -- so a localised Sent folder ("Gesendete
  Elemente" is still ASCII; a Cyrillic or CJK one is not) would be refused
  and recorded as `ERROR_APPEND`. Not hit by either mailbox here.
- The test file is not sealed (GAP-GATE-06's open enumeration).
