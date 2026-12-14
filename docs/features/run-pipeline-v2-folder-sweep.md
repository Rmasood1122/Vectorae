# Folder sweep: which mail belongs to which strategy

Phase P13 of `docs/program/run-pipeline-v2/STEPS.yaml`, step **P13.4**. Steps
P13.1 (Gmail Spam), P13.2 (SMTP Junk) and P13.3 (Sent) are **not** in this
change; what each mailbox reads today is stated below so nobody assumes more.

The owner's words: *"Vectorae check every Folder included Inbox Spam Junk and
Sent folder and detect every mail related to that Strategy Get Details"*.

This change builds the middle of that sentence — **"detect every mail related
to that Strategy"** — as one new module, `app/services/inbound_match.py`. It
reads no mailbox, changes no folder list, and is called by nothing yet (see
"Wiring").

## What is read today, per mailbox

| Mailbox | Folders read | Where |
|---|---|---|
| Microsoft 365 | Inbox, Junk Email, Archive, Deleted Items | `app/services/ms365_inbox.py:79` (FOLDERS) |
| Custom SMTP (IMAP) | INBOX only | `app/services/smtp_inbox.py:68` (MAILBOX) |
| Gmail | inbox only, our own sends excluded | `app/integrations/gmail.py:401` (in:inbox) |

So "Spam" and "Junk" are read on Microsoft 365 only. A reply that lands in
spam on Gmail, or in Junk on an IMAP mailbox, is not seen today. Closing that
is P13.1 and P13.2, each its own change to a file this one does not touch.

## The Sent folder is NOT read

Plainly: **no mailbox's Sent folder is read, on any provider, and this change
does not start reading it.**

`app/services/ms365_inbox.py:83` (FOLDERS_NOT_READ) excludes `sentitems` by
name, on purpose. Two reasons are written in that module: Sent holds no
inbound mail about our sends (what we sent is already in the `messages`
table), and the privacy policy commits to not reading other mail in the
mailbox. Reading more of a customer's mailbox is a change to that commitment,
and the policy is sealed.

The owner asked for Sent. On 2026-12-13 he also said he has no lawyer yet and
that legal-gated work waits. P13.3 therefore stays parked until he decides
what Sent is wanted *for*. If the answer is "to see what we sent to this
strategy's leads", that already exists without opening the folder: every send
is a `messages` row tied to its sequence and strategy.

## Matching a mail to a strategy

Before this change an inbound mail was matched to a **lead**
(`app/workers/outreach_tasks.py:2168` (_route_inbound)) and never to a
strategy, so "related to that Strategy" had no query behind it.

`app/services/inbound_match.py:166` (match) decides it from data already
stored, in a fixed order:

1. **`message_id`** — one of *our own* Message-IDs appears in the mail's
   `References` / `In-Reply-To` chain. We store that id when we send
   (`Message.rfc_message_id`). This is evidence about the conversation
   itself: it still holds when a colleague answers from a different address,
   and it settles which strategy when two of them wrote to the same person.
   When several of our ids are in the chain, the last one is the parent
   (`app/services/inbound_match.py:129` (_by_message_id)).
2. **`sender`** — the From address is a lead **this owner has emailed**: a
   lead with a `messages` row that has a `sent_at`
   (`app/services/inbound_match.py:147` (_by_sender)). Used only when step 1
   found nothing, and only when it names exactly one lead.
3. **`unmatched`** — everything else, with a reason.

The three bases are a closed set (`app/services/inbound_match.py:65` (BASES)).

### Never guessed

An unmatched mail is reported unmatched. There is no name matching, no
company-domain matching and no "most recent lead". The reasons:

| Reason | Meaning |
|---|---|
| `no_owner` | no owning account was given, so nothing may match |
| `nothing_to_match_on` | no well-formed Message-ID in the chain and no usable From address |
| `sender_not_emailed` | the sender is not a lead this owner has emailed |
| `ambiguous_sender` | the same address was emailed from two of the owner's strategies; both are listed as candidates and **neither is chosen** |

Only well-formed msg-ids survive (`email_threading.message_ids`), so a hostile
header cannot name anything.

### Tenancy (R-C4)

Every lookup is filtered to one owner's leads through the same join the inbox
readers use, Lead → Strategy → Product.user_id
(`app/services/inbound_match.py:99` (_owned_lead_ids)). Another account's
Message-ID never matches; another account's lead with the same address never
matches; with no owner nothing matches. Removing the owner filter from the
Message-ID lookup turns two tests red (measured).

### Reaching mail from a strategy

`app/services/inbound_match.py:195` (mail_for_strategy) lists the stored
inbound mail of one strategy, newest first, each with the basis it can be
matched by. A strategy that is not the caller's returns `[]`; the caller
answers 404.

Each row carries `agrees_with_stored_lead`. It is `False` when the lead the
row was stored against cannot be re-derived by the two bases above — the
existing router also links by Gmail thread id, by the recipient a bounce
notice names, and by an address we never actually emailed. Such a row is
listed and flagged, not hidden and not silently trusted.

### It writes nothing

`match` adds, changes and commits nothing (tested: the session has no new,
dirty or deleted object after a match and after a miss). Suppression,
stop-on-reply and bounce recording stay in `route_inbound_impl`.

### Logs

One debug event per decision, with the basis, the reason and row ids. No
address, subject, body or Message-ID (M-108; the test reads both `caplog` and
structlog).

## Limits

- **Nothing calls it yet.** The basis is computed when asked, not stored:
  there is no column for it, and adding one is a migration this change was
  told not to make. STEPS.yaml's "the match basis is recorded on the row" is
  therefore *reported for a stored row*, not *recorded on* it.
- **Unmatched mail cannot be listed per strategy** — by definition it has no
  strategy. Listing an owner's unmatched mail needs the owner of
  `inbound_replies.account_ref`, which is a lookup across three mailbox
  tables that this change does not add.
- **A bounce notice** comes from a mail daemon and often carries no chain of
  ours. The router finds its lead from the recipient the notice names; this
  module does not, so such a row reads `unmatched` here with
  `agrees_with_stored_lead: False`.
- **Gmail thread id is not a basis here.** The router tries it first. A Gmail
  reply whose sent message has no stored Message-ID falls to the `sender`
  basis.
- **Microsoft 365** cannot recognise a reply from an address we never wrote
  to, because Graph's folder listing carries no `References` header. That is
  the reader's limit, upstream of this module.
- The router's sender fallback matches any owned lead with that address,
  emailed or not. This module is stricter. Where they disagree the row is
  flagged, as above.

## Tests

`tests/test_inbound_match.py` — 25 tests, offline, synthetic data.

## Wiring (not done here)

`app/workers/outreach_tasks.py` was not touched. To use this, `_route_inbound`
would call `inbound_match.match(...)` with `account.user_id` and store the
basis; storing it needs a new nullable column on `inbound_replies` (a
migration) or a key in an existing JSON column.
