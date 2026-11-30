# dataset-lead-sourcing-mcp — MCP tool for dataset-sourced leads

**Status:** shipped 2026-11-30 | **Owner:** Rehan / Ahmad

## What it is

`source_dataset_leads` is an MCP connector write tool that starts a
lead-sourcing run from the shared business dataset, which costs no Apollo or
Hunter provider credits.

It is a thin wrapper over the same code path as the REST route
`POST /strategies/{id}/leads/source` with `source=dataset`, surfacing it to
the Claude connector so that Claude can source leads without the user opening
the web app.

## Why it was added

The MCP connector had `run_outbound`, which enqueues an Autopilot advance
(Apollo + Hunter sourcing). There was no tool that reached the shared dataset
path, so a user asking Claude to find leads from the dataset always failed or
was incorrectly served by `run_outbound` (which consumes provider credits).

## Behaviour

1. Verifies the caller owns the strategy (R-C4); answers 404 for another
   tenant's id.
2. Requires `strategy.status == VERIFIED`; raises a tool error otherwise.
3. Applies the standard rate-limit and daily-AI-cap pre-flight
   (`_metered_ai`), which mirrors the REST route's `enforce_rate_limit` check.
4. Checks the strategy has remaining lead room under its plan; raises a tool
   error if not.
5. Runs ICP extraction inside `metered()` so the model spend is recorded.
6. Calls `business_dataset.count(db, criteria)` to confirm at least one
   matching record exists; raises 409 `dataset_no_match` if none.
7. Calls `business_dataset.choose_source(db, criteria, "dataset")` to get the
   source-provider string.
8. Computes `requested = min(max_leads or platform_default, platform_max, room)`.
9. Calls `spend_guard_api.guard_enrichment_run(...)` for the F07 monthly
   forecast; wraps spend-cap refusals as tool errors.
10. Creates a `LeadBatch` row, commits, links the forecast, and enqueues the
    pipeline via `lead_tasks.start_lead_chain(str(batch.id))`.
11. Writes one `security_audit_events` row (`mcp.source_dataset_leads`,
    `outcome=sourcing_started`, `detail=batch_id=… requested=…`).
12. Returns `{summary, strategy_id, batch_id, requested_leads, source_provider}`.

Call `get_pipeline_status` to track progress; the batch moves through
`SOURCING → FINDING_EMAILS → VERIFYING → FINALIZED` asynchronously.

## Parameters

| Name | Required | Description |
|---|---|---|
| `strategy_id` | yes | Vectorae strategy UUID |
| `max_leads` | no | 1–500; capped at platform max and lead room; omit for platform default |

## Error codes

| Code | HTTP | When |
|---|---|---|
| `dataset_no_match` | 409 | No `business_records` row matches the strategy's ICP criteria |
| `forbidden` / `not_found` | 403 / 404 | Strategy not owned by the caller |
| `plan_limit_exceeded` | 402 | Lead room exhausted |
| `monthly_spend_cap_reached` | 429 | AI spend cap reached |
| `rate_limit_exceeded` | 429 | Per-user rate limit hit |

## Files touched (M-59 five-place rule)

1. `app/mcp/tools/campaigns.py` — tool implementation + `WRITE_TOOLS` frozenset
2. `tests/mcp/test_read_tools.py` — `WRITE_TOOLS` inventory set
3. `.claude/skills/leadpilot-outbound/references/tools.md` — skill reference
4. `plugins/leadpilot/skills/leadpilot-outbound/references/tools.md` — plugin copy
5. `app/mcp/server.py` — already pulls `campaigns.WRITE_TOOLS`; no change needed
6. `ERRORS.md` — `dataset_no_match` registered (R-C7)
7. `docs/features/dataset-lead-sourcing-mcp.md` — this spec (R-C6)
8. `tests/mcp/test_dataset_lead_sourcing.py` — success + audit + refusal tests (M-80, M-91)
