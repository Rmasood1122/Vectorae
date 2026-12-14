# Find three times the lead target

Phase **P3** of `docs/program/run-pipeline-v2/STEPS.yaml`. This change is the
arithmetic only. **Nothing calls it, it is off, and it changes no batch size.**

The owner's words: *"then Vectorae Start Finding Leads it find 3x leads of
leads target"*, clarified as *"3x OF TARGETED leads for example user ask for
90,000 leads per month so Vectorae find 270,000"*
(`docs/program/run-pipeline-v2/OWNER-ANSWERS.md`, answers 1 and 2). The target
is `strategies.monthly_lead_target`, set per strategy.

## What already existed

`app/services/lead_target.py` (paced_size) already paces the discovery job
toward the target **itself** (one times), behind the deployment setting
`lead_target_enabled`, and is live code with its own tests
(`tests/test_lead_target.py`). It was not edited. The three-times layer is a
new module beside it and follows its rules on purpose: the UTC calendar month,
counts taken from `leads` rows of every status, and a daily share fixed at the
start of the day.

## What this adds

`app/services/lead_target_multiplier.py`:

| Symbol | What it does |
|---|---|
| `SOURCING_MULTIPLIER` | 3. The owner's sentence is its comment. |
| `ENABLED` | `False`. A constant; `enabled()` accepts the literal `True` only. |
| `monthly_sourcing_goal(strategy, source)` | target × 3 for the dataset source, target × 1 for any other. `None` when no target is stored. **There is no default target**: a strategy nobody set a number on has no goal. A stored value that is not a whole number of at least 1 reads as none. |
| `allowance_for_source(leads, source)` | Pure. The dataset source gets three times; every other value gets its number back unchanged with `paid_source_not_multiplied`. |
| `plan_for_run(db, strategy, *, now, owner_user_id, source, criteria)` | A `RunPlan`: the goal, leads sourced this month and today, what remains, days left, the daily share, the plan's lead room, how many dataset records match, and `this_run`. Reads only. |

### The rule

```
monthly goal = target x 3   (dataset source)   |   target x 1   (any other source)
daily share  = ceil((goal - leads sourced before today) / days left, today included)
this_run     = min(goal - sourced this month,
                   daily share - sourced today,
                   PER_RUN_CEILING (500),
                   the plan's lead room,
                   dataset records matching the criteria, when known)
```

Never below zero. The smallest ceiling wins and is **named** in `limited_by`.
When `this_run` is 0, `reason` says why: `no_target`, `not_owner`, `flag_off`,
`goal_met`, `plan_lead_room_full`, `dataset_has_no_match`, `daily_share_met`.
A ceiling that makes the month's goal unreachable is listed in `shortfalls`
(`plan_lead_room_below_goal`, `dataset_supply_below_goal`,
`runs_left_below_goal`). Nothing is clamped in silence (M-73).

### Only the free source is multiplied

The owner's limit for lead data is "$50 maximum" a month. `FREE_SOURCES` holds
one name, `business_dataset.SOURCE`; the multiplier applies to it and to
nothing else. "apollo", "hunter", an unknown name and no name at all each get
the un-multiplied number: a source must be known to be free to be tripled, so
a provider added later is not tripled by omission. Today
`app/services/business_dataset.py` (choose_source) only ever returns the
dataset, so this rule guards a path that is closed (GAP-LV-24).

### Tenancy, month, clock

- Leads are counted for one strategy **and** one owner (`Product.user_id`). A
  strategy that is not the asking account's answers `not_owner`, with every
  count 0 and no goal shown (R-C4).
- The month is the **UTC** calendar month and "today" is the UTC day. There is
  no trustworthy account time zone (GAP-OUT-12), so for an owner west of UTC
  the month turns over in the afternoon of the last local day.
- `now` is an argument. A naive `now` is read as UTC.
- "Sourced" is every `leads` row created in the period, dropped ones included.
  The plan's lead room excludes dropped rows, as
  `app/workers/lead_tasks.py` (strategy_lead_count) does; a test holds the two
  rules together.

### The dataset bound is an upper bound

`dataset_matches` is `business_dataset.count` for the criteria: every matching
record, including ones the strategy already holds as leads. The exact number
left would need `app/services/business_dataset.py` (already_used), which loads
every used id. So the bound stops a run asking for more than the dataset has
ever held, and does not know how much is unused. Criteria that cannot filter
(`can_filter`) are not counted at all, because that count is the whole table
(GAP-OUT-17).

## Ceilings against what plans sell (M-73)

`PER_RUN_CEILING` is 500, equal to
`app/workers/lead_tasks.py` (AUTO_DISCOVERY_LEADS_PER_RUN), the batch size the
512 MiB worker is known to carry (GAP-LV-07). A test holds the two equal.

It does not clamp a plan: 500 × 24 runs × 28 days = **336,000**, at or above
three times the largest target any plan may store (100,000, from
`app/services/lead_target.py` (ABSOLUTE_MAX) and Growth's
`max_leads_per_strategy`) = 300,000. A test computes this from `PLANS`.

Where a plan **does** stop the goal, it is the plan's own limit and it is
said, not hidden. `max_leads_per_strategy` is a total for the strategy, not a
monthly figure:

| Plan | `max_leads_per_strategy` | Largest target storable | Three times that | Fits? |
|---|---|---|---|---|
| Free | 100 | 100 | 300 | no |
| Starter | 500 | 500 | 1,500 | no |
| Leads Only, Pay per meeting | 1,000 | 1,000 | 3,000 | no |
| Scale | 10,000 | 10,000 | 30,000 | no |
| Growth | 100,000 | 100,000 | 300,000 | no |
| Pro, Enterprise, limit-exempt account | unlimited | 100,000 | 300,000 | yes |

On every plan with a number, three times a target at the plan's limit cannot
fit in the strategy, and a target above one third of the limit cannot be
tripled in even the first month. The owner's example, a target of 90,000, can
be stored on Growth, Pro, Enterprise or a limit-exempt account; on Growth the
strategy stops at 100,000 held leads, so 270,000 is not reachable there.
`plan_for_run` reports `plan_lead_room_below_goal`. Changing a plan's limit
is a pricing decision and is not made here.

## Throughput: what the current chain can source

Arithmetic from constants in the tree. None of it is a promise, and no batch
duration was measured.

- The goal: 270,000 a month is **9,000 a day** in a 30-day month (9,643 in a
  28-day month).
- Not paced (today's default, `lead_target_enabled` off): the daily job runs
  once, at 03:15 UTC, for 500 leads. **500 a day, 15,000 a month, 5.6% of
  270,000.**
- Paced by the existing module: the top-up runs hourly and one batch asks for
  `lead_target_max_leads_per_run`, default 50, refused above
  `leads_max_per_run` (200). **1,200 a day (36,000 a month) at the default;
  4,800 a day (144,000 a month) at the highest value the setting accepts.**
  That is 53% of 270,000.
- With this module's 500 per run, hourly: **12,000 a day, 360,000 a month**,
  which covers 270,000 only if **every** 500-lead batch finishes its whole
  chain (source, enrich, qualify, find emails, verify, read websites,
  finalize) inside one hour, every hour of the month. A strategy may have one
  batch in flight, so a batch that takes two hours halves the figure.
- What that asks of the worker: 9,000 leads a day is one lead every
  **9.6 seconds**, end to end, around the clock, on a worker that also runs
  every send, reply poll and scheduled job. `render.yaml` sets
  `CELERY_CONCURRENCY` to 2; MEMORY.md M-37 and GAP-LV-07 record 1 as what
  stopped the memory kills. Which is live was not read (R-S2). At 2 the
  figure is one lead every 19.2 seconds per process. A stage task stops at
  `pipeline_step_timeout_seconds` (300 s) and hands over in chunks of 200
  (find), 500 (verify) and 100 (websites); enrich, qualify and finalize have
  no handover (M-92).

So: the arithmetic permits 270,000 a month at 500 per hourly run, and nothing
measured says a 500-lead batch finishes in an hour. Until one is timed on the
deployed worker, 270,000 a month is **unproven**, and 144,000 is the most the
existing settings allow.

## Supply

`docs/features/open-data-lead-sources.md` catalogues 24 sources, about 2.19
million rows in all, and records that **no import was run**. At 270,000 new
businesses a month, and never the same record twice for a strategy, the whole
catalogue with no ICP filter at all lasts 2,190,000 / 270,000 = **8.1
months**; with a real ICP, less. What production's dataset holds today was not
read (R-S2).

## Cost: a free source is not a free lead

The dataset row costs nothing. The stages after it do: a dataset lead with no
domain is looked up by name and its email is found and verified through paid
providers (`app/workers/lead_tasks.py` (_find_emails_waterfall)). Tripling the rows
sourced triples those calls unless the surplus is filtered out before them.
Two existing guards meet this:

- `app/services/spend_guard.py` (forecast_enrichment_run) prices a run from
  credits per **requested** lead (`DEFAULT_CREDITS_PER_LEAD`: 2.0 Apollo and
  1.5 Hunter until an account has three finished runs), whatever the source.
  A tripled request is a tripled forecast, and an account with a $50 monthly
  cap will be refused before a batch exists.
- `spend_guard.batch_scope` stops a chain per provider call at the cap.

This module adds no spend check of its own and bypasses none.

## Surplus leads: not built here

Sourcing three times the target means up to two thirds of the rows are not
needed that month. This module **does not keep them for a later month's sends
and does not delete them**. It deletes nothing. Retention or erasure of
surplus leads is **not built**. Building it would take: a decision by the
founders and a lawyer on how long an unneeded lead may be stored; a new
service that picks the leads (for example, never verified after a number of
days) and a scheduled job in `app/workers/` to remove or anonymise them, with
a dry run first (R-S7); and a suppression-safe way to do it, since a dropped
lead's objection must outlive the row.

`docs/program/run-pipeline-v2/R3-legal-exposure.md` (section A) goes further:
it finds no lawful basis under GDPR Art. 6(1)(f) for a multiplier that
**writes** three times the rows to `leads`, and names the alternative —
evaluate the wider set before persisting and store only what passes. That is
a different design from the chain as it stands, which writes a `leads` row at
sourcing. It is a founder and lawyer question and it blocks switching this on
for any strategy whose leads may be in the EU or UK.

## Wiring (not done)

1. **Flag — done 2026-12-13, still off.** `lead_target_multiplier_enabled` is
   in `app/services/system_settings.py` (DEFAULTS), default False, pinned by
   `tests/test_run_pipeline_v2_flags.py`.
   `app/services/lead_target_multiplier.py` (enabled) reads it defensively
   when given a session (only a stored bool True is on, M-82); the module
   constant `ENABLED` stays as a code-side switch and is still False.
2. **The daily job and the hourly top-up** share one step,
   `app/workers/lead_tasks.py` (_discover_for). Where it reads
   `lead_target.paced_size`, it would instead call `plan_for_run` with the
   criteria it already has, the source `choose_source` returned and the owner
   from `notifications.owner_of_strategy`, pass `this_run` as
   `requested_leads`, and return `DISCOVERY_TARGET_MET` when it is 0. The
   top-up (`lead_target_top_up_impl`) is gated on `lead_target.enabled`, so
   both switches must agree, or the two modules be merged into one caller.
3. **Run Pipeline.** `app/services/pipeline_run.py` (_decide_sourcing) sets
   `requested = lead_target.per_run(db)` before the spend forecast;
   `this_run` would replace it there, so the forecast sees the real size.
4. `start_discovery_batch` needs no change: it takes `requested_leads`.

For the chain to reach 270,000 a month, beyond the wiring: a plan whose lead
room holds it; a measured 500-lead batch time under an hour, or more worker
capacity; a dataset imported and large enough; a spend cap and forecast that
match what the paid stages will cost at that volume; and the surplus question
above answered.

## Tests

`tests/test_lead_target_multiplier.py`, offline, `now` pinned and every
`created_at` written explicitly (M-69): 90,000 → 270,000; no target → no goal
and `this_run` 0 with a reason; counts per strategy and per owner on a
two-tenant fixture; the month boundary on both sides; goal met; a paid source
not multiplied; the ceiling against every plan (M-73); and no writes — every
statement issued is a `SELECT` and every table is unchanged.

## Open, reported not fixed (R-C1)

- Scale ($1,799) allows 10,000 leads per strategy and Growth ($749) allows
  100,000 (`app/core/plans.py` (PLANS)).
- `business_dataset.search` excludes used records with a `NOT IN` over every
  id `already_used` loads into memory; at hundreds of thousands of leads per
  strategy that is a very large statement and set on a 512 MiB worker.
- `forecast_enrichment_run` charges Apollo credits to the forecast of a run
  that will source from the dataset.
- The comment above `AUTO_DISCOVERY_LEADS_PER_RUN` says "For 90k leads/month:
  schedule runs 6x/day"; the job is scheduled once a day, and 6 × 500 × 30 is
  90,000 only if nothing is tripled.

## Wired 2026-12-13 (still off)

The switch is now a registered setting, `lead_target_multiplier_enabled`
(default **False**), read defensively by `app/services/lead_target_multiplier.py`
(enabled); the module constant `ENABLED` still forces it on for a test.

* Daily job: `app/workers/lead_tasks.py` (_multiplied_size), called from
  `_discover_for` only for a strategy that is already paced (monthly targets
  on and a target stored). The batch asks for `plan_for_run(...).this_run`; a
  plan that answers 0 starts nothing (reported as target met).
* The click: `app/services/pipeline_run.py` (_multiplied_request), under the
  same two switches. A plan that answers 0 is refused with the new sourcing
  reason `lead_target_met`.
* Off, no target, no owner, criteria that name no source, or the plan raising:
  the number used today is used, unchanged.

Not done: the web client's list of sourcing reasons does not know
`lead_target_met` (it shows the server's message); the per-run ceiling, the
runs per day and the plan limits in "Ceilings" above are unchanged, so the
arithmetic there still bounds what ON can source.
