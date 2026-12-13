# A lead stage stopped by a circuit breaker waits for the breaker

## The defect

`_run_stage` retried a failed lead stage on a flat
`STAGE_RETRY_COUNTDOWN_SECONDS = 30`, three times. A provider's circuit
breaker stays open for `circuit_cooldown_seconds` (300). So a stage stopped
by an open breaker spent its **whole retry budget — 90 s — inside one
cooldown**: every attempt failed instantly with the same `CircuitOpenError`,
`_retries_exhausted` then marked the batch `FAILED`, and the chain never
reached `finalize`.

That is how one Hunter 429 on 2026-11-23 left **424 leads stranded at
`enriched`** with no email and their batches dead (GAP-LV-18, M-90). It is
not a retry — it is three guaranteed failures and a dead batch.

Measured again 2026-12-13: **Hunter itself is healthy** — `GET
https://api.hunter.io/v2/account` reads 1,428 of 2,000 credits remaining on
the Starter plan, resetting 2026-12-25. The supplier is not the open
problem; what a supplier hiccup *costs* is.

## Why it needs fixing in `_run_stage`, not per stage

`verify` and `find_emails` each learned to stop cleanly on an open breaker
(`app/workers/lead_tasks.py`, the `except CircuitOpenError` branches). The
other four stages — `source`, `enrich`, `qualify`, `finalize` — have **no
provider-error branch at all**; `grep` for `CircuitOpenError` inside them
returns nothing, which `test_four_stages_still_have_no_provider_branch`
pins. For those the exception still reaches `_run_stage`.

Deciding the wait in `_run_stage` covers every stage at once, including one
added later. Asking each stage to remember is the shape that let whole
modules go missing from a hand-written list before (M-89).

## What changed

`app/workers/lead_tasks.py`:

* `_retry_countdown(exc)` — the wait before a retry.
  * `CircuitOpenError` or `RateLimitExceeded` → the breaker's cooldown plus
    `BREAKER_RETRY_MARGIN_SECONDS` (30), so the retry lands *after* the
    breaker may close.
  * anything else → the unchanged 30 s.
* `task.retry(..., countdown=_retry_countdown(exc))`.

Nothing else moved: the batch still goes `FAILED` on an exhausted budget, the
heartbeat is still written on every attempt, and no threshold was relaxed
(R-G2).

## Decisions worth keeping

**It reads the breaker's own remaining seconds.** `CircuitOpenError` carries
`retry_in_seconds` — what is actually left of the cooldown. A breaker 250 s
into a 300 s cooldown is waited for ~80 s, not another 330. Using the
configured cooldown blindly would stall a stage for nearly twice as long as
the provider is paused. `RateLimitExceeded` carries no such field, so the
configured cooldown is the floor there.

**`RateLimitExceeded` is named explicitly** even though a 429 is also what
*opens* the breaker: retrying it sooner than the cooldown is what trips the
breaker again. It subclasses `ExternalAPIError`, so it has to be matched
first or it would take the short wait.

**`CircuitOpenError` is not an `ExternalAPIError`.** Separate base classes in
`app/integrations/plumbing.py`. That is exactly why four stages let it
through, and both premises are pinned by tests rather than assumed.

**An ordinary provider error keeps the 30 s wait.** A 500 or a bad key is not
a cooldown, and making every failure wait five minutes would slow every
ordinary retry for no gain.

**The wait stays inside the stalled window.** `lead_batch_resume` reads a
batch as stalled after `2*(pipeline_step_timeout_seconds+60)` = 720 s, and
`_run_stage` writes a heartbeat on every retry, so the gap between heartbeats
is one countdown (330 s at the defaults). Asserted, because a batch *waiting*
for a breaker must not be reported as stuck and offered for clearing.

## Not covered

- **The 424 + 451 leads already stranded.** This stops the next supplier
  hiccup from costing a batch; it moves nothing that is already dead. The
  recovery route and the `recover_leads` connector tool exist for those and
  still have to be run (R-S2 blocks an agent from the production data).
- **A worst case of about 17 minutes.** Three retries at 330 s means a batch
  stopped by a breaker can sit for ~16.5 min before `FAILED`. That is the
  intended trade: the alternative is dying in 90 s. Nothing watches it
  meanwhile beyond the heartbeat.
- **The four stages still have no clean stop of their own.** They now wait
  the right amount instead of failing fast, which is strictly better, but a
  stage that handled the breaker itself would keep its partial work. Reported,
  not built (R-C1).
- Whether the *domain-lookup* provider behind GAP-LV-01's 451 drops is
  healthy is still unmeasured — it is not Hunter.

## Tests

`tests/test_stage_retry_breaker.py` — 11 tests. **7 failed before the
change**, all 11 pass after:

```
python3 -m pytest tests/test_stage_retry_breaker.py -q
# before: 7 failed, 4 passed      after: 11 passed
python3 -m pytest tests/test_stranded_lead_recovery.py \
  tests/test_auto_discovery_deadlock.py tests/test_lead_recovery.py \
  tests/test_find_emails_handover.py tests/test_stuck_lead_search.py \
  tests/test_apollo_search_continuation.py tests/test_spend_guard.py -q
# 238 passed, 15 skipped
```
