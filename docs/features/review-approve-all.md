# Approve all — batch approval of the send-review queue

**Service** `app/services/send_review.py` (`approve_batch`) ·
**API** `POST /send-reviews/approve-batch` (`app/api/send_reviews.py`) ·
**Connector tool** `approve_messages` (`app/mcp/tools/review_queue.py`) ·
**Tests** `tests/test_review_approve_batch.py` · **UI** not in this change (a later PR).

Extends `docs/features/send-review-queue.md`. Approval was one message at a
time; an owner who only approves or rejects drafted emails had to repeat the
same click for every message on the page.

## Behaviour

The caller sends an **explicit list of review ids** — the ones the owner is
looking at. There is no "approve everything matching a filter" and no way to
build one from this route: the list is the whole input.

Each id is handled in input order, once (duplicates are dropped), and gets one
result:

| Result | When | What changed |
|---|---|---|
| `approved` | the review is the caller's and `pending` | exactly what a single approval does: `send_review.approve` is called, the review is `approved`, and a message in `awaiting_review` returns to `scheduled` |
| `already_decided` | the review is the caller's but approved, rejected or closed by the system | nothing. A rejected review is never flipped |
| `not_found` | the id is unknown **or belongs to another account** — the two are indistinguishable (R-C4) | nothing |
| `failed` | approving that one item raised | nothing for that item; it is still `pending` and can be retried |

A batch approval carries an optional `note` (stored on every approved review)
and **no edits**: an edit belongs to one message, through the single route.

**Approving is not sending.** Nothing is transmitted by the call. Each message
goes back to the ordinary queue and meets every send-time gate again in
`send_message_impl`: campaign and sequence state, suppression, consent, the
send window, the mailbox daily cap and warm-up ramp, mailbox health.
Approving 50 messages against a cap of 1 sends 1 and defers 49
(`test_a_batch_approval_sends_nothing_and_the_daily_cap_still_applies`).

## Limits

- **1 to 50 ids** per call. The route answers 422 for 0 or more than 50; the
  tool refuses the same; the service raises `ValueError` on its own account.
- **12 calls per user per hour** (`RATE_LIMIT_REVIEW_APPROVE_BATCH`, scope
  `send_review_approve_batch`), shared by the route and the connector tool so
  neither is a way around the other. 12 × 50 = 600, the number of decisions an
  hour the single route already allows (`RATE_LIMIT_CRM_WRITE`). A 422 costs no
  slot. Like every limit here it fails open if Redis errors (ERR-D5).
- No new error code: validation is FastAPI's 422, the limit is
  `rate_limit_exceeded`.

## Not atomic, on purpose

Each item commits on its own. A failure on item *k* is reported as `failed`
and leaves items 1..*k*−1 approved and *k*+1.. still processed. An all-or-nothing
batch would let one bad row hold back 49 good decisions, and "nothing happened"
is a worse answer to give a person than "49 done, 1 to retry".

## What the owner is told

```json
{"batch_id": "<uuid>", "requested": 4,
 "counts": {"approved": 1, "already_decided": 2, "not_found": 1, "failed": 0},
 "items": [{"review_id": "<uuid>", "result": "approved"}, ...]}
```

`requested` is the number of distinct ids. A client must show the counts, not
"all approved": a list that was pending when the page loaded may no longer be.
The connector tool adds a `summary` sentence that ends "Nothing was sent by
this call."

## Audit

A single approval through the web API writes **no** audit row; its only record
is `decided_by_user_id` / `decided_at` on the review. A batch does both: those
two columns, and one `security_audit_events` row **per approved item**, written
in the same commit as the approval, with `target_type="send_review"`,
`target_id=<review id>`, the actor in `user_id`, and
`details = {"outcome": "approved", "batch_id", "batch_size"}`. The action is
`send_review.batch_approved` from the route and `mcp.approve_messages` from the
connector (which also adds `actor_channel` and `oauth_client_id`, and writes one
more row for the call itself, `target_type="send_review_batch"`, carrying the
counts). Items that were not approved get no per-item row.

## Legal note — needs founder + lawyer

`docs/PRIVACY_POLICY.md` says: "A message a person approved one by one is a
human decision and is not held again." Whether approving an explicit list of up
to 50 messages in one action counts as approving them "one by one" is **not
decided**. This change does not edit that text and does not change the
exemption.

What happens **today** to a batch-approved message, because of how the
exemption is implemented: `daily_send_approval.is_automatic` returns `False`
for any message whose `SendReview.status` is `approved` — it reads the status
and nothing about how the approval was given. So a batch-approved message is
treated exactly like one approved singly:

- `daily_send_approval.send_hold` returns no hold, so it is **not held for
  daily send approval** — it sends on a day the owner has not approved, and on
  a day the owner declined;
- the SQL twin `_automatic_clause` leaves it out of the daily approval's queued
  counts and release;
- Autopilot's "only under daily approval" hold and the send-time override both
  skip it for the same reason.

Pinned as a characterisation, not as a decision, by
`test_TODAY_a_batch_approved_message_is_not_held_by_daily_send_approval`. If
the answer is "a batch is not one by one", the fix is to record how a review
was approved and have `is_automatic` and its SQL twin read it; the per-item
audit rows written here already identify every batch-approved review.

## Two defects fixed in the connector's single-message tools

- **REQ-4a** `approve_message` had no pending check, so a rejected or closed
  review could be flipped to approved (and its copy edited) through the
  connector while the REST route answered 409. It now refuses with the same
  "this review was already …" answer.
- **REQ-4b** `reject_message` accepted a rejection with no reason while the REST
  route requires 5 to 500 characters. It now refuses a missing or shorter note.
