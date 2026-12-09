# Monthly lead target

The owner of a strategy can store a number: how many leads they want sourced
for that strategy in a calendar month. Lead sourcing is then spread over the
days left in the month toward that number. It never goes past the plan's lead
limit or the account's spend cap.

**Off by default, twice.** A strategy has no target until its owner sets one,
and nothing paces on a deployment until an administrator switches
`lead_target_enabled` on. With either one off, lead sourcing behaves exactly
as it did before this feature.

## Why this exists, and what was asked for instead

The request was "find 90,000 leads for one strategy on the first day". That is
not what this builds, for three reasons that are all in the code:

1. **No plan allows it.** The largest sold plan, Scale, allows 10,000 leads on
   one strategy (`app/core/plans.py`, `max_leads_per_strategy`). 90,000 is
   refused with the limit named (see "Refusals").
2. **Leads cost money one at a time.** A row from an open data file is a
   business name and perhaps a website. Turning it into a person with a
   verified email address is a paid provider call for the search and another
   for the verification. Open data lowers the cost of *finding the business*;
   it does not make the email free.
3. **The worker cannot hold it.** The worker has 512 MB. A 1,000-lead batch is
   what pushed it past that limit before (M-38, GAP-LV-07), which is why the
   daily job's size is 50.

So the target is reached in small batches, hourly, across the month.

## The pacing rule

Counted at the moment the discovery job looks at the strategy (`now`, in UTC):

```
daily quota = ceil((target - leads sourced earlier this month) / days left)
              days left includes today
next batch  = min(daily quota - leads sourced today,
                  target - leads sourced this month,
                  per-run size,
                  plan lead room)
              never below 0
```

Code: `app/services/lead_target.py` (next_batch_size).

- The daily quota is fixed at the start of the UTC day. Leads that arrive
  today count against it and do not shrink it.
- Nothing is caught up in one burst. A target set on the 20th is spread over
  the days from the 20th.
- A batch that returns fewer new leads than asked (duplicates, suppressed
  rows) leaves a shortfall; the next hourly run asks for the shortfall only.

### Worked example

Target 3,000, set before the 1st of a 30-day month, per-run size 50.

| When | Sourced this month | Sourced today | Daily quota | Next batch |
|---|---|---|---|---|
| Day 1, first run | 0 | 0 | ceil(3000 / 30) = 100 | min(100, 3000, 50) = **50** |
| Day 1, an hour later | 50 | 50 | 100 | min(50, 2950, 50) = **50** |
| Day 1, an hour after that | 100 | 100 | 100 | **0**, counted `target_met` |
| Day 2, first run | 100 | 0 | ceil(2900 / 29) = 100 | **50** |
| Day 30, 2,970 sourced before today | 2,970 | 0 | ceil(30 / 1) = 30 | **30** |

## Every ceiling, and which one wins

The smallest wins. Each is applied where it already was; this feature adds the
first four rows only.

| Ceiling | Value | Where |
|---|---|---|
| The month's remainder | target minus leads sourced this month | `lead_target.py` |
| The day's quota | see the rule above | `lead_target.py` |
| Per-run size | setting `lead_target_max_leads_per_run`, default 50; a value above `leads_max_per_run` (200) is refused | `app/services/system_settings.py` (_INT_CEILINGS) |
| Searches per day | the number the daily quota needs, plus 2 | `app/services/lead_target.py` (EXTRA_BATCHES_PER_DAY) |
| Plan lead room | the plan's `max_leads_per_strategy` minus the strategy's leads that are not dropped; counted over the strategy's whole life, not per month | `app/workers/lead_tasks.py` (strategy_lead_room), and again per lead inside the chain |
| Monthly spend cap | the account's own cap | `spend_guard.batch_scope`, per provider call inside the chain; the pacing also starts no batch for an account already at its cap |
| One search at a time | a strategy with a batch in flight starts nothing | `app/workers/lead_tasks.py` (start_discovery_batch) |
| Search criteria | a strategy with none on record starts nothing (`no_icp`) | `app/workers/lead_tasks.py` (_discover_for) |

The "searches per day" row exists because a source that returns nobody new
leaves the quota unmet, and an hourly job would otherwise pay for the same
fruitless search 24 times a day. It is checked on its own, whatever else is
true of the strategy. In the first build it was the last branch of a chain and
was skipped whenever the plan's room was below the month's remainder or the
target was out of reach: a strategy with 1,000 leads of room and a 3,000 target
started 24 searches in a day where 4 were allowed
(`tests/test_lead_target_hardening.py`). When per-run size is so small that the
quota itself needs 24 or more searches, all 24 hourly searches are inside the
ceiling and run.

Because the plan's lead room is counted over the strategy's whole life, a
strategy that already holds its plan's limit sources nothing more whatever its
target says. `GET /strategies/{id}/lead-target` says so in `reason`.

## Refusals when setting a target

| Request | Answer |
|---|---|
| A number below 1 | 422 `lead_target_invalid` |
| A number above the plan's limit for one strategy | 422 `lead_target_above_plan`, with the limit in the message and in `limit`. Nothing is stored |
| Another account's strategy, or one that does not exist | 404 |

A target above the limit is **refused, not lowered**. A silently lowered
number is how a customer comes to believe they bought 90,000 leads.

Limits today: Free 100, Starter 500, Leads Only 1,000, Pay per meeting 1,000,
Growth 2,500, Scale 10,000. For a plan with no limit of its own (Pro,
Enterprise, an operator-exempted account) the ceiling is
`app/services/lead_target.py` (ABSOLUTE_MAX), 10,000.

### What 90,000 would need

It is a pricing decision, not a setting:

- a plan whose `max_leads_per_strategy` is at least 90,000, with a price that
  covers the provider cost of 90,000 searches and verifications (M-49: a cap
  may not exceed what the price pays for);
- a per-account monthly lead quota, which does not exist (GAP-PRICE-03);
- a worker with more memory than 512 MB, or a larger number of small batches
  than one an hour;
- sending capacity for the result: sourcing leads does not raise any mailbox's
  daily send limit.

## Routes

All three answer 404 for a strategy that is not the caller's (R-C4). The two
writes are rate limited inside the handler.

| Route | Does |
|---|---|
| `GET /strategies/{strategy_id}/lead-target` | the target and its pacing |
| `PUT /strategies/{strategy_id}/lead-target` | body `{"monthly_lead_target": 3000}`; stores it |
| `DELETE /strategies/{strategy_id}/lead-target` | removes it; idempotent |

Each returns: `monthly_lead_target`, `enabled` (the deployment switch),
`month`, `sourced_this_month`, `sourced_today`, `remaining`, `days_left`,
`daily_quota`, `per_run`, `plan_limit`, `plan_room`, `next_batch_size`,
`reason`. `reason` is a sentence when nothing is being sourced or the target
cannot be reached: the switch is off, the spend cap is reached, the plan is
full or has less room than the target needs, the day's searches are used up,
or the target needs more leads a day than hourly searches can deliver.

Setting a target starts no search by itself. There is no connector tool and no
web screen for this yet.

## What runs, and when

- **Hourly:** beat entry `lead-target-top-up`, task
  `leadpilot.leads.lead_target_top_up`, queue `pipeline`. It considers only
  strategies whose campaign is active and that have a target, and does nothing
  while the switch is off. For each it runs the daily job's own step,
  `app/workers/lead_tasks.py` (_discover_for), so every refusal is the same.
- **Daily at 03:15 UTC:** the existing `auto-lead-discovery` job. For a
  strategy with a target, while the switch is on, it uses the paced size
  instead of its fixed 50, so it cannot add 50 on top of a target already met.
  For every other strategy it is unchanged, and its size constant
  `AUTO_DISCOVERY_LEADS_PER_RUN` is unchanged.

Job returns: `{"started": N, "skipped": N}`, plus `no_icp`, `target_met` and
(top-up only) `publish_failed` only when they are not zero. `target_met` means
the paced size came to 0 for any reason; the worker log line
`lead_target_nothing_to_source` carries the counts.

### "The first day"

Nothing is hooked to strategy creation. A new strategy has no search criteria
until its research finishes and a first lead search records them, and a search
without criteria is an unfiltered provider search (GAP-LV-20). The first
hourly run after the strategy is active, has criteria on record and has a
target is the first-day behaviour: it starts that day's first batch.

Autopilot and Quickstart are not changed. They source their own first batch as
before (GAP-LV-12, GAP-LV-23 are open product decisions).

## Switching it on

1. Deploy; migration `0127_strategy_lead_target` adds one nullable
   column, `strategies.monthly_lead_target`. No backfill.
2. In `/admin/settings`, set `lead_target_enabled` to true. No deploy needed.
3. An owner sets a target with the `PUT` route.

To stop: set `lead_target_enabled` to false (targets stay stored), or `DELETE`
one strategy's target. A batch already running finishes.

## The month is the UTC month

"This month" is the UTC calendar month and "today" is the UTC day. There is no
reliable account time zone to use instead (GAP-OUT-12). For an owner in the
Americas the month and the day turn over in the afternoon or evening, local
time.

"Sourced" counts `leads` rows created for the strategy in the period, of every
status, dropped ones included. It is counted from rows, not from a batch's own
summary (M-99).

## Not verified

- **Worker memory above 50 per run.** `lead_target_max_leads_per_run` accepts
  up to 200. Whether the 512 MB worker holds a batch larger than 50 is NOT
  VERIFIED (M-38). Raise it in small steps and watch the worker's memory on
  Render after the first increase.
- **PostgreSQL.** The tests run on SQLite. The two count queries, the strategy
  row lock under two beats during a deploy (M-37), and the migration were not
  run on PostgreSQL.
- **Throughput.** One batch per strategy per hour is the most the top-up
  starts, and only if the previous batch has finished. Scale's 10,000 a month
  needs about 334 leads a day, seven batches of 50. Whether a batch finishes
  inside an hour on the production worker was not measured.
- **Provider cost per lead** at these volumes was not measured here.

## Known limits

- **The target is a pace for the two scheduled jobs, not a ceiling on the
  strategy.** Run Pipeline, the daily auto-run and Find leads call
  `start_discovery_batch` with their own size and do not ask the pacing, so a
  strategy whose target is met still sources when one of them runs. The plan's
  lead room and the spend cap still bound those. Whether a met target should
  refuse them is a product decision that was not made here.

- Nothing tells the owner when a month ends short of its target; the `GET`
  route is the only report.
- A deleted lead no longer counts as sourced, so deleting leads mid-month
  makes room for more to be sourced that month.
- Every skip with a paced size of 0 is counted as `target_met`, including a
  full plan and a reached spend cap; the reason is in the log line and in the
  `GET` route, not in the count's name.
- The two overlapping beats of a deploy (M-37) can both run the top-up in the
  same minute. The strategy row lock in `start_discovery_batch` is what stops
  both starting a batch; on SQLite that lock is a no-op, so the tests do not
  prove it.

## Tests

`tests/test_lead_target.py`, `tests/test_lead_target_migration.py`.
`tests/test_auto_discovery_deadlock.py` passes unchanged.
