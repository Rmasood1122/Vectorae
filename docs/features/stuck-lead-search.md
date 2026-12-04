# Clearing a lead search that stopped and never finished

**Route** `POST /strategies/{strategy_id}/leads/search/clear-stalled` · **Service** `app/services/lead_search_recovery.py` (`clear_stalled`, `was_cleared`, `cleared_error`) · **Shared test of "stalled"** `app/services/pipeline_run.py` (`stalled_since`, `stalled_after`, `stalled_message`, `ACTION_CLEAR_STALLED`) · **Doctor** finding `lead_search_stuck` (`app/services/doctor.py`), fix in `app/services/doctor_fixes.py` (so also `POST /doctor/fix/lead_search_stuck` and the `apply_pipeline_health_fix` connector tool) · **Web** `frontend/src/components/pipeline/ClearStalledSearch.tsx`, used by `PipelineRunPanel.tsx` and `frontend/src/components/strategy/LeadRecoveryCard.tsx` · **Tests** `tests/test_stuck_lead_search.py`, `tests/test_stuck_lead_search_stages.py`, `tests/test_find_leads_in_flight.py`, `frontend/src/tests/clearStalledSearch.test.tsx` · **Rules** R-C4, R-C6, R-C7, R-S2

## The report

A founder pressed "Run pipeline now" on the Campaigns page and read:

> A lead search for this strategy is listed as running but has not moved since 2026-11-24 15:53 UTC, so it looks stuck. No new search starts while it is listed. To recover it, open the strategy's page and use the Stuck leads card (Resume verification); if that has nothing to resume, ask your administrator to clear the stuck search.

He is the administrator. Nothing in the product could clear it, and the same paragraph was printed twice in the row. The strategy had sourced no lead for ten days.

## Why one row stopped everything

A lead batch runs once: source, enrich, qualify, find emails, verify, finalize. `lead_tasks.batch_in_flight` counts every batch whose stage is not `FINALIZED` or `FAILED`, and both the daily job and Run Pipeline refuse to start a search while it finds one, because two searches on one set of criteria pay the providers twice (M-46).

A chain can die without reaching a terminal stage: a worker killed mid-task leaves no retry behind (M-38), and before GAP-LV-18 a stage out of retries left the stage where it was. Nothing automatic then moves the batch, so it is "in flight" for ever.

The recoveries that existed act on **leads**, not on the batch:

| Existing action | Picks up | Does not help when |
|---|---|---|
| Resume verification (`lead_batch_resume.resume_strategy`) | batches holding leads at `email_found` | the batch died at `SOURCING`, `ENRICHING`, `QUALIFYING` or `FINDING_EMAILS` with no lead at `email_found` |
| Lead recovery (`lead_recovery.recover`) | leads at `enriched` with no email, and failure-dropped leads | the batch holds none (it died while sourcing) |

A batch that died holding neither kind of lead had no way out at all. `scripts/fail_stuck_strategies.py` does not touch it either: that script fails stuck **strategies** (the research pipeline), never a lead batch.

## What "stalled" means

One test, in one place: `pipeline_run.stalled_since(updated_at, created_at, now)`. A batch is stalled when its row has not changed for **longer than** `pipeline_run.stalled_after()`, which is `lead_batch_resume._active_window()`: twice the task hard limit, 12 minutes at the default `pipeline_step_timeout_seconds` of 300. Exactly at the window is not stalled.

### A stage that has started always shows it

Only the find-emails and verify stages wrote to the batch as they worked. Source, enrich and qualify wrote the row once, at their start, and a failed attempt whose error text was the same as the last one changed no column at all, so a **live** batch retrying one of those stages went silent and read as stalled. Now every stage task begins by writing `updated_at` (`lead_tasks._stage_may_run`, one conditional `UPDATE`), and a failed attempt writes it again before its retry is scheduled. No stage's work changed.

The arithmetic, from the settings (pinned by `test_the_window_exceeds_every_silent_gap_of_a_started_stage`):

| Quantity | Where it comes from | Default |
|---|---|---|
| Soft limit of one stage attempt | `pipeline_step_timeout_seconds` | 300 s |
| Hard limit of one stage attempt | `pipeline_step_timeout_seconds + 60` (`task_time_limit`) | 360 s |
| Delay before a failed attempt is retried | `lead_tasks.STAGE_RETRY_COUNTDOWN_SECONDS` | 30 s |
| Longest one provider back-off sleep | `plumbing._backoff`, capped | 120 s, inside the attempt |
| The stalled window | `2 x (pipeline_step_timeout_seconds + 60)` | 720 s |

A stage that has started is silent for at most one attempt, 360 s: the heartbeat is written when the attempt starts and again when it fails, and a provider back-off is a sleep inside the attempt, bounded by the same limit. Between a failed attempt and its retry it is silent for 30 s plus however long the retry waits in the queue. So the window (720 s) exceeds the longest silent gap of a started stage (360 s) by one whole further attempt, and it was not raised.

**What the window does not cover is the queue.** A stage that is waiting to be picked up writes nothing, and nothing in the product can see the queue. With `CELERY_CONCURRENCY=1` a stage waits behind whatever the worker is doing, and with the worker down it waits indefinitely. The headroom above absorbs a queue wait of up to 360 s after a full-length attempt; beyond that a live search reads as stalled. See "The money consequence".

Run Pipeline's report (`sourcing_stalled_since`) and the clear both call that function, so what the click calls stopped is exactly what the clear will act on. It is not a fourth "is this batch running?" rule (M-46 lists three and says not to merge them): `batch_in_flight` still decides alone whether a new batch may start, and the clear changes the answer only by moving a row to a terminal stage.

## What clearing does

`lead_search_recovery.clear_stalled(db, strategy, *, now=None, dry_run=True, actor=None, request=None)`, for one ownership-checked strategy:

1. Applying takes the strategy row lock the sourcing path takes (`standing_enrollment.lock_strategy`), before it reads any batch. A batch start for the strategy waits until the clear has committed, and the reverse.
2. It reads the strategy's batches that are in flight by the daily job's rule (`lead_tasks._TERMINAL_STAGES`).
3. A batch that moved inside the window goes under `skipped_running` and is not touched.
4. A stalled batch is marked `FAILED`, with a fixed sentence in `error`: `stalled lead search cleared by user <id> at <time> UTC: it was at the <stage> stage and had not moved since <time> UTC. No lead was deleted or changed.` Ids and times only.
5. The write is conditional: `stage` still non-terminal **and** `updated_at` still older than the cutoff. A chain that reported progress between the read and the write matches no row and is reported as running; a second clear finds nothing to do.
6. One `security_audit_events` row (`lead_search.stalled_cleared`, target the strategy, details: the count, the batch ids, the stages) is committed with the change.

`FAILED` is terminal, so the next Run Pipeline click, or the next daily job, starts a new search.

## What clearing does not do

- **It never touches a batch that moved inside the window.** That batch may be running.
- **It deletes no lead and changes no lead's status.** `leads_deleted` and `leads_changed` are always 0; the test compares every lead row before and after.
- **It starts nothing.** No chain, no provider call, no model call.
- **It does not run the pipeline.** The web control tells the person to; Run Pipeline is rate limited and starts paid sourcing.
- **It does not clear on a timer.** See "Automatic clearing".

## The report

The dry run (the default) returns exactly what applying returns, except `dry_run`.

```json
{
  "strategy_id": "…",
  "dry_run": true,
  "cleared": [{
    "batch_id": "…",
    "stage": "finding_emails",
    "started_at": "2026-11-24T15:20:00+00:00",
    "last_moved_at": "2026-11-24T15:53:00+00:00",
    "leads_total": 140,
    "leads_by_status": {"enriched": 132, "dropped": 8},
    "next_steps": [{"action": "lead_recovery", "leads": 132, "message": "…"}],
    "caution": null,
    "summary": "The lead search that started on 2026-11-24 15:20 UTC stopped at the finding emails stage and has not moved since 2026-11-24 15:53 UTC. It holds 140 leads; none is deleted and none changes."
  }],
  "skipped_running": [],
  "leads_deleted": 0,
  "leads_changed": 0,
  "can_search_again": true,
  "message": "…"
}
```

`caution` is a sentence, or `null`. It is set when the search last moved more recently than the broker would still redeliver its task (`lead_search_recovery.queue_window()`, the visibility timeout `pipeline_task_timeout_seconds + 600`: 2 h 10 min at the defaults). It says how long ago the search moved, that its next step may only be waiting behind a worker that is stopped or behind, that this cannot be seen from here, and what clearing then costs. The web control shows it above the confirmation. It is not a probe of the queue: there is none.

`cleared` lists the batches that were cleared, or under a dry run the ones that would be (as `lead_recovery`'s `recovered` does). `can_search_again` is `false` when another batch of the strategy is still inside the window: the stalled one is cleared and the search stays blocked until the other finishes.

### What to do with the leads the dead batch holds

`next_steps` is counted from the rows, with the existing action that reads exactly those rows:

| `action` | Counted as | What then acts on them |
|---|---|---|
| `lead_recovery` | leads of the batch at `enriched` with no email (`lead_recovery`'s own definition of stranded) | `POST /strategies/{id}/leads/recovery`, the Doctor's `leads_stranded` fix, the `recover_leads` tool. Costs provider calls. |
| `resume_verification` | leads of the batch at `email_found` | Resume verification on the Stuck leads card (`POST /strategies/{id}/leads/verify/resume`). Costs one verifier credit per lead. |
| `none` | leads at `sourced`, or at `enriched` with an email already on the row | Nothing. No recovery reads them; they stay in the strategy, and a new search does not add them twice (the provider id is unique per strategy). |

The test applies a clear and then asks both services, in dry run, what they would do: the counts agree.

Both recoveries put the batch back in flight while their chain runs (`QUALIFYING` or `VERIFYING`, with a fresh heartbeat). So recovering the dead batch's leads **before** pressing Run Pipeline blocks the new search until that chain finishes; pressing Run Pipeline first lets the two run side by side on different leads.

## The money consequence

Clearing costs nothing. It removes the one thing that was stopping a paid search, so the next click or daily run starts one: up to `AUTO_DISCOVERY_LEADS_PER_RUN` leads of provider, enrichment and verifier spend, inside the plan's lead room and the monthly spend cap as always.

### A late stage task does nothing

A stage task still waiting in the queue when its batch was cleared used to run when it was delivered: every stage begins by writing its own stage on the batch (`lead_tasks._set_stage`), so it put the cleared batch back in flight and paid the providers beside the new search. Now `lead_tasks._run_stage` asks first (`_stage_may_run`): a batch for which `lead_search_recovery.was_cleared` is true is refused before any provider is called, the task returns `{"skipped": "cleared"}`, and the batch stays `FAILED`. The check and the heartbeat are one conditional `UPDATE`, so a clear and a stage start cannot both win.

A **deliberate** revival still works. `lead_batch_resume.resume_strategy` and `lead_recovery.recover` both rewrite the stage (`VERIFYING`, `QUALIFYING`) and set `error` to `NULL` before they publish a chain, so their batch is no longer "cleared" and its stages run. Both directions are tested.

### What is still not safe: clearing while the worker is down or behind

The double-spend path is closed, but the cost of a wrong clear is not zero. If the worker is down or backlogged for longer than the window, a search whose next stage is only waiting its turn reads as stalled. Clearing it **ends that search for good**: the queued stage then does nothing, the leads it had found stay where they are, and the new search pays for sourcing again. **Do not clear a search while the worker is down or behind.** Check `/health` (`celery: ok`) first. The preview carries `caution` whenever the search moved recently enough for this to be possible, and that is all that is knowable from here.

## Automatic clearing: not built, and when it would be safe

Nothing clears a batch on a timer in this change. A timer at the 12-minute window would double-spend whenever the worker is slow or briefly down.

An automatic clear would be safe when **all three** hold:

1. **The stage runner refuses a cleared batch.** Done (above): `lead_tasks._run_stage` returns without calling a provider when `lead_search_recovery.was_cleared(batch)` is true.
2. **The batch has been silent for longer than any task of its chain can still be pending**: longer than the broker's visibility timeout, `pipeline_task_timeout_seconds + 600` (7,800 s, 2 h 10 min at the defaults), which is also longer than the three 30-second retries plus one hard time limit.
3. **The worker was alive for that time**: `/health` reads `celery: ok`. A queue that nobody is consuming says nothing about whether the chain is dead.

With condition 1 in place, conditions 2 and 3 no longer guard against paying twice; they guard against ending a live search that was only waiting in the queue. Whether to build it, and at what delay, is a founder decision.

## The route

`POST /strategies/{strategy_id}/leads/search/clear-stalled`, body `{"dry_run": true}` (optional; no body is a preview).

| Status | When |
|---|---|
| 200 | A preview, always; or an apply that cleared at least one batch. |
| 404 | The strategy is not the caller's (R-C4). |
| 409 `lead_search_still_running` | Apply, nothing stalled, and a batch of the strategy moved inside the window. `message` says so. Nothing changes. |
| 409 `no_stalled_lead_search` | Apply, and no batch of the strategy is in flight. |
| 429 `rate_limit_exceeded` | An apply: scope `lead_search_clear`, `RATE_LIMIT_AI_ACTION` (60 an hour per account). A preview: its own scope `lead_search_clear_preview`, `RATE_LIMIT_CRM_WRITE` (600 an hour), so previews can never use up the slots of the apply they inform. The limiter is the handler's first statement, before the ownership check, because `tests/test_rate_limit_ordering.py` requires that of every limited route (no lookup before the limit); a request for someone else's strategy therefore still costs the caller one slot of their own. The limiter fails open when Redis errors (ERR-D5). |

Authorization is the neighbouring recovery routes': the signed-in account or its API key, owner-scoped through `_owned_strategy`, with no role check. The audit row's `user_id` is the person who signed in (`request.state.actor`), `owner_user_id` the strategy's owner. The Doctor's fix route keeps its own manager-or-above check.

## Find leads

`POST /strategies/{strategy_id}/leads/source` (the "Auto-find leads" button) and the `source_dataset_leads` connector tool created their batch with neither the in-flight check nor the strategy row lock, so a second click, or a click while the daily job's batch ran, started a second paid search on the same criteria. Both now call one service function, `pipeline_run.refuse_if_search_running`, twice: once early and unlocked, before the ICP model call and the spend forecast, and once under `standing_enrollment.lock_strategy` immediately before the batch row is written, the lock living until that row is committed.

| Status | When |
|---|---|
| 409 `lead_search_in_flight` | A batch of the strategy is in flight. `detail` is `{error, message, batch_id, action, stalled_since}`. For a batch that moved inside the window `message` says a search is already running and `action` is `null`. For a stalled one `message` is the stalled sentence followed by where to press "Clear stuck search", `action` is `"clear_stalled"` and `stalled_since` is when it last moved. Nothing is created, metered or forecast. |

The web app shows `message` as it is (`sourceErrorMessage`). The connector tool answers the same sentence as a tool error.

Autopilot's own sourcing (`autopilot.start_sourcing`) still creates its batch without this check or the lock. It is left as it is: Autopilot sources once per strategy (M-46), and Run Pipeline refuses to source beside it. Quickstart is the same: `app/services/quickstart.py` (start_impl) builds its `LeadBatch` after the plan-room check only, with neither `batch_in_flight` nor the strategy lock. Both are open under GAP-LV-23.

## Run Pipeline

The stalled sentence is now: `The lead search that started on <date> stopped and never finished (no progress since <time> UTC). Clear it to start a new one. Clearing deletes no lead.` The result gains one key, `sourcing_action`: `"clear_stalled"` for a stalled batch, `null` otherwise. Nothing was renamed. The click itself still fails nothing.

## The Doctor

`lead_search_stuck` uses the same words and links to the strategy page. It used to read only batches created in the last seven days, so a search dead for ten days was not reported at all; an in-flight batch older than that, silent for over an hour, is now reported too. A batch a person cleared is not then reported as `lead_search_failed`.

The fix is registered in `doctor_fixes` beside `leads_recoverable` and `leads_stranded`: dry run by default, a strategy id required, rate limited on apply. It is therefore reachable through `POST /doctor/fix/lead_search_stuck` and the `apply_pipeline_health_fix` connector tool, with no new tool. The web Doctor panel does not show a "Preview this fix" button for it (`frontend/src/lib/api/doctor.ts` lists the codes it has a button for); the finding's link opens the strategy page, where the control is.

## The web app

`ClearStalledSearch` is one control in two places: inside the lead-search block of a Run Pipeline result row when the server sent `sourcing_action: "clear_stalled"` (Pipeline page and the Campaigns page's "Run pipeline now"), and on the strategy page's Stuck leads card.

1. "Clear stuck search" calls the route with `dry_run: true` and shows the server's sentence for each search, what can be done with its leads, and that no lead is deleted.
2. "Yes, clear it" applies. "Cancel" applies nothing.
3. Afterwards it says to run the pipeline again. It does not run it.

A refusal is shown in the server's words. The lead-search sentence is shown once in a result row: the server's `summary` repeats it, so the line under the block carries the rest of the summary (`textBesideSourcing`). `row.text`, which the toast uses, is still the whole summary.

## Limits

- Clearing is not safe while the worker is down or behind (above): a search whose next stage is only waiting in the queue reads as stalled, and nothing here can see the queue.
- The audit action has a sentence (`security_audit.ACTION_LABELS`), but its details (the count, the batch ids, the stages) are not shown on the Security page: `SAFE_DETAIL_KEYS` is limited to the actions `security_audit.py` declares itself.
- Autopilot's own batch (`AutopilotLaunch.batch_id`) is never cleared from the launch row: after a clear Autopilot proceeds with the leads it has and still sources once per strategy (M-46).
- Autopilot's `start_sourcing` and Quickstart's `start_impl` do not ask `batch_in_flight` (see "Find leads"; GAP-LV-23).
