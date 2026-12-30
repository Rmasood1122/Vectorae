# Sends are spaced inside a burst

**Status:** shipped 2026-11-24; counted per account owner since 2026-12-04 (GAP-OUT-13,
section "One counter per account owner"). **Setting:** `SEND_STAGGER_SECONDS` (default 60).

## What happened

The first real outbound batch went out on 2026-11-24. `send_time.place` had
assigned fifteen different minutes — 17:04, 17:06, 17:08 … 17:29 — and exactly
one message left at 17:04. The other fourteen all sat until the next dispatch
sweep and were enqueued **together**.

The per-minute times were decorative. `dispatch-due-messages` runs on
`_sweep(4)`, and with `beat_sweep_minutes = 30` that is `crontab(minute="4,34")`
— **twice an hour**. Every message whose time fell inside a half hour became due
before the same sweep and was handed to the workers in one go. Fifteen
first-touch emails leaving one domain in the same second is the shape a
receiving provider reads as bulk, and this domain's SPF/DKIM is still
unconfirmed in Resend (GAP-007).

## Why the sweep cadence was not the thing to change

The obvious fix — run dispatch every minute — breaks a compliance ordering that
is deliberate. `poll-gmail-replies` runs at `_sweep(0)` and dispatch at
`_sweep(4)`, four minutes later, so that (`app/workers/celery_app.py`):

> a reply that arrived since the last burst (**"stop" included**) is on record
> before the next step is sent

Dispatching every minute would let a step go out to someone whose "stop" reply
had not been polled or classified yet. The half-hour cadence also exists so a
database that bills for idle time can sleep between bursts (`app/config.py`,
`beat_sweep_minutes`).

So the spacing belongs **inside** the burst — and, as the advisory review on
#302 established, **only for first touch**.

## First touch only, and why that is the whole safety argument

Delaying a send inside a burst stretches the gap between the last reply poll
and the send from about 4 minutes to the whole window (29 at the defaults).
For a **follow-up** that is the same regression this feature's own rationale
gives for not dispatching every minute:

> a lead replies "stop" at :05; their step-2 is dispatched at :04 with a
> 1,200 s countdown and reaches them at :24; `EnrollmentStatus.STOPPED` cannot
> fire, because nothing polls until :30.

So only `step_no == 1` is staggered. A first-touch message cannot be racing a
reply — the lead has not been written to in this sequence, so there is nothing
for them to have replied to. Follow-ups keep `countdown = 0` and the original
ordering, exactly as before this change. The 2026-11-24 incident was fifteen
**first-touch** emails, so this covers it.

The first version of this change staggered everything, and this document
asserted an ordering it no longer kept. `tests/test_send_stagger.py::
TestFollowUpsAreNotStaggered` pins it both ways; staggering follow-ups again
fails two tests.

## What now happens

`dispatch_due_messages_impl` enqueues the *n*-th eligible **first-touch**
message **of an account** with `countdown = n * send_stagger_seconds`. The
first message of each account's burst is never delayed, so spacing costs no
latency on the first send.

- `60` (default) — one minute between sends.
- `0` — the whole burst at once, i.e. the behaviour before this change.

The countdown counts **staggered first-touch** sends, not rows examined: a row
skipped for a paused campaign, and a follow-up dispatched at countdown 0,
neither punch a gap into the first-touch spacing.

### One counter per account owner

Until 2026-12-04 the counter was one local variable for the whole sweep. About
30 first emails left per sweep across **every** account, in `scheduled_at`
order, so the account with the oldest backlog took every slot and another
account's first touches waited for a later sweep (GAP-OUT-13). Founder
decision 2026-12-03: "yes, build it".

Now there is one counter per **account owner** (`Strategy -> Product.user_id`,
returned by the dispatch query itself, so it costs no query per account):

- each account's first-touch messages start at countdown 0 and are spaced and
  capped by the window exactly as before, in that account's own `scheduled_at`
  order;
- an account alone on a deployment behaves exactly as it did;
- two strategies, or two client workspaces, of **one** owner share that
  owner's counter;
- the one-strategy call (`strategy_id=`, Run Pipeline) is unchanged: it was
  already scoped to one strategy and so to one owner.

Two decisions are recorded here as founder-changeable:

1. **Per account owner, not per client workspace.** An agency mailing for ten
   clients gets one allocation per sweep, not ten.
2. **No deployment-wide ceiling was added.** *N* accounts with a backlog now
   send *N* times as many first touches in a sweep (29 each at the defaults),
   all starting in the same second and one stagger apart within each account.
   What still bounds a mailbox is its own daily cap and warm-up ramp
   (`custom_smtp_service.pick_account`), the Gmail allowance, the plan and
   daily send approval, all checked in `send_message_impl`, which this change
   does not touch. Nothing bounds the deployment's total per sweep.

Not per mailbox, and it cannot be at this point: the sending mailbox is
chosen later, in `send_message_impl`.

### A burst never outlives its own sweep

`_stagger_window_seconds(now)` is the time until the **next** dispatch sweep
(beat fires on minutes `range(4, 60, beat_sweep_minutes)`), less a minute. A
first-touch message whose countdown would exceed it is **not enqueued** — it
waits for the next burst, in `scheduled_at` order.

**Measured from `now`, not assumed.** `dispatch_due_messages_impl` is also
called by hand: `POST /strategies/{id}/run-outbound` (the "Run Pipeline"
button) and the `run_outbound` connector tool. A manual run at :30 has four
minutes before the :34 sweep, not thirty — assuming a full window there would
schedule sends out to :59 and the sweep would re-enqueue every one at countdown
0, collapsing the spacing. Raised by the advisory review on #302.

This is the non-obvious part. A message still `SCHEDULED` when the next sweep
runs is selected again and enqueued with `countdown = 0`, and *that* copy
transmits immediately. The send claim (a conditional `scheduled -> sending`
UPDATE) makes the duplicate harmless, but it does not restore the ordering — so
without the cap the spacing would silently collapse exactly when there is most
to send. `tests/test_send_stagger.py` pins it, and deleting the cap fails that
test.

## The throughput ceiling this creates

A burst spans one sweep, so, **per account owner**:

```
max FIRST-TOUCH sends per burst, per account =
    (beat_sweep_minutes * 60 - 60) / send_stagger_seconds
```

Follow-ups are not staggered, so they are not subject to this ceiling.

At the defaults: `(30*60 - 60) / 60` = **29 per burst**, two bursts an hour,
**~1,392 a day** for each account; there is no ceiling across accounts. The exact
figure is 29 or 30: the loop holds a message only when `countdown > window`, so a
sweep that starts exactly on its mark fits message 0 through 29, and one that starts
a second late fits one fewer (`app/workers/outreach_tasks.py` (first_touches_per_sweep)
returns the on-the-mark 30 and its callers say "about"). The daily job sources
`AUTO_DISCOVERY_LEADS_PER_RUN` leads per active strategy (`app/workers/lead_tasks.py`;
GAP-RT-09), far under that ceiling, so the ceiling binds only on a backlog. Raising
`send_stagger_seconds` lowers the ceiling proportionally; lowering
`beat_sweep_minutes` raises it (and speeds reply pickup) at the cost of letting
the database idle less.

Nothing warns when the ceiling is reached — the deferral is only an INFO log
line naming how many were held and across how many accounts (not which). That count is **eligible first-touch messages
only**: a row skipped for a paused campaign is not "held", and counting it
would inflate the one backlog signal there is. If a backlog ever matters, that
log is the signal, and a real alarm would be the follow-up.

### It costs database idle time

`beat_sweep_minutes = 30` exists partly so a database that bills for idle time
can sleep between bursts. A staggered burst touches the database roughly once a
minute for as long as it runs — up to 29 minutes at the defaults — so with any
backlog it will not idle for five minutes at a stretch. That is accepted:
sending is the point, and the alternative is the bulk pattern this feature
exists to stop. Worth knowing before anyone attributes a database bill to it.

## What this does NOT do

- **It does not change `send_time.place`.** Placement still assigns per-minute
  times and can still put two messages in the same minute; the stagger, not the
  placement, is what separates them now.
- **It does not pace per mailbox or per domain.** The gap is per account
  owner, so two mailboxes of one account sending at once are still one gap
  apart in total, not each — and two accounts that send from the same domain
  are not spaced against each other at all.
- **It does not cap the deployment.** See "One counter per account owner".
- **It did not help the 2026-11-24 batch.** Those fourteen had already been
  placed and went out in the 17:34 burst before this shipped.

## A paused or completed sequence takes no slot (2026-12-22)

The send gate refuses a message of a paused sequence and leaves it queued with
its old time, so that resuming lets it go. Dispatch did not know that: those
rows were due on every sweep, sorted first as the oldest, and each took a
first-touch slot to send nothing. In production about 54 of them filled all 29
slots of every half-hour sweep, so the account's live sequence never opened
anyone. `_live_sequence()` in `app/workers/outreach_tasks.py` now leaves them
out of the query. They stay SCHEDULED, resuming the sequence makes them due
again, and the send gate itself is unchanged (R-L1). DRAFT sequences still
dispatch, because Autopilot enrols into one before marking it active (M-47).

## The hourly rescore must not hold the worker

`conversion_probability.rescore_active_leads` ran over every live lead, hit its 300 s
limit every hour and started at :04, the minute the send sweep starts. With one worker
slot every email waited behind it (seen in production 2026-12-22). A run now stops after
`RESCORE_BUDGET_SECONDS` (60) and takes the longest-unscored leads first, so the next run
carries on. The send path still scores each lead itself before sending.

## Dispatch reads columns, not rows (GAP-OUT-32)

The sweep selected the whole `Strategy` with every due message. A strategy holds its
research documents, so each due email brought another copy over the wire: with about 500
due, the 512 MB worker was killed within seconds of starting the sweep and nothing was
enqueued. It now selects the message id, step number, campaign state and owner only.

`channel_orchestrator.detect_stagnation` had the same fault at the same minute: it checked
every active lead. It now reads only leads with enough sent touches to be stagnant, and
stops after `STAGNATION_BUDGET_SECONDS` (60).

## A sweep queues only what fits in it (2026-12-30)

**What happened.** Production runs one worker process, and one email takes it 35 to 40
seconds. At 14:36 UTC one sweep queued 197 emails on the `outreach` queue. The next dispatch
and the next reply poll were published to that same queue, behind them. For over two hours no
new email was queued, one workspace waited for the whole of the other's backlog, and no reply
was read while follow-ups kept leaving: the poll-before-dispatch order above was lost.

**What changed.**

1. `dispatch`, `poll_replies` and `check_followup_due` are routed to `default`. A worker takes its queues in turn, so they start after the email in hand.
2. `app/services/send_batch.py` cuts a sweep to about `(beat_sweep_minutes * 60 - 60) /
   SEND_SECONDS_ESTIMATE` messages: 43 at the defaults. Accounts take turns; within an account
   follow-ups and first emails take turns, each oldest first. An approved answer to a reply is
   always queued, and first. The rest stay SCHEDULED for the next sweep.

**What it does not do.** It does not send faster: one worker still sends about 90 to 100
emails an hour, held ones included. It is not a gate: every message queued still passes every
check of `send_message_impl` (R-L1), and mailbox caps and the sending ramp are unchanged.
