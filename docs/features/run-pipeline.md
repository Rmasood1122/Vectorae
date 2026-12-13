# Run Pipeline: one click, one strategy, the truth about what happened

**Route** `POST /strategies/{strategy_id}/run-outbound` (the Pipeline page's "Run Pipeline" button) · **Connector tools** `run_outbound`, `run_outbound_in_workspace` · **Service** `app/services/pipeline_run.py` (`run`, `refusal`, `known_icp`, `rate_identity`, `stalled_after`, `stalled_since`, `stalled_message`) · **Workers** `app/workers/lead_tasks.py` (`batch_in_flight`, `start_discovery_batch`, `has_search_criteria`, `auto_discover_leads_impl`), `app/workers/outreach_tasks.py` (`dispatch_due_messages_impl(strategy_id=...)`, `_strategy_scope`) · **Tests** `tests/test_pipeline_run.py`, `tests/mcp/test_run_outbound_tools.py`, `tests/test_auto_discovery_deadlock.py` · **Rules** R-C4, R-C6, R-C7, R-L1, R-L6

## The requirement

"Every morning I open each client account's Pipeline page and click Run Pipeline. It finds new leads and enrols them in my one sequence. No more silent nothing."

## What the button did before

Measured on the base commit; the failing run of the new tests is the record.

| It said or did | What was true |
|---|---|
| `advance_queued: true`, always | `autopilot_tasks.enqueue_advance` enqueues nothing and returns `False` for a strategy with no enabled Autopilot row. The route ignored the return value. |
| "sources new leads" | Only through Autopilot, which sources one batch per strategy, ever (M-46). With Autopilot off, the button sourced nothing. |
| "enrolls verified leads" | Only through Autopilot. With Autopilot off, nobody was enrolled. |
| `messages_dispatched_now: N` | `dispatch_due_messages_impl(db)` had no scope: one account's click enqueued every account's due messages, resumed every account's due paused enrollments, and reported the total as this strategy's. |
| no rate limit | It is the manual trigger for paid work. |
| `run_outbound` connector tool | A second copy of the route's body, with the same defects. |
| `run_outbound_in_workspace` connector tool | Passed a `Strategy` where `autopilot.advance` takes an id and called `.get()` on the string it returns: it raised for every caller. It was registered as a read tool. |

## What it does now

The route, and both connector tools, call `pipeline_run.run(db, strategy, user)`. For that one strategy, in this order:

1. **Sourcing.** If no lead batch of the strategy is in flight, start one. It is the daily job's batch: the same function (`lead_tasks.start_discovery_batch`), the same size (`AUTO_DISCOVERY_LEADS_PER_RUN`), the same criteria and source (`pipeline_run.known_icp`, `business_dataset.choose_source`) and the same in-flight rule (`lead_tasks.batch_in_flight`: any stage other than `FINALIZED` or `FAILED`). A strategy whose Autopilot is enabled is not sourced by the button at all (see "No double spend").
2. **Enrolment.** If the strategy has a standing sequence (`docs/features/standing-sequence.md`), call `standing_enrollment.enroll_new_leads`. Its dict is returned unchanged under `enrollment`.
3. **Autopilot.** The same `enqueue_advance` call as before. Its real return value is reported.
4. **Dispatch.** Enqueue this strategy's due `scheduled` messages, and no other strategy's.

Leads found by step 1 are not ready when the request returns. The chain runs on the worker and takes minutes; when it finalizes, the standing sequence enrols the new verified leads by itself (`_enroll_standing`). Step 2 of this click enrols what earlier batches verified. A lead is therefore usually enrolled by the batch's own finalize, and the next morning's click picks up anyone that run held back.

### Sourcing is refused, not silent

| `sourcing` | `sourcing_reason` | When |
|---|---|---|
| `started` | `null` | A batch was created and its chain published. `sourcing_batch_id`, `sourcing_requested_leads`. |
| `in_flight` | `batch_in_flight` | A batch of this strategy is still running. `sourcing_batch_id` is that batch. Nothing is started: a second batch pays the providers twice (M-46). When that batch stopped, `sourcing_stalled_since` and `sourcing_action: "clear_stalled"` are set (see "A batch that stopped"). |
| `refused` | `autopilot_sources` | Autopilot is enabled for the strategy. Autopilot sources its own batch, so the button does not. |
| `refused` | `plan_lead_room` | `lead_tasks.strategy_lead_room` is 0: the plan's `max_leads_per_strategy` is reached. |
| `refused` | `lead_target_met` | Only while `lead_target_multiplier_enabled` is on (default off): this month's lead target is already sourced (`pipeline_run._multiplied_request`). |
| `refused` | `no_icp` | No lead-search criteria are on record for the strategy. |
| `refused` | `monthly_spend_cap_reached` | The F07 forecast for the batch does not fit the account's monthly cap (`spend_guard_api.guard_enrichment_run`, the check the Find-leads button and Autopilot use). The refused forecast is stored, as it is for them. |
| `refused` | `owner_not_found` | The strategy's product has no owner row. |
| `error` | `publish_failed` | The batch row was created but its chain could not be handed to the worker. The batch has been marked `FAILED` (`sourcing_batch_id` names it), nothing was searched or spent, and the next click can start one. `ok` is `false`. |
| `error` | `error` | The step raised before any batch existed. See "A failing step". |
| `started` | `forecast_not_linked` | The batch is running, but its spend forecast could not be attached to it. `ok` is `false`, `errors` holds `sourcing`. |

`sourcing_message` carries the sentence a person can read.

### Where the search criteria come from

`pipeline_run.known_icp` makes no model call. It returns Autopilot's cached criteria (`autopilot_launches.icp_json`, which the `update_icp` tool edits) when there are any, otherwise the criteria of the strategy's most recent batch that carries some, however many newer batches carry none (every daily batch made before the daily job passed criteria has none, and a fixed look-back of 20 batches would have read "no criteria" after three weeks of daily sourcing: GAP-OUT-18). When no batch carries any, it returns the ICP that `ensure_pattern_key` stored on the strategy row at its first lead search (`icp_extraction.stored_icp`; canonical form, so lower-cased). "Carries some" is `lead_tasks.has_search_criteria`: NULL, `{}` and keys holding empty lists do not. The source (`dataset` or the provider) is chosen from those criteria by `business_dataset.choose_source`, as Find leads does; criteria that hold only job titles or company sizes go to the provider, because the dataset cannot filter on them (GAP-OUT-17, `docs/features/business-dataset.md`).

The sourcing step ends its transaction before the next step starts, whatever it decided. A refusal used to return still holding the strategy's row lock through the enrolment step, so the worker's daily job for that strategy waited. It is a commit, not a rollback, so nothing the session held unflushed is lost.

With no criteria on record the answer is `refused` / `no_icp`. Pressing **Find leads** once puts criteria on record.

"Criteria" means criteria that would filter a search: at least one of `titles`, `industries`, `locations`, `company_size_ranges`, `keywords` holds a value (`lead_tasks.has_search_criteria`). `{}` and `{"titles": []}` both build an empty provider query, which returns arbitrary people.

### The daily job uses the same criteria, and no batch starts without any

The daily job (`leadpilot.leads.auto_discover`) used to create its batch with no criteria and the configured provider. `source_leads_impl` then searched with `{}`: fifty people with no title, industry or location filter. With a standing sequence those people were enrolled when the batch finalized, and emailed.

Now, for each active strategy, the daily job reads `known_icp` and chooses the source with `choose_source`, exactly as the button does. A strategy with no criteria on record is skipped: the job logs a warning (`auto_discover_leads no_icp strategy=<id>`, ids only) and counts it. The job's return is `{"started": N, "skipped": N}` as before, plus `"no_icp": N` when at least one strategy was skipped for that reason. The key is absent when the count is zero.

`start_discovery_batch` refuses empty criteria for every caller: it raises `NoSearchCriteria` and creates nothing. There is no default, so a new caller cannot start an unfiltered search by leaving the argument out.

### The daily search continues where the last one stopped

`ApolloAdapter.search` always read page 1 with the same filters (and that page is cached for a day), so from the second day the daily job read the same people again; every one was skipped as a duplicate before enrichment, and daily sourcing added almost nothing.

A source that can continue (it has `search_from`; Apollo does) is now started at the record where the last search **of the same criteria for the same strategy** stopped (`app/services/lead_search_cursor.py`). No schema change: the position is kept in the batch's own `summary_json`, an existing JSON column, under `search_cursor`:

```json
{"provider": "apollo", "criteria": "<sha256 of the criteria>", "start": 50, "next": 100,
 "exhausted": false, "as_keywords": false}
```

- **Where a search starts** is read from the newest *earlier* batch of the strategy with the same provider and the same criteria fingerprint, never from the batch itself. A retried source stage therefore reads the same records again (the same cached pages), not the ones after them.
- **The cursor is written when the source stage has inserted its leads**, and the finalize stage keeps it when it writes the counts. A stage that died part-way wrote none, so the next search covers the same records and the dedupe skips what was inserted.
- **The page size is fixed** in a continued search (`apollo_page_size`, at most 100). `search` shrinks its last request to the leads still wanted, which makes a page number mean different records; a continued search reads the whole page and takes what it needs, and the next search re-reads that page and skips the records already taken.
- **Changed criteria start at the first record.** Different criteria are a different result list. Going back to earlier criteria continues them.
- **The keyword fallback is remembered.** When the exact industry filter finds nobody at the first record, the industries are sent as keywords, as before; that is a different list, so the next search continues the keyword list (`as_keywords`). Past the first record an empty answer means the list is exhausted, never "try keywords".
- **Exhaustion is reported, not looped.** When the provider has no more records, or Apollo's ceiling of 500 pages is reached, the search ends, the source stage's result carries `search_exhausted: true` (with `search_start` and `search_next`), and the cursor says so. The next search of those criteria starts again at the first record: one pass, which finds whoever has appeared since and skips everyone else as a duplicate.

Limits: the provider's ordering is its own, so people added or removed between two searches shift the list and a record can be read twice (skipped) or missed until the next restart. A page cached within the last day is served from the cache, including the first page of a restart. The walk back over earlier batches stops after 200; beyond it the search starts at the first record. The `dataset` source is unchanged: it already skips the records a strategy has.

### No double spend

Two things could start two paid searches for one strategy.

- **A race.** "Is a batch in flight?" and the insert were two statements. The button and the daily job now take a row lock on the strategy (`SELECT ... FOR UPDATE`, `standing_enrollment.lock_strategy`) before the in-flight check. `start_discovery_batch` takes it again and asks `batch_in_flight` again in the same transaction as the insert, and raises `DiscoveryInFlight` when another batch got there first; the button then answers `in_flight` with that batch's id. The second lock is needed because the spend forecast between the two may commit, which releases the first. SQLite ignores `FOR UPDATE`, so the tests assert the order of the calls and the statement, and replay the race by committing a batch between the check and the insert.
- **Autopilot.** With Autopilot enabled and no batch of its own yet, one click started the button's batch and queued an Autopilot advance that sources another (`autopilot.advance` does not ask `batch_in_flight`). The button now answers `refused` / `autopilot_sources` for a strategy whose Autopilot is enabled and leaves the search to Autopilot. The nudge in step 3 is unchanged.

### A batch that stopped

An in-flight batch whose row has not changed for longer than `pipeline_run.stalled_after()` is reported: `sourcing` stays `in_flight`, `sourcing_stalled_since` is the ISO time the row last changed, `sourcing_action` is `"clear_stalled"`, and the sentence is "The lead search that started on <date> stopped and never finished (no progress since <time> UTC). Clear it to start a new one. Clearing deletes no lead." The window is the recovery services' own heartbeat window (`lead_batch_resume._active_window`, twice the hard step limit). The test is `pipeline_run.stalled_since`, and the clear calls the same function, so the click says "clear it" exactly when the clear will act.

The click itself is still a report only. The batch is not failed or reset by it, and `batch_in_flight` alone still decides whether a new batch may start. M-46 lists three "is this batch running?" rules that answer different questions; this adds none.

Clearing is the owner's own action, on its own route, with a preview first: `POST /strategies/{strategy_id}/leads/search/clear-stalled` (`docs/features/stuck-lead-search.md`). The sentence used to end "ask your administrator to clear the stuck search"; the person reading it was the administrator and nothing could clear it.

### Checks that are stricter than the daily job's

The daily job checks only the in-flight rule and the criteria before it creates a batch; the plan's lead room and the monthly spend cap are enforced inside the chain (`source_leads_impl` per lead, `spend_guard.batch_scope` per provider call). Those still apply to a batch started here. The click adds two checks before a batch exists, so a refusal is said out loud instead of appearing as a batch that silently adds nothing:

- plan lead room, because the chain's own check runs after the provider search has been paid for;
- the F07 forecast, because every other user-triggered sourcing path has it.

### The result

HTTP 202. `ok`, `summary`, `nothing_happened` and one group of fields per step:

```json
{
  "strategy_id": "…",
  "ok": true,
  "summary": "A search for up to 50 new leads started; 12 lead(s) enrolled; 3 due message(s) handed to sending.",
  "nothing_happened": false,
  "nothing_happened_reason": null,
  "sourcing": "started",
  "sourcing_reason": null,
  "sourcing_message": null,
  "sourcing_batch_id": "…",
  "sourcing_requested_leads": 50,
  "sourcing_stalled_since": null,
  "sourcing_action": null,
  "standing_sequence": true,
  "enrollment": {"sequence_id": "…", "enrolled": 12, "held_back": 0, "reason": null,
                 "already_enrolled": 0, "detail": null},
  "autopilot": "off",
  "advance_queued": false,
  "messages_dispatched_now": 3,
  "messages_held_for_next_sweep": 0,
  "errors": []
}
```

- `enrollment` is `null` when the strategy has no standing sequence (`standing_sequence: false`); the summary says so. It is also `null`, with `standing_sequence: true` and `"enrollment"` in `errors`, when the strategy has one and the enrolment run raised; nothing is then said about how many were enrolled (the run stores what it wrote on the sequence). Otherwise it is the standing service's dict, unchanged: `already_enrolled` counts leads someone else enrolled first, and `detail` is the launch gate's refusal in full when `reason` starts with `launch_refused`.
- When nobody was enrolled, the summary gives the reason as a sentence. Every reason the standing service can return has one (`pipeline_run._ENROLLMENT_TEXT`, then the standing service's own owner notice); a test reads the reasons out of that service's source and fails when one has none.
- `autopilot` is `queued`, `off` or `error`. `advance_queued` is kept for the existing web client and is now the real value.
- `messages_dispatched_now` counts messages handed to the send task for this strategy. Each still passes every send-time check, daily send approval included, so "dispatched" is not "sent".
- `messages_held_for_next_sweep` counts due messages the dispatch did not hand over. First-touch messages are spaced out (`docs/features/send-stagger.md`), and those that do not fit before the next sweep stay scheduled for it. When it is above zero the summary says how many and gives an estimate (`pipeline_run.held_messages_text`): about how many first messages one account gets out per sending round, how often a round runs, and so about how many more rounds and how long these need, "if sending stays approved and the mailboxes are within their daily limits". The per-round figure is `outreach_tasks.first_touches_per_sweep()`, the dispatch's own arithmetic for a sweep that starts on its mark: `(beat_sweep_minutes x 60 - 60) // send_stagger_seconds + 1`, 30 at the defaults; with the stagger off nothing is held by spacing and no figure is given. It used to say the rest "follow at the next sending sweep (within about 30 minutes)", which was false for any backlog over one round: 396 held is about 14 rounds, seven hours. It is an estimate, not a promise: a mailbox's daily limit, the send window, a missing sender or a withdrawn approval each hold a message longer.
- `sourcing_action` names what a person can press about the sourcing answer: `"clear_stalled"` for a batch that stopped, `null` otherwise. A client puts a control on the value it knows and ignores any other.
- `nothing_happened` is `true` when no batch was started, nobody was enrolled, Autopilot was not queued and no message was dispatched. `nothing_happened_reason` joins the sourcing sentence and the enrolment sentence. An in-flight batch with nothing else to do is reported as nothing happened, with that reason.
- `ok` is `false` only when a step raised.

### Verified leads first

**Requirement** (2026-12-04): before searching for new leads, contact the verified leads the strategy already has; search only when none is waiting.

`POST /strategies/{strategy_id}/run-outbound` takes an optional JSON body `{"verified_leads_first": true}`. With no body, or `false`, the click is exactly as above. With `true`:

1. `pipeline_run.verified_waiting` counts the strategy's leads that are `verified`, in no sequence of the strategy, not imported customers, have an email, and that enrolment could reach (not suppressed, not excluded, not departed: `standing_enrollment.unenrolled_verified_leads`, Autopilot's own predicates). A lead enrolment could never reach is not counted, or it would hold off every search for good.
2. One or more waiting: step 1 starts **no search**. `sourcing` is `skipped`, `sourcing_reason` is `verified_leads_waiting`, and `sourcing_message` says how many. Steps 2 to 4 run as always: the standing sequence, if there is one, enrols them; due messages are dispatched.
3. None waiting: step 1 runs as above.

The result carries `verified_leads_first` (the option) and `verified_waiting` (the count, `null` when the option was off). A failure while counting is reported as `verified_waiting` in `errors`, and the search then goes ahead as if none waited.

**Without a standing sequence, the click enrols nobody.** Enrolment from this button goes only through the standing sequence and its stored lawful-basis confirmation; this option adds no other enrolment path. So with automatic enrolment off and leads waiting, the run skips the search, enrols nobody, and the summary says to use Enroll leads on a sequence or switch automatic enrolment on.

"Waiting" means **not enrolled**. A lead that is enrolled and whose first message is still scheduled (held by first-touch spacing, `messages_held_for_next_sweep`) is not waiting, so that backlog does not hold off a search.

`GET /strategies/{strategy_id}/run-outbound/preview` returns `{"strategy_id", "verified_waiting", "standing_sequence"}` for the web dialog. Read only, owner-checked (404 for another account's strategy), not rate limited. The run counts again when it starts; the preview only explains what the click will do.

The connector tools `run_outbound` and `run_outbound_in_workspace` do not take the option yet; they run without it.

### A failing step

Each step runs on its own. A step that raises is logged with its traceback, the session is rolled back, the step's name is appended to `errors`, and the later steps still run: a batch that was started must not be hidden behind a 500 from the dispatch. Exception text never reaches the response. A `ComplianceError` is not caught (R-L6).

The sourcing step says "could not be started" only when no batch row exists. A failure after the row was created is reported as what is true of that row: `publish_failed` (the batch is `FAILED`) or `forecast_not_linked` (the batch is running).

### One clock per run

`run` reads the time once (`pipeline_run._now()`, or its `now` argument) and hands that instant to the stuck-batch report, to enrolment and to dispatch. The route and the connector tools pass no `now`. The Spend Guard forecast, the rate limiter and the launch gate read their own clocks.

### Refusals of the whole call

| Status | When |
|---|---|
| 404 | The strategy is not the caller's (R-C4). |
| 409 | The strategy is not `verified`, or its campaign is not `active`. Same free-text details as before. |
| 429 `rate_limit_exceeded` | More than `RATE_LIMIT_LEADS_SOURCE` calls (default 5) in an hour for this account **and this strategy**. One bucket per strategy, so a person with many strategies can click each once; a loop on one stops. Scope `pipeline_run`. The connector tools share the bucket. The limiter fails open when Redis errors (ERR-D5). |

No new error code.

### Dispatch scope

`dispatch_due_messages_impl` takes an optional keyword `strategy_id`. Given, it adds two clauses (`_strategy_scope`): the message's sequence belongs to that strategy and the message's lead belongs to that strategy. A message has no `strategy_id` column (M-88). Given, it also skips `engine.resume_due_enrollments`, which resumes every account's due paused enrollments; the beat does that within one sweep. Not given, the function is what it was: the beat's call is unchanged and tested.

### Connector tools

`run_outbound` and `run_outbound_in_workspace` call the same service through one helper (`app/mcp/tools/campaigns.py`, `run_pipeline_tool`): same rate-limit bucket, same 404 and 409, same result dict (the workspace tool adds `workspace_id`), one audit row per call (`mcp.<tool>`, outcome `started` / `in_flight` / `refused` / `nothing_happened` / `failed`). A rate-limited call writes no audit row.

**`run_outbound_in_workspace` now needs `leadpilot:write`.** It starts paid sourcing, enrols and dispatches. It was registered as a read tool, but it raised for every caller, so no working caller loses anything. This is a scope change under `API_CONTRACTS.md` section 7 and the DECISIONS CONN-WRITES row has not been updated: that is a founder record.

## What it does NOT do

- It does not send. It enqueues due messages; every gate in `send_message_impl` still decides (R-L1). No gate was changed.
- It does not enrol without a standing sequence, and it does not skip the standing sequence's stored lawful-basis confirmation or the launch gate.
- It does not extract search criteria with a model call. No criteria on record means `no_icp`.
- It does not wait for the new batch. Leads from this click's search are enrolled when the batch finalizes, not in this response.
- It does not start a second batch while one is in flight, whatever the click count.
- It does not change Autopilot. Autopilot still sources one batch per strategy (M-46).
- It does not add a beat entry. The daily job still runs on its own schedule.
- It does not resume paused enrollments. The beat does.

## Not changed, and worth knowing

- **A batch that stopped is reported by the click, not cleared by it.** The click names the action (`sourcing_action`); clearing is a separate route with a preview (`docs/features/stuck-lead-search.md`). Until someone clears it, it keeps blocking the button and the daily job. Nothing clears it on a timer.
- **The daily job does not look at Autopilot.** The button leaves an Autopilot strategy's sourcing to Autopilot; the daily job still starts its own batch for such a strategy, and Autopilot's advance still does not ask `batch_in_flight`. `app/services/autopilot.py` was not changed.
- **The daily job stops at the first batch it cannot publish.** That batch is marked `FAILED` and the exception propagates, so the task retries once after five minutes and the strategies after it wait for the retry.
- **A strategy with no criteria on record gets no leads from the daily job** until someone presses Find leads once (or Autopilot records criteria). It is logged and counted, not notified to the owner.
- **The row lock is held until the transaction ends.** A click that starts nothing keeps the strategy row locked until the request's next commit or its end.

## The web app

Tests: `frontend/src/tests/pipelineRunPanel.test.tsx`, `frontend/src/tests/pipelineRunAttention.test.tsx`,
`frontend/src/tests/campaignsPage.test.tsx`.

- **Pipeline page.** "Run Pipeline" (`frontend/src/app/(app)/pipeline/page.tsx`) calls the route once per
  strategy of the workspace in use, one after another, and shows `PipelineRunPanel`
  (`frontend/src/components/pipeline/PipelineRunPanel.tsx`): one row per strategy, kept on the page until
  dismissed, with a link to Needs approval. The row's text is the server's `summary`, or its refusal sentence.
- **Seven states, each in words** (`PIPELINE_RUN_STATE_LABEL` in `frontend/src/lib/api/pipelineRun.ts`):
  "Done", "Done, but no new lead search", "Done, with a failed step", "Nothing happened", "Refused",
  "Rate limited", "Failed".
- **"Done, but no new lead search"** (`no_search`) is the state for a run where something happened
  (`nothing_happened: false`, `ok: true`) while the lead search was refused or stopped: `sourcing` is
  neither `started` nor a healthy `in_flight` (`sourcingProblem`). The server's `sourcing_message` is shown on
  its own above the rest of the summary, and the row counts as needing attention (`needsAttention`). An
  `in_flight` batch with no `sourcing_stalled_since` is a clean "Done".
- **The lead-search sentence is shown once.** The server's `summary` repeats `sourcing_message`; the row
  shows the sentence in its own block and the summary without it (`textBesideSourcing`). The toast still
  carries the whole summary.
- **"Clear stuck search"** appears inside that block when the server sent `sourcing_action:
  "clear_stalled"` (`frontend/src/components/pipeline/ClearStalledSearch.tsx`): a preview first, then a
  confirmation, then a line saying to run the pipeline again. It never runs it.
- **Refusals are shown.** A 409, a 429 and a 404 each become a row (`rowFromError`) instead of being
  swallowed. An answer without `summary` / `nothing_happened` (an older server) is reported as "Failed",
  not as run.
- **Held first messages.** The page shows no separate counter for `messages_held_for_next_sweep`; the count
  reaches a person through the sentence the service appends to `summary`.
- **A run is a loop in the browser.** While it is going the page asks the browser to confirm before the tab
  is closed or reloaded, and the workspace switcher is locked (`frontend/src/lib/pipelineRunGuard.ts`).
  Leaving anyway cuts the loop short: the strategies not yet reached are not run.
- **Campaigns page.** The button on an active sequence card is now "Run pipeline now"
  (`frontend/src/app/(app)/campaigns/page.tsx`); it makes the same call for that one strategy and words the
  outcome with the same `PipelineRunOutcome`. It replaced "Send now", whose client function posted to
  `/strategies/{id}/outbound`, a path with no route (`docs/api/ROUTES.generated.md` lists only
  `/strategies/{strategy_id}/run-outbound`). The new button does not force a send.
- **"Run pipeline now" dialog** (`frontend/src/components/campaigns/RunPipelineModal.tsx`). The Campaigns
  page button opens a dialog first: the preview's "N verified lead(s) ready to contact", a "Verified leads
  first" checkbox (on by default), and a "New lead search" section shown disabled while the option is on
  and leads are waiting. Run posts `verified_leads_first` as chosen. A `skipped` search is not treated as a
  lead-search problem (`sourcingProblem`). The Pipeline page's button is unchanged and sends no body.

## Tests

`tests/test_pipeline_run.py`: one click starts one batch with the criteria on record; a second click, and every live stage, starts nothing; a `FAILED` batch does not block; plan room, spend cap and missing criteria are each refused with their reason and create nothing; the standing result is passed through, including a refusal; Autopilot off is `off` and on is `queued`; dispatch touches only this strategy's messages and leaves another account's message and paused enrollment alone; the beat's unscoped dispatch is unchanged; another account's strategy is 404; both 409s; the rate limit is per strategy; a failing step is reported by name and the rest still run.

Also in `tests/test_pipeline_run.py`: the route runs every step at the service's one clock; a failed publish is `error` / `publish_failed`, leaves the batch `FAILED` and does not block the next click; a stopped batch is reported with its action and left alone by the click; the strategy row is locked before the in-flight check and a batch that appears after it is not doubled; an enabled Autopilot is `refused` / `autopilot_sources`; every standing-enrolment reason has a sentence; held first messages are counted and explained; with verified leads first, waiting leads skip the search (and the standing sequence enrols them), none waiting searches, an unreachable lead does not count, no option is the old click, and the preview counts and 404s another account's strategy (`TestVerifiedLeadsFirst`).

`tests/test_auto_discovery_deadlock.py`: the daily batch carries the criteria and source on record; a strategy without criteria is skipped, logged and counted as `no_icp`; `start_discovery_batch` refuses empty criteria and a second batch; a batch that could not be published is `FAILED` and the next run starts one.

Every test in the two Run Pipeline files runs at a pinned clock (`NOW`), and each timestamp a test compares against is built from it. The one exception is the usage row of the spend-cap test, which must fall in the month the Spend Guard's own clock reads.

`tests/mcp/test_run_outbound_tools.py`: both tools return the service's result, write one audit row, dispatch only the caller's strategy, refuse another account's strategy, share the route's rate limit; the workspace tool needs the write scope.

The Autopilot tests run against `tests/conftest.py`'s stand-in for `enqueue_advance`, which applies the real rule (an enabled Autopilot row) and records instead of publishing.

`tests/test_stuck_lead_search.py`: the stalled sentence names the action and no longer sends the owner to an administrator; every sourcing reason has a sentence; clearing a stalled batch lets the next click and the daily job start one.
