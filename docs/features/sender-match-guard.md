# Sender-match guard — a sign-off the sending mailbox contradicts

`generated_copy_guard.check_sender_match`, the **sixth** deterministic copy
guard on the send path. GAP-OUT-30.

## The defect

Mail sent from `carla@<domain>` was signed "Hi I am Brooks from TopLine",
"Hi I am Ankita from TopLine", "Hi i am John from TopLine" — names of other
people on the same account, each of whom owns their own mailbox.

What it is **not**: the model inventing a name because none was on record.
That was the first diagnosis and it is wrong. Every brief on the account
ends, verbatim:

> `SIGN-OFF: always end with <Name> on one line and <Company> on the next.`
> `Never sign with any other name.`

So the name **is** on record and the prohibition **is** explicit. Three
renders of one step on identical input, hours apart, were signed three
different ways — one of them correctly. This is M-86 exactly: a prohibition
in a brief is advisory, and a brief edit changes the odds, not the
behaviour. `check_signoff` cannot see it — a well-formed first name is not
a placeholder (`signoff_placeholders("Ankita") -> []`).

## The rule

Two holds, each resting on something **on record**:

1. the sign-off names a **different active mailbox** on the same account,
   by its display name or its address, and not this one;
2. this mailbox **has** a display name and the sign-off disagrees with it.

Everywhere else it fails **open**: no account, no candidate name, a role
mailbox (`info@`, `sales@`, …), no address.

### The third case, and why it sends

A mailbox with **no display name** whose sign-off matches nobody else in
the pool **sends**.

The first version of this guard derived the owner from the address local
part and held anything that disagreed. It held legitimate copy: the offline
suite's own mailbox is `sender@leadpilot.dev`, which owns no one, and four
tests in `tests/test_signoff_guard.py` and `tests/test_placeholder_guard.py`
went red because a body signed "Dana Whitfield" was judged against the word
"sender". A name derived from an address is a **suggestion for a person to
confirm**, never evidence to hold mail on — enforcing it makes a guess
authoritative on every future mailbox, shared and role boxes included. The
requirement was changed for that reason and the removed rule is pinned by
`test_a_nameless_mailbox_signing_a_stranger_SENDS` (R-G2, M-62).

This is why rule 1 carries the live defect: all nine of the account's
mailboxes have an **empty** display name, so rule 2 fires for none of them —
but "Brooks" out of `carla@` is still caught, because `brooks@` is a mailbox
on the same account.

## Extraction

The sign-off block is the last paragraph, truncated at a line that is
exactly `--` and at a quoted-reply header (`On … wrote:`). Trailing
paragraphs that are entirely `>`-quoted, or that open our own footer
(`you are receiving this because`, `sent by `), are dropped. The last
`SIGNOFF_LINES` lines of what remains are walked top-down: bare closings
are skipped, `"<closing>, <name>"` is split, and a line is a candidate only
if it is name-shaped (1–4 capitalised tokens or initials, no role word, no
company form, no US state name).

## Held, not failed

Status returns to `SCHEDULED` with `SENDER_MATCH_RETRY` (24 h) and an
`error` naming the remedy; the audit decision is
`held_copy_sender_mismatch` (25 chars — `compliance_audit_log.decision` is
`String(30)`, M-100). Held because the cause is the brief or a missing
display name, and both are fixable, so the next render can be clean. A hold
placed **after** the render must reset `status`, or the row strands in
`SENDING` and is never dispatched again (M-85).

Scope: **model-written email only** — a saved opener or an approved reply
is a person's own text, the same scope as the other five guards.

## What it does not catch

- A name that matches **nobody** on the account and no display name is on
  record — the `sender@` case above, by design.
- A wrong but well-formed name on a mailbox whose display name is empty and
  whose owner has no sibling mailbox.
- A display name that is itself wrong.

The permanent fix for all three is a display name per mailbox, which the
guard then enforces through rule 2. Nine such decisions, once.

## Not a send-path bypass (R-L1)

No suppression, consent, unsubscribe, window, template or approval check is
added, removed or reordered. The guard runs beside the five that exist and
can only hold a message, never release one.

## Evidence

- `tests/test_sender_match_guard.py` — 30 tests, all red before the guard
  existed; 5 HELD cases, 19 negative controls of real trade copy, the
  removed-rule control, and the send-path wiring read from source (a naive
  wiring test passes with the call removed — M-80, GAP-OUT-27).
- Sabotage: `_owns_a_sibling_mailbox` returning `None` turns exactly the 5
  pool-dependent cases red with every negative control still green.
- `app/services/sender_identity.py` (mailbox_pool) reads the pool, so the
  guard stays a pure function of its inputs.

## Editing the brief releases what it held (2026-12-22)

Production had one mailbox per person (eight) and briefs that ended "always
sign <one name>. Never sign with any other name". The picker rotates mailboxes,
so about seven renders in eight were held, for a day, every day. The guard was
right; the brief was wrong. The brief should name the sender by reference:
"end with the sender's own name, exactly as given in the SENDER facts".

The hold's remedy is "edit the brief", but the edit had no effect until the
24 hours had passed. `sequence_admin.release_copy_holds` now makes that step's
copy-held messages due as soon as its brief is saved, from the web route and
from `update_step_brief` alike. It covers the five guards whose remedy is a
brief edit. A follow-up waiting for its own date is never moved, and a released
message is rendered again and passes every send-time check again.
Tests: `tests/test_release_copy_holds.py`.

## An approved email leaves from the mailbox it is signed as (2026-12-22)

The guard reads the words just rendered. For an approved review the send path
then swaps in the APPROVED words, which were signed for the mailbox picked when
the message was held. A different mailbox could be picked at send time, so
"Rehan" could go out from Akash's address with every check green. The send path
now restricts an approved email to the mailbox on its `sender_ref`; at its cap
the message waits for the next day. If that mailbox has been removed, the
ordinary choice stands (open: that one case can still mismatch).

Held emails also count in `pick_account`'s ranking. They are not sends, so one
mailbox stayed at zero and wrote every held email. Rank only, never the cap.
Tests: `tests/test_approved_mail_sender.py`.

## Links the copy must not lose (2026-12-22)

Found by reading the 35 emails waiting for approval. The cleaner that removes
links a model invents also removed the booking link typed in the step brief
("here's a 30-minute call with me", then nothing) and the name of a company
called like a site ("Which part of 's marketing"). `_kept_links` in
`app/services/message_personalization.py` keeps the exact page typed in the brief, and the
lead's company name as a bare host. Every other foreign link is still removed.
Tests: `tests/test_personalization_guards.py`.
