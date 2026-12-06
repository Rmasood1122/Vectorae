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

## The race, and how it is closed (GAP-OUT-21)

`send_message_impl` claims a message by moving it to `SENDING` **late**, just
before transmission and some 400 lines after the gate above runs. Two step-1
rows for one lead dispatched **concurrently** could therefore both pass the
gate before either claimed, and both send. That was not an exotic
interleaving: `send_time` spreads by `spread_key=lead.id`, so every sequence
places the same lead in the same minute, and 142 leads were armed with 2-5
openers at an identical timestamp — concurrent dispatch is the normal case
here. Counting `SENDING` as well as `SENT` narrowed the window to one worker's
own check-to-claim span; only `CELERY_CONCURRENCY` being **1** closed it, and
that is configuration, not structure — raising concurrency would have
re-opened it silently.

Two halves close it. The gate stays the decider; these only move the decision
to the last possible instant.

| Half | Covers | Where |
|---|---|---|
| Partial **unique index** `uq_messages_live_first_touch` | two workers claiming at the **same instant** | migration `0124_first_touch_race`, declared on `Message.__table_args__` |
| A tight **re-check** of `earlier_first_touch` immediately before the claim | the sibling that reached `SENT` **while this message was being prepared** — no row is in `SENDING` then, so the index has nothing to collide with | `app/workers/outreach_tasks.py`, just above the claim |

The index is over `(lead_id, channel, step_no)` where
`step_no = 1 AND origin IS NULL AND status = 'sending'`. The claim `UPDATE` is
followed by a `flush()`, so of two simultaneous claims exactly one succeeds
and the loser's `IntegrityError` surfaces **at the claim** rather than at a
later commit past the loser branch. PostgreSQL makes the second claim wait on
the first's uncommitted index entry and then refuses it, so this is real
arbitration, not a narrower window.

A loser is **cancelled and its enrollment stopped**, exactly as the gate does,
with its own result and audit decision (`cancelled_first_touch_race`,
`blocked_first_touch_race`) so the two can be told apart in the logs. It is
deliberately **not** reported as `lost_claim_race`: that result leaves the
enrollment **running**, which is right when another worker holds the *same*
row and will send it, and wrong here — nothing will ever send this sequence's
opener, so step 2 would go out as a "follow-up" to a conversation that never
happened.

### Why the predicate is `status = 'sending'` and not `IN ('sent','sending')`

Measured before choosing, not assumed. Including `SENT` would make the index
forbid two live step-1 rows for one lead on one channel **in the same
sequence** as well — a shape `earlier_first_touch` deliberately permits (a
resend, a re-enrolment, a repaired send) and that existing fixtures build:

* Probed on this branch: **9 cases red across 3 files**, 6 of them inside
  `tests/test_compliance.py` and `tests/test_deliverability_autopilot.py` —
  both **sealed** by `evals/compliance_testset.yaml`, which a feature task may
  neither edit (R-G1) nor weaken (R-G2).
* It would also make the migration **fail on deploy** against any database
  already holding two `SENT` openers for one lead and channel. The API
  entrypoint runs `alembic upgrade head` on boot, so the API would crash-loop
  (M-35, M-67). With `'sending'` only, no historical row enters the index at
  all, so nothing already sent can collide.

`SENDING`-only is what the race needs, because the race is two workers
*claiming* at once; the already-completed case is the re-check's job.
`tests/test_first_touch_race.py` pins the choice in both directions, so
restoring `SENT` fails there rather than in a sealed file.

### Before deploying: the violation check

A partial unique index cannot be created while the table already violates it,
and a failed `upgrade` crash-loops the API. **Run this read-only query against
the target database and do not deploy `0124` until it returns zero rows.** It
is not run from the migration: nothing should decide on its own that a stuck
row may be rewritten.

```sql
-- Leads holding more than one LIVE first touch on one channel, i.e. exactly
-- what uq_messages_live_first_touch will refuse. Expect zero rows.
SELECT lead_id, channel, step_no, COUNT(*) AS live_openers,
       ARRAY_AGG(id) AS message_ids
FROM messages
WHERE step_no = 1 AND origin IS NULL AND status = 'sending'
GROUP BY lead_id, channel, step_no
HAVING COUNT(*) > 1;
```

The realistic violator is a row left in `SENDING` by a worker that died
between the claim and the status write (the OOM kills of GAP-LV-07 are exactly
that shape). A stuck row is a **person decision**, not the migration's: it is
either genuinely mid-send or orphaned, and this query names the rows so a human
can tell. Nothing is deleted or mutated — sent mail is evidence.

Two things the predicate makes safe without any action, both worth stating
because the account demonstrably has them:

* The **142 parked openers** are `SCHEDULED`. `SCHEDULED` is not in the
  predicate, so they are not in the index and cannot block its creation —
  however many share a lead.
* Leads with **two `SENT` step-1 rows** (some already received two openers)
  are likewise outside the predicate. This is the whole reason `SENT` is not
  in it.

To see how much is parked rather than violating, this is also read-only:

```sql
SELECT status, COUNT(*) FROM messages
WHERE step_no = 1 AND origin IS NULL
GROUP BY status ORDER BY 2 DESC;
```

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
* **The index does not stop a same-sequence duplicate**, by design — see the
  predicate section. GAP-OUT-23 is unchanged by this work.
* **`pg_try_advisory_xact_lock` was evaluated and rejected**, not overlooked.
  It would have had to be held across the gate-check-and-claim span, and that
  span contains `session.commit()` calls on the holding gates (`deferred_cap`,
  `deferred_mailbox_paused`) — a transaction-scoped lock is released at the
  first of them, so holding it would need a second connection kept open across
  ~400 lines including a model render. Production's `DATABASE_URL` is Neon's
  **pooled** endpoint (M-99), which is where that pattern bites. It is also
  advisory (any writer that forgets it is unprotected) and PostgreSQL-only, so
  the code that matters would never run in the offline suite. The index is
  declarative, holds against every writer including a script or a future route,
  and is exercised on both dialects.

## Tests

`tests/test_first_touch_suppression.py` — 19 cases, all executed.
`tests/test_first_touch_race.py` — 15 cases, all executed (the race).

The race cases inject the window rather than hope for an interleaving: the
gate's lookup is blinded for its **first** call only, so it sees nothing ~400
lines up and tells the truth at the claim. That is precisely the race —
the sibling went out after this worker's gate ran and before it claimed — and
without it the gate cancels first and the structural half is never reached.

Pre-fix failing state, by execution on the tree before this change, with the
window injected: `got 'sent', transmitted 1` — **the second cold opener left
the system.**

What the race cases pin, each its own case: the index exists, is unique and is
over the three arbitrating columns (so a later `__table_args__` edit cannot
silently re-open the race, which no behavioural test could see while
`CELERY_CONCURRENCY` is 1); its predicate is `'sending'`-only on both
dialects; the database refuses a second live opener on `INSERT` **and** on the
`UPDATE` that a real claim performs; the loser is cancelled, not transmitted,
and not reported as `lost_claim_race`; its enrollment is stopped with an
authorised reason and step 2 is never written; and the audit decision fits
`String(30)` (M-100).

Five controls that must keep being held, each its own case, because a
predicate that forbids one of them is too wide: two `SENT` openers (history,
and the sealed fixtures), a reply/re-engagement touch, a second channel, a
follow-up, and a different person.

**Not verified offline, and it matters:** the suite is SQLite in memory
(R-G6). SQLite enforces partial unique indexes, so the `IntegrityError` is
genuinely raised and handled — the tests assert on the SQLAlchemy
`IntegrityError` **type**, never on vendor message text, which the two
databases word differently (M-27). What SQLite cannot show is **PostgreSQL's
concurrency behaviour**: that a second claim blocks on the first's uncommitted
index entry and is then refused. No Postgres was reachable in this
environment (no daemon, no `TEST_DATABASE_URL`), so the `postgresql_where`
clause and that blocking behaviour are verified only by construction and by
the identical, already-deployed precedent in migration `0090_email_network`.
The migration was round-tripped (`upgrade` → `downgrade` → `upgrade`) on
SQLite only; `verify.yml` runs that against PostgreSQL in CI.

Pre-fix failing state, by execution on the tree before the wiring:
`assert 'sent' == 'cancelled_duplicate_first_touch'` — the duplicate opener
**sent**. Three send-path cases failed; the 13 decision cases already passed.

Controls that must keep sending, each its own case: a follow-up (step 2), a
different channel, a reply/re-engagement touch, a different person, a lead
opened only once, and an opener whose sibling was cancelled, failed or is
still scheduled.
