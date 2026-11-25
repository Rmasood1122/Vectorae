# Approve all — batch approval of the send-review queue

**Service** `app/services/send_review.py` (`approve_batch`) ·
**API** `POST /send-reviews/approve-batch` (`app/api/send_reviews.py`) ·
**Connector tool** `approve_messages` (`app/mcp/tools/review_queue.py`) ·
**Tests** `tests/test_review_approve_batch.py` · **UI** not in this change (a later PR).

Extends `docs/features/send-review-queue.md`, where approval is one message at
a time.

## Behaviour

The caller sends an **explicit list of review ids** — the ones the owner is
looking at. There is no "approve everything matching a filter". Each id is
handled in input order, once (duplicates are dropped), and gets one result:

| Result | When | What changed |
|---|---|---|
| `approved` | the review is the account's and `pending`, and its message is waiting in review | what a single approval does (`send_review.approve`): the review is `approved` and the message returns to `scheduled` |
| `approved_not_released` | as above, but the message is no longer `awaiting_review` (cancelled, already scheduled, gone) | the review is `approved`; **no message went back to the queue** |
| `already_decided` | the review is approved, rejected or closed by the system | nothing. A rejected review is never flipped |
| `not_found` | the id is unknown **or belongs to another account** — indistinguishable (R-C4) | nothing |
| `failed` | approving that one item raised | nothing for that item; still `pending`, can be retried |

A batch carries an optional `note` and **no edits** (an edit belongs to one
message, through the single route).

**Approving is not sending.** Each message goes back to the ordinary queue and
meets the send-time gates again in `send_message_impl`: campaign and sequence
state, suppression, consent, the send window, the per-mailbox daily cap and
warm-up ramp, mailbox health. Approving 50 against a cap of 1 sends 1 and
defers 49. **Daily send approval is not one of those gates** — see the Legal
note.

## Who may, and when it is refused whole

- **Owner or manager.** In a workspace an SDR or viewer gets 403 (the rule
  `/send-approval/approve` uses). The single-approve route is unchanged. The
  connector always acts as the signed-in person on their own account.
- **Not on a declined day.** If the decision in force for the owner today is
  *declined* (`daily_send_approval.effective_decision`), the whole call is
  refused before anything is approved: 409 `send_approval_declined_today` from
  the route, a refusal (audited `refused_409`) from the tool. The service
  enforces it too, and a failed lookup fails closed.
- **1 to 50 ids** per call (422 otherwise).
- **12 calls per user per hour** (`RATE_LIMIT_REVIEW_APPROVE_BATCH`, scope
  `send_review_approve_batch`), one bucket shared by the route and the tool:
  600 approvals an hour. It is separate from the single approve/reject bucket
  (600 an hour), so the ceiling is 1,200 decisions an hour, and neither limit
  is enforced while Redis errors (ERR-D5). A 422, a 403 and the declined-day
  409 cost no slot.

**Not atomic, on purpose.** Each item commits on its own; a failure on item
*k* is `failed` and leaves the others approved. One bad row must not hold back
49 good decisions.

## What the owner is told

```json
{"batch_id": "<uuid>", "requested": 4,
 "counts": {"approved": 1, "approved_not_released": 0, "already_decided": 2,
            "not_found": 1, "failed": 0},
 "items": [{"review_id": "<uuid>", "result": "approved"}, ...]}
```

`requested` is the number of distinct ids. A client must show the counts, not
"all approved". The tool adds a `summary` ending "Nothing was sent by this call."

## Audit

A single approval through the web API writes no audit row; its record is
`decided_by_user_id` / `decided_at` on the review. A batch sets those and
writes one `security_audit_events` row **per approved item**, in the same
commit as the approval: `target_type="send_review"`, `target_id=<review id>`,
`user_id` = the **person who decided** (`request.state.actor`, a workspace
member where there is one), `owner_user_id` = the account, and
`details = {"outcome", "batch_id", "batch_size"}`. Action
`send_review.batch_approved` from the route, `mcp.approve_messages` from the
tool (which adds `actor_channel`, `oauth_client_id` and one row for the call,
`target_type="send_review_batch"`, with the counts).

## Legal note — needs founder + lawyer

`docs/PRIVACY_POLICY.md` says: "A message a person approved one by one is a
human decision and is not held again." This change edits neither that text nor
the exemption (`daily_send_approval.is_automatic` and its SQL twin).

**Enforced here:** a batch approval cannot override an explicit "no" (a
declined day refuses the whole call) and is not available below manager.

**Still open:** whether approving a list of up to 50 in one action is
"approved one by one" on a day with **no decision**. Today it is treated as
one: `is_automatic` returns `False` for any message whose `SendReview.status`
is `approved`, whatever way it was approved, so on a day the owner has neither
approved nor declined a batch-approved message is **not held** by
`send_hold`, is left out of the daily approval's counts and release, and
sends once the other gates pass. Pinned as a characterisation by
`test_OPEN_on_a_day_with_no_decision_a_batch_approved_message_still_sends`.
The follow-up, if the answer is no: record how a review was approved and treat
batch approvals as automatic — a schema change, planned with the
review-settings migration. A message batch-approved on an undecided day is
also not pulled back if the owner declines later that day.
