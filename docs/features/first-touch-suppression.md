# One cold opener per person per channel

**Status:** built 2026-12-06. Gap: GAP-OUT-20. Rule IDs in play: R-C1, R-C4, R-C6, R-G4, R-L1, R-L6.

## The defect

A lead enrolled in more than one sequence on the same strategy held **one
independently-eligible step-1 message per sequence**, and nothing on the send
path asked whether the person had already been cold-opened.

Why no existing guard caught it:

* `send_message_impl`'s idempotency checks (`already_sent`, and the conditional
  `UPDATE ... SET status = SENDING` claim) are **per message row**. Two rows are
  two different messages, each perfectly valid on its own.
* `recipient_guards.person_block` asks only whether the person may be contacted
  **at all** — removed, suppressed, excluded, departed, opted out. Someone who
  may be contacted was contacted, five times.
* `Sequence.status` gates only `paused` and `completed`, and `draft` is
  deliberately not stopped, so a draft duplicate was equally live.

It is not hypothetical. On 2026-12-01 one lead received step 1 of two
different sequences — two different openers, two different briefs, from the
same sending domain — **two minutes apart**. A later audit of the live account
found **142 leads** armed with 2–5 pending first touches at an *identical*
timestamp, because `send_time` spreads leads with `spread_key=lead.id`, so
every sequence independently placed the same lead in the same minute.

## The rule

> A step-1 message is cancelled if this lead has already had a step-1 message
> **from another sequence** on the same channel go out, or be claimed for
> sending.

Scope, and why each bound is there:

| Bound | Why |
|---|---|
| `step_no == 1` only | A follow-up is *supposed* to arrive after an earlier message. Only the opener must not arrive twice. |
| Same channel only | An email opener and a LinkedIn task are different approaches; a prospect getting both is deliberate multi-channel. Blocking the email because a LinkedIn task exists would break every multi-channel cadence. |
| `origin IS NULL` only | A Reply Copilot answer and a re-engagement touch are replies to something the person did, not cold openers, and legitimately reach someone already contacted. |
| Another sequence only | A campaign's own history legitimately holds step-1 rows for one lead — a resend, a re-enrolment, a repaired send. **The first scope written here matched within a sequence too, and turned six existing send-path tests red** (`test_compliance`, `test_conversion_probability`, `test_deliverability_autopilot`). Narrowing it was the correction; the tests were right. |
| `SENT` **or** `SENDING` counts | See "The race", below. |

## Disposition: cancelled, and the enrollment stopped

**Cancelled, not held.** A held message is one that may become correct to send
later; a second cold opener never does.

**The enrollment is stopped as well.** Leaving it running would schedule step 2
— written as a follow-up ("just following up") — to a person who never received
*this* sequence's opener. That is exactly the defect already fixed for rejected
first touches (`review_rejected_first_touch`), so it gets the same disposition.
The lead keeps receiving the surviving cadence, which still writes its own
step 2.

`STOP_REASON = "suppressed_duplicate_first_touch"` carries the `suppressed_`
prefix deliberately: `sequence_completion.categorize` maps that prefix to
`SUPPRESSED`, which is in `AUTHORISED`. A reason outside that vocabulary is
reported as an *unauthorised* drop — "the system decided" rather than a
decision — and this is a decision. Pinned by a test.

## Placement

In `send_message_impl`, immediately after the derived-opt-out cancel gate and
**before** the champion-staleness hold. The file's own ordering law is stated
at the plan-entitlement gate: a message that must never go out is **cancelled,
not merely held**, so every cancelling gate precedes every holding gate.

The decision lives in `app/services/first_touch_guard.py` and only decides: it
never transmits and never writes. The send path owns the write, as it does for
every other gate. No new send path was added (R-L1 untouched).

## Fails closed

A lookup failure defers the message an hour (`deferred_first_touch_check`) and
transmits nothing. An opener that could not be checked is never sent.

## The race, stated rather than hidden

`send_message_impl` claims a message by moving it to `SENDING` **late**, just
before transmission and some 400 lines after this guard runs. Two step-1 rows
for one lead dispatched **concurrently** could therefore both pass the guard
before either claims.

* Counting `SENDING` as well as `SENT` narrows the window to the span between
  one worker's own guard check and its own claim.
* In the current deployment `CELERY_CONCURRENCY` is **1**, so sends serialise
  and the window does not open. This is a configuration fact, not a structural
  guarantee — raising concurrency re-opens it.
* Closing it structurally needs a partial unique index on
  `(lead_id, channel, step_no)` for live first touches, or an advisory lock
  around the claim. That is a schema change and is deliberately out of scope
  here (R-C1); filed as GAP-OUT-21.

## What this does NOT do

* **A duplicate enrolment inside ONE sequence is not covered.** Two step-1 rows
  in the same sequence for one lead are a real but different defect; per-message
  idempotency does not see that case either. Reported, not fixed: GAP-OUT-23.
* **Cross-`Lead`-row duplicates are not covered.** Two `Lead` rows for the same
  human — same email, different strategies, or a re-import — are two different
  people to this guard, because it matches on `lead_id`. Deduplicating by
  address across strategies is a different change with tenancy consequences
  (R-C4) and is reported, not built: GAP-OUT-22.
* It does not reduce the number of sequences a lead is enrolled in. It stops
  the duplicate *send*. The 142 armed leads in the live account were separately
  made safe by deleting the duplicate cadences and parking their messages.
* It does not touch `send_time`'s `spread_key`, which is why every sequence
  chose the same minute. That remains true and is now harmless.

## Tests

`tests/test_first_touch_suppression.py` — 17 cases, all executed.

Pre-fix failing state, by execution on the tree before the wiring:
`assert 'sent' == 'cancelled_duplicate_first_touch'` — the duplicate opener
**sent**. Three send-path cases failed; the 13 decision cases already passed.

Controls that must keep sending, each its own case: a follow-up (step 2), a
different channel, a reply/re-engagement touch, a different person, a lead
opened only once, and an opener whose sibling was cancelled, failed or is
still scheduled.
