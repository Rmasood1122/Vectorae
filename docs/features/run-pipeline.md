# Run Pipeline: one click, one strategy, the truth about what happened

**Route** `POST /strategies/{strategy_id}/run-outbound` (the Pipeline page's "Run Pipeline" button) · **Connector tools** `run_outbound`, `run_outbound_in_workspace` · **Service** `app/services/pipeline_run.py` (`run`, `refusal`, `known_icp`, `rate_identity`) · **Workers** `app/workers/lead_tasks.py` (`batch_in_flight`, `start_discovery_batch`), `app/workers/outreach_tasks.py` (`dispatch_due_messages_impl(strategy_id=...)`, `_strategy_scope`) · **Tests** `tests/test_pipeline_run.py`, `tests/mcp/test_run_outbound_tools.py` · **Rules** R-C4, R-C6, R-C7, R-L1, R-L6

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

1. **Sourcing.** If no lead batch of the strategy is in flight, start one. It is the daily job's batch: the same function (`lead_tasks.start_discovery_batch`), the same size (`AUTO_DISCOVERY_LEADS_PER_RUN`) and the same in-flight rule (`lead_tasks.batch_in_flight`: any stage other than `FINALIZED` or `FAILED`). The daily job was changed to call those two functions instead of holding the code inline; what it does is unchanged.
2. **Enrolment.** If the strategy has a standing sequence (`docs/features/standing-sequence.md`), call `standing_enrollment.enroll_new_leads`. Its dict is returned unchanged under `enrollment`.
3. **Autopilot.** The same `enqueue_advance` call as before. Its real return value is reported.
4. **Dispatch.** Enqueue this strategy's due `scheduled` messages, and no other strategy's.

Leads found by step 1 are not ready when the request returns. The chain runs on the worker and takes minutes; when it finalizes, the standing sequence enrols the new verified leads by itself (`_enroll_standing`). Step 2 of this click enrols what earlier batches verified. A lead is therefore usually enrolled by the batch's own finalize, and the next morning's click picks up anyone that run held back.

### Sourcing is refused, not silent

| `sourcing` | `sourcing_reason` | When |
|---|---|---|
| `started` | `null` | A batch was created and its chain published. `sourcing_batch_id`, `sourcing_requested_leads`. |
| `in_flight` | `batch_in_flight` | A batch of this strategy is still running. `sourcing_batch_id` is that batch. Nothing is started: a second batch pays the providers twice (M-46). |
| `refused` | `plan_lead_room` | `lead_tasks.strategy_lead_room` is 0: the plan's `max_leads_per_strategy` is reached. |
| `refused` | `no_icp` | No lead-search criteria are on record for the strategy. |
| `refused` | `monthly_spend_cap_reached` | The F07 forecast for the batch does not fit the account's monthly cap (`spend_guard_api.guard_enrichment_run`, the check the Find-leads button and Autopilot use). The refused forecast is stored, as it is for them. |
| `refused` | `owner_not_found` | The strategy's product has no owner row. |
| `error` | `error` | The step raised. See "A failing step". |

`sourcing_message` carries the sentence a person can read.

### Where the search criteria come from

`pipeline_run.known_icp` makes no model call. It returns Autopilot's cached criteria (`autopilot_launches.icp_json`, which the `update_icp` tool edits) when there are any, otherwise the criteria of the strategy's most recent batch that carries some. The source (`dataset` or the provider) is chosen from those criteria by `business_dataset.choose_source`, as Find leads does.

With no criteria on record the answer is `refused` / `no_icp`. **This is where the button differs from the daily job on purpose.** The daily job creates its batch with no criteria and the configured provider, and `source_leads_impl` then searches with `{}`: an unfiltered provider search. That was already true and is not changed here (see "Not changed"). A click must not start an unfiltered search whose leads the standing sequence would then enrol and write to, so it reuses the criteria a person or the research already produced, and refuses when there are none. Pressing **Find leads** once puts criteria on record.

### Checks that are stricter than the daily job's

The daily job checks nothing before it creates a batch; the plan's lead room and the monthly spend cap are enforced inside the chain (`source_leads_impl` per lead, `spend_guard.batch_scope` per provider call). Those still apply to a batch started here. The click adds two checks before a batch exists, so a refusal is said out loud instead of appearing as a batch that silently adds nothing:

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
  "standing_sequence": true,
  "enrollment": {"sequence_id": "…", "enrolled": 12, "held_back": 0, "reason": null},
  "autopilot": "off",
  "advance_queued": false,
  "messages_dispatched_now": 3,
  "errors": []
}
```

- `enrollment` is `null` when the strategy has no standing sequence (`standing_sequence: false`); the summary says so.
- `autopilot` is `queued`, `off` or `error`. `advance_queued` is kept for the existing web client and is now the real value.
- `messages_dispatched_now` counts messages handed to the send task for this strategy. Each still passes every send-time check, daily send approval included, so "dispatched" is not "sent".
- `nothing_happened` is `true` when no batch was started, nobody was enrolled, Autopilot was not queued and no message was dispatched. `nothing_happened_reason` joins the sourcing sentence and the enrolment sentence. An in-flight batch with nothing else to do is reported as nothing happened, with that reason.
- `ok` is `false` only when a step raised.

### A failing step

Each step runs on its own. A step that raises is logged with its traceback, the session is rolled back, the step's name is appended to `errors`, and the later steps still run: a batch that was started must not be hidden behind a 500 from the dispatch. Exception text never reaches the response. A `ComplianceError` is not caught (R-L6).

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

- **The daily job still sources with no criteria.** `auto_discover_leads_impl` creates its batch without `icp_criteria_json` and with `settings.lead_source_provider`, so its search is unfiltered and never uses the shared dataset. With a standing sequence, those leads are enrolled when the batch finalizes. Reported, not fixed here (R-C1).
- **A batch whose chain could not be published stays in flight.** `start_discovery_batch` commits the batch and then publishes. If publishing raises, the batch is left at `SOURCING` with no chain; it blocks the daily job and this button until something moves it. The click reports `sourcing: "error"`. The daily job had the same order before the extraction.
- **Two clicks at the same instant can both pass the in-flight check.** The check and the insert are not one statement. The per-strategy rate limit narrows this; it does not close it, and it does not cover a click racing the daily job.
- **The web client still has to show the result.** `frontend/src/app/(app)/pipeline/page.tsx` adds up `messages_dispatched_now` and swallows every non-2xx answer, so the per-strategy `summary` and the 409 / 429 are not shown to anyone yet.

## Tests

`tests/test_pipeline_run.py`: one click starts one batch with the criteria on record; a second click, and every live stage, starts nothing; a `FAILED` batch does not block; plan room, spend cap and missing criteria are each refused with their reason and create nothing; the standing result is passed through, including a refusal; Autopilot off is `off` and on is `queued`; dispatch touches only this strategy's messages and leaves another account's message and paused enrollment alone; the beat's unscoped dispatch is unchanged; another account's strategy is 404; both 409s; the rate limit is per strategy; a failing step is reported by name and the rest still run.

`tests/mcp/test_run_outbound_tools.py`: both tools return the service's result, write one audit row, dispatch only the caller's strategy, refuse another account's strategy, share the route's rate limit; the workspace tool needs the write scope.

The Autopilot tests run against `tests/conftest.py`'s stand-in for `enqueue_advance`, which applies the real rule (an enabled Autopilot row) and records instead of publishing.
