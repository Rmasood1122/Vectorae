# Bulk approval for the send review queue

**Route** `POST /send-reviews/bulk-approve` · **Service**
`app/services/send_review.py` (`approve_many`, `_apply_approval`, `BULK_APPROVE_MAX`) ·
**Frontend** `frontend/src/lib/api/sendReview.ts` (`bulkApproveSendReviews`),
`frontend/src/lib/sendReview.ts` (`bulkApproveToast`),
`frontend/src/components/campaigns/ReviewQueuePanel.tsx` (`BulkApproveBar`) ·
**Tests** `tests/test_send_review_bulk_approve.py`,
`frontend/src/tests/sendReview.test.ts`, `frontend/src/tests/apiWriteBodies.test.ts` ·
**Rules** R-C1, R-C4, R-C7, R-L1, R-G4 · **No migration, no new error code**

## Why

The queue's only decision route was `POST /send-reviews/{review_id}/approve`, one
message per call. `send_review_vip_titles` defaults to `True` and its pattern matches
`owner|founder|ceo|president|partner|vp|chief \w+`, so when the ICP **is** executives
every message queues. Measured on a live account on 2026-12-10: **15 of 15** sampled
`contacted` leads trip the trigger (titles like `Co-Owner`, `Founder/CEO`,
`President / Owner`), and **354** messages were held across two workspaces — 237 on one
strategy alone. A queue nobody can finish one click at a time is a queue nobody reads,
which is the failure the setting's own note in `system_settings.DEFAULTS` predicts.

Turning the trigger off stops *new* messages queueing; it does not release the ones
already held. This route releases them.

## What it does

Takes an explicit list of review ids (1..`BULK_APPROVE_MAX`, 200) and approves each
pending one, in **one transaction**. `GET /send-reviews` returns the ids and pages at
200, so clearing a backlog is page, read, approve, repeat.

Per-id outcomes, so one bad id never aborts the rest:

| outcome | meaning |
|---|---|
| `approved` | was pending, now approved; its message is back to `SCHEDULED` |
| `already_decided` | approved or rejected already — **not** re-approved, `decided_at` untouched |
| `tagged_as_spam` | the spam gate still tags the words — stays pending, needs an edit ([spam-gate.md](spam-gate.md)) |
| `not_found` | not this user's, or does not exist — never distinguished (R-C4) |

The response carries `requested`, `approved`, `already_decided`, `not_found` and
`items`. It is idempotent: running it twice approves nothing twice.

## What it deliberately does not do

- **No edit.** `approve` takes `subject`/`body`; this does not. Editing is a
  per-message act, and an edit applied to a batch is an edit nobody read. Bulk
  approval approves the copy as it stood in the queue.
- **No filter mode.** There is no "approve everything matching this strategy". That
  would decide messages the reviewer never saw. The UI control is scoped to the page
  on screen for the same reason, and is two-step, because approving a batch of sends
  mails real people and cannot be undone.

## Why one writer

`approve()` used to hold the transition inline and commit. Re-implementing it for bulk
would create a second writer of the same rule — exactly how the connector tools came to
decide reviews that the routes refused (`MEMORY.md` M-93, GAP-OUT-09). The transition
now lives once in `_apply_approval` (no commit); `approve` wraps it with a commit, and
`approve_many` loops it and commits once. A test asserts single-review approval still
behaves identically after the refactor.

## It changes who waits, never what is checked

An approved message returns to `MessageStatus.SCHEDULED` and leaves through the
ordinary dispatch path. Suppression, consent and opt-in, unsubscribe and the RFC 8058
headers, the daily send approval, the sender-priority chain and every copy guard
(`check_attachment`, `check_research`, `check_signoff`, `check_placeholder`) all still
run before anything transmits. No send-path code was added or changed (R-L1). The
`content_hash` recorded at hold time is what the send path checks against, unchanged.

## Operator note

Bulk approval is a way to clear a backlog, not a reason to stop reading. For an
executive ICP the durable fix is to turn `send_review_vip_titles` off in
`/admin/settings` (`PUT /admin/system-settings/send_review_vip_titles`) so the trigger
stops holding every message, and leave `send_review_tone`, `send_review_prior_objection`
and `send_review_stalled_deal` on — those fire on evidence, not on job title.

## Known limits

- Capped at 200 ids per call by design; a 354-message backlog is two calls.
- The UI control approves what is **shown** (one page, pending only). It does not
  reach a second page.
- No connector tool: `app/mcp/tools/` is unchanged, because adding one touches five
  places including both copies of the skill reference (`MEMORY.md` M-59) and is its own
  change.
