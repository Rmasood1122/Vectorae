# Bulk approval from the connector (`bulk_approve_messages`)

## Why

`approve_message` decides ONE review. On 2026-12-11 this account's queue held
**291 pending reviews**, so clearing it from the connector would have been 291
round trips — which is why the connector could not do it at all and the work
fell to a person clicking in the web app.

The REST route `POST /send-reviews/bulk-approve` and the service behind it
(`send_review.approve_many`) already existed, shipped with the "Approve all"
bar in #418. Only the connector tool was missing.

Why the queue was that large is a separate matter and is not changed here:
`send_review_vip_titles` defaults ON while this account's ICP *is* owners and
founders, so every real contacted-lead title trips `vip_title()`. That flag is
operator-settable in /admin/settings with no deploy.

## What it does

`bulk_approve_messages(review_ids)` — 1 to `send_review.BULK_APPROVE_MAX`
(200) ids, one transaction, write scope.

Returns `requested`, `counts` and a per-id `items` list. Every id comes back
with its own outcome:

| outcome | meaning |
|---|---|
| `approved` | was pending, now approved; its message is back at `SCHEDULED` |
| `already_decided` | approved or rejected before this call; **not** re-approved |
| `not_found` | not this user's, or does not exist — never distinguished |

One bad id never aborts the rest. A duplicate id is counted once.

## What it deliberately does not do

**It takes no edit.** Editing is a per-message act: `approve_message` carries
`subject`/`body` and re-hashes so the send path verifies what the reviewer
actually read. Bulk approves the copy as it stands in the queue.

**It is not a second writer of the approved transition.** It calls
`send_review.approve_many`, which goes through `_apply_approval` — the single
writer. A rule enforced in one caller is enforced for one caller only, and
that is exactly how the connector came to decide reviews the routes refused
(M-93). Re-implementing the transition for bulk would reopen it.

**It changes nothing the send path checks (R-L1).** Approving decides WHO
stops waiting for a human. Each message returns to `SCHEDULED` and leaves
through the ordinary dispatch path, so suppression, consent, unsubscribe, the
daily send approval and all five copy guards (`check_attachment`,
`check_research`, `check_signoff`, `check_placeholder`, the refusal guard)
still run before anything transmits. No send-path code was touched.

## Decisions worth keeping

**Ids are parsed before anything is approved.** A value that is not a uuid is
the caller's mistake, not one bad row among good ones; approving half the call
first would leave the caller unable to tell what happened. A *well-formed* id
that is not theirs is a row-level outcome, not a refusal.

**`not_found` is never distinguished from "does not exist" (R-C4),** so a
caller cannot probe another account's review ids by watching which answer
comes back.

**One audit row per call, not per id.** One call is one decision by one actor;
200 rows would make the audit log unreadable. The row carries
`approved=N already_decided=N not_found=N`.

**`idempotent=False`,** matching `approve_message`. A repeat call with the
same ids is in fact harmless (all `already_decided`), but a "safe to retry"
hint on an action that releases a send queue is the wrong default to give a
model.

## Known limitation

`approve_many` commits, and the audit row is written after it. If `audit()`
raised, the approval would be committed with no audit row — the M-91 shape.
The protection is the success-path test that asserts the one audit row exists
and carries the counts, which is what M-91 says every connector write tool
needs. It is not structural.

## The five places a connector tool touches (M-59, M-89)

1. the tool — `app/mcp/tools/review_queue.py`
2. `review_queue.WRITE_TOOLS`
3. `app/mcp/server.py`'s hand-written `all_write_tools` union — already
   carries `review_queue.WRITE_TOOLS`, so this one needed no edit; a module
   absent from that union registers a write tool callable with a READ token
   (M-89)
4. `tests/mcp/test_read_tools.py`, which asserts the COMPLETE inventory
5. **both** copies of the skill reference —
   `.claude/skills/leadpilot-outbound/references/tools.md` and
   `plugins/leadpilot/skills/leadpilot-outbound/references/tools.md`, compared
   with `filecmp` by `tests/test_connector_skill.py`

## Evidence

`tests/mcp/test_bulk_approve_tool.py` — 9 tests, all 9 red before the tool
existed. Covers the success path and its audit row (M-91), tenant isolation on
the two-tenant fixture, already-decided, duplicates, the cap naming its number,
an empty list, a read-scoped token, and a malformed id approving nothing.
