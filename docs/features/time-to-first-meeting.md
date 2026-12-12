# Time to first meeting booked

Status: shipped behind no flag (the report is read-only; the placement change
is a default, operator-settable).
Spec owner: founders. Code: `app/services/funnel_timing.py`,
`app/api/analytics_overview.py`, `app/services/send_time.py`,
`app/services/send_windows.py`, `app/services/sequence_engine.py`,
migration `0131_lead_first_verified_at`.
Tests: `tests/test_time_to_first_meeting.py`, `tests/test_send_time.py`.

## 1. The problem

"First meeting booked in ten days" is a claim about a **duration**, and
nothing in the product measured one. `analytics_overview` counts events per
day; `attribution` reports hours from a message to an outcome. Neither says
how long a prospect waits between the Run Pipeline click and the meeting, so
neither can tell whether ten days is the truth, an aspiration, or a number
nobody has ever observed.

An unsubstantiated duration claim in public copy is an FTC substantiation
problem as well as a product one, and DECISIONS D1/D4 already require copy to
describe what the code does. So the first deliverable is the measurement, not
the claim.

## 2. The metric

One row per lead. Six durations, five of them stages and one of them the
whole journey:

| stage | from | to |
|---|---|---|
| `sourcing` | `lead_batches.created_at` (the click) | `leads.created_at` |
| `verification` | `leads.created_at` | `leads.first_verified_at` |
| `first_send` | `leads.first_verified_at` | `min(messages.sent_at)`, status SENT or BOUNCED |
| `reply` | that first send | first `outcomes` row with event `replied` |
| `booking` | that reply | first `outcomes` row with event `booked` |
| `total` | the click | that booking |

The click is the batch row, because Run Pipeline starts exactly one batch
(`pipeline_run.run`). A lead with no batch — imported, added by hand — is
anchored on its own `created_at`, which makes its `sourcing` a real zero
rather than a guess; `leads_without_a_batch` reports how many of those are in
the sample.

**A stage is counted only when both of its ends are on record.** A lead that
has not got there yet is absent from that stage, not a zero, and `n` travels
with every number so a median resting on one lead is visibly one lead. A
negative span — the two timestamps written out of order by an import — is
dropped, because a negative duration inside a median reads as speed.

Quantiles are **nearest rank**, not interpolated: p50, p75 and p90 are each a
duration some real lead actually took, which is what a reader checking the
figure against a lead's timeline expects to find.

`GET /analytics/time-to-meeting?days=90&window_days=10&strategy_id=` returns
it. Read-only, owner-filtered through `products.user_id` (R-C4); another
account's strategy id answers 404, the same as one that does not exist.

## 3. The one timestamp that did not exist

`leads.status` moves to `verified` and `updated_at` then moves again on every
later write, so the wait on the email verifier — the stage most likely to
hold a lead for days — was unmeasurable after the fact. Migration 0131 adds
`leads.first_verified_at`.

It is stamped by a SQLAlchemy **attribute event** on `Lead.status`
(`models.stamp_first_verified`), not at each writer. `leads.status` is
written from more than twenty places: five pipeline stages, the waterfall,
the approval path, the recovery path, `lead_status.set_status`, the kanban
and the connector. Stamping at each would be one more thing for the next
writer to forget, and a structural test could only scan for the writers it
already knows (MEMORY M-86 on advisory rules). The event fires for every
assignment, including the enum member and the raw string (the column is
VARCHAR-backed), and including a writer nobody has written yet.

It is set **once** and never cleared: a lead re-flagged after verification
keeps the moment it first passed, because the metric is the wait on the
verifier, not the lead's current state.

**No backfill.** The moment an already-verified lead passed that gate is not
recoverable from any row, and writing `created_at` or `updated_at` into it
would manufacture a measurement. Every existing lead reads as not measured
and is counted only in the stages it does have.

## 4. The first fix the measurement found

`send_time_max_delay_hours` is 72, and placement applied it to **step 1**.
A cold opener created on a Friday afternoon was therefore legitimately
scheduled for Monday morning: three days of a ten-day promise spent before
the prospect had heard anything. Observed live on 2026-12-12 — step-1
messages created that morning were scheduled for 2026-12-15 09:29, 71.9 hours
out.

A later step is already serving its own `delay_days`, so holding it a further
day for a better slot costs nothing. The opener is the only message whose
delay is pure latency.

So: `send_time_first_touch_max_delay_hours`, default **6**, applied when
`step_no == 1` by `_schedule_step_message` and by both reslot paths (a window
edit must not undo it). It is capped by the general horizon —
`first_touch_horizon()` returns `min(first_touch, general)` — because an
operator who lowers the general setting has lowered it for every message, and
an opener held longer than a follow-up is the opposite of what either setting
is for. `0` sends the opener at the first permitted slot.

Nothing about deliverability changes. The send window is still enforced (and
a person's own window stays HARD: `best_slot` widens the horizon for it, so a
shorter horizon can never place a message outside it), the per-account
first-touch stagger still paces sends, the per-mailbox daily caps are
untouched, and no send-time gate was added or removed (R-L1).

## 5. What the baseline read on 2026-12-12

Measured through the product's own connector against the live account, not
the database (R-S2):

* 2 strategies, 562 leads, 635 messages.
* **0 attributed outcomes. 0 meetings booked, ever.**
* Most step-2 messages sat in `awaiting_review` dated 2026-12-11.
* Step-1 messages created 2026-12-12 were scheduled for 2026-12-15.

So the `total` sample is empty and `claim.verdict` is
`insufficient_evidence`. **The ten-day claim is not substantiated by any data
this system holds, and nothing in this change makes it so.** What it does is
make the duration measurable from now on, and remove up to three days of
avoidable latency before the first email.

## 6. Substantiation rule

`claim` answers against the window the caller names:

* `insufficient_evidence` — fewer than `MIN_CLAIM_SAMPLE` (30) booked
  meetings are on record. Below that a median is a coincidence: at n = 10 one
  fast meeting moves it by days, and 30 is the usual floor for a quantile
  anyone intends to publish. Publishing is what this is for.
* `supported` — the median is inside the window.
* `not_supported` — it is not.

`share_within_window` is reported whatever the verdict, because the
proportion matters as well as the middle: nine fast meetings out of thirty do
not substantiate a claim the other twenty-one contradict.

The report emits **no claim text** and the code hard-codes no marketing
sentence; a test asserts the response carries none. Turning a `supported`
verdict into public copy is a person's decision, with the sample, the date
and the window recorded beside it.

## 7. Known limits

* The `reply` stage reads `outcomes` with event `replied`. Custom SMTP
  mailboxes only gained reply and bounce detection on an unmerged branch
  (GAP-OUT-19), and Microsoft 365 inbox reading is unmerged too
  (GAP-OUT-22), so until those land a reply on those channels may never be
  recorded and the stage will under-count.
* Nothing measures the **review queue** hold, which is where this account's
  mail is actually sitting. A message held in `awaiting_review` shows up only
  as a longer `first_send`; the queue's own wait is not a stage of its own
  yet.
* `first_verified_at` has no backfill, so every stage that depends on it has
  a sample that starts the day 0131 deploys.
* The report scans at most `SCAN_LIMIT` (5,000) leads, newest first, and says
  `truncated` when it hit that.
