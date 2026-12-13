# Send review fails closed, and a reviewer's edit reaches every part

Two defects in the same send path, fixed together because they are the same
property: **what a person approved is what the prospect receives, and nothing
else reaches a prospect unapproved.**

## 1. The gate failed open

`send_review.gate` ended with `return {"action": "send", ...}` on any internal
exception, documented as deliberate: "a broken review system must not silently
stop outreach, and the triggers are a safety net over an already-compliant
pipeline, not the compliance layer itself."

That premise no longer holds. Three of the first twelve delivered emails
carried false claims (GAP-OUT-06, GAP-OUT-07), and the review queue is now the
last thing standing between generated words and a prospect. So the rule is
reversed: on failure the message is **held**, not sent.

### Why a naive reversal would have been worse

The gate rolls its transaction back before returning, so no `SendReview` row
exists. The caller's hold branch only sets `MessageStatus.AWAITING_REVIEW`, and
the review queue lists **rows**, not statuses — so `return hold` alone would
have produced a message that is invisible in the queue, cannot be approved or
rejected, and never sends again. Silent total outreach stoppage, with no
surface to recover from.

Failing closed is therefore three behaviours, not one:

| Outcome | When | Message ends as |
|---|---|---|
| `hold` | the gate failed, and a review row could be written | `AWAITING_REVIEW`, PENDING row visible in the queue |
| `defer` | the gate failed and even the row could not be written | `SCHEDULED`, retried next sweep |
| `send` | unchanged — no trigger fired, or a reviewer approved | sent |

`_record_system_error` writes that row in a transaction of its own, **after**
the rollback, and deliberately does not use `review_for` — the lookup is one of
the things that may have broken. The row carries trigger code
`review_system_error`, whose detail says nothing about the message was checked
and a person must read it.

`defer` resets `status` to `SCHEDULED` and pushes `scheduled_at` by one sweep.
Per M-85, a hold placed *after* the render must reset `SENDING` explicitly or
the row is stranded and never dispatched again.

### What this costs

A broken review system now stops outreach for that account until someone acts
or the fault clears. That is deliberate: stopping is visible and recoverable,
an unreviewed send is neither.

## 2. A reviewer's edit did not reach the HTML twin

`_render_email_outbound` builds `metadata["html_body"]` from the body it has
just rendered. The gate runs **afterwards**. When a reviewer approved with an
edit, the send path replaced `outbound.body` and `message.body` and left the
HTML alone — so the mail carried the corrected text in the plain part and the
**original AI text** in the HTML part, which is what most mail clients render.
Open tracking is on by default outside the EU/EEA/UK, which is exactly where
the twin exists.

Proven by execution before the fix: the message returned `sent`, with the
reviewer's words in `body` and the pre-edit words in `metadata["html_body"]`.

Fixed by extracting `_html_twin(session, lead, message, body)` — one rule that
builds every HTML twin — and rebuilding it from the approved words when an edit
is applied. Rebuilt **only when one already existed**, so this never adds a
pixel where tracking is off.

## Scope

No send-path gate was added, removed or weakened (R-L1); no compliance check
changed; no migration; no route; no new API error code. `build_compliant_email`
and the unsubscribe headers are untouched — the twin is rebuilt from the
post-footer body, so the footer and `List-Unsubscribe` pair are preserved.

## Tests

* `tests/test_send_review_fail_closed.py` — holds instead of sending, the hold
  is visible in the queue, the held copy is the rendered copy, and a gate that
  cannot record defers.
* `tests/test_review_edit_html.py` — the HTML twin carries the reviewer's
  words and not the original (failed before the fix).
* `tests/test_send_review.py::test_the_gate_fails_closed_when_it_breaks` —
  **inverted** from `test_the_gate_fails_open_when_it_breaks`, with the changed
  requirement named in its docstring (R-G2, M-62).

Neither new file is sealed; both pin send-time behaviour, so they belong in the
GAP-GATE-06 enumeration.

## Reported, not fixed (R-C1)

* `evaluate`'s per-trigger `except` still skips a failed trigger and continues,
  so one broken trigger silently stops being a reason to hold while the other
  triggers still decide. Narrower than the gate failure and left alone here.
* `enabled()` still fails open (returns True), which is the safe direction.
* Nothing re-renders the HTML twin for the Reply Copilot path, which builds no
  twin at all (no tracking by design).
