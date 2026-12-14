# Run Pipeline asks which strategy, on every button (run-pipeline-v2 P1)

Status: built on branch `claude/rpv2-p1b`, not merged, not deployed. Web only; no backend,
schema, route or dependency change.

## Requirement (the owner's words, verbatim)

> "I want this workflow in every Run Pipeline Button: when I click on Run Pipeline ask to
> select a strategy"

P1.1 and P1.2 put a chooser in front of the Pipeline page's button and removed its fan-out
over every strategy. This document covers P1.3 (every other button) and P1.4 (what is
deliberately not a button).

## Behaviour

1. A click on any Run Pipeline button opens the strategy chooser and makes **no** write
   request.
2. The chooser lists every strategy of the account, all pages (M-97), and offers only those
   the action can be taken for; an unrunnable row shows the server's own `status` and
   `campaign_state` values.
3. A button that already belongs to one strategy opens the chooser with that strategy listed
   first and marked "This campaign" (`aria-current="true"`). It is **marked, not chosen**:
   the person still presses its button, or picks a different one.
4. The strategy confirmed is the one acted on, exactly once, never retried. If it is not the
   strategy the surface belongs to, the result names it.
5. Cancel, or closing the chooser, does nothing.

## Inventory of surfaces (searched 2026-12-13)

Searched `frontend/src` for `run-outbound`, `runPipeline`, `runOutbound`, `Run pipeline`,
`Run Pipeline`, `auto-run`, `sourceLeads(`.

| Surface | Where | What it posts | Now |
|---|---|---|---|
| Pipeline page, "Run Pipeline" | `frontend/src/app/(app)/pipeline/page.tsx` (useRunPipeline) | `POST /strategies/{id}/run-outbound` | Asked since P1.1; moved onto the shared hook, nothing preselected |
| Strategy page header, "Run Pipeline" | `frontend/src/components/strategy/RunPipelineButton.tsx` (RunPipelineButton) | `POST /strategies/{id}/run-outbound`, `verified_leads_first: true` | Asks; own strategy preselected |
| Strategy page card "1. Run Pipeline" | `frontend/src/components/strategy/OutreachPanel.tsx` (OutreachPanel) | `POST /strategies/{id}/leads/source`, `max_leads: 200` — a lead search, not `run-outbound` | Asks; own strategy preselected; what it posts is unchanged |
| Campaigns page, "Run pipeline now" on a sequence card | `frontend/src/components/campaigns/SequenceCard.tsx` (SequenceCard), wired in `frontend/src/app/(app)/campaigns/page.tsx` (SequencesPanel) | `POST /strategies/{id}/run-outbound` with the options below | Asks; the card's strategy preselected; then the options dialog |
| "Run pipeline now" options dialog, "Run" | `frontend/src/components/campaigns/RunPipelineModal.tsx` (RunPipelineModal) | nothing itself; hands the options back | Opens only after the chooser, for the strategy confirmed there |
| Run Pipeline results panel | `frontend/src/components/pipeline/PipelineRunPanel.tsx` (PipelineRunPanel) | nothing | Not a button; left alone |
| Dashboard, Quickstart, Autopilot card | `frontend/src/app/(app)/quickstart/page.tsx`, `frontend/src/components/strategy/AutopilotCard.tsx` | their own routes, not a pipeline run | No Run Pipeline button; left alone |

There is no other caller: `frontend/src/tests/pipelineRunStrategyChoice.test.tsx` fails if a new file builds
the `run-outbound` POST, calls `runPipeline` directly, or carries a button labelled Run
Pipeline without the shared hook.

### Not buttons, left alone on purpose (P1.4)

- **The daily clock.** `app/workers/pipeline_schedule_tasks.py` (scheduled_pipeline_sweep) runs
  the pipeline for each strategy whose owner set a time on that strategy
  (`docs/features/auto-run-schedule.md`). The strategy was chosen when the schedule was set;
  there is no click to ask at, and no web screen for it exists.
- **The connector tools.** `app/mcp/tools/campaigns.py` (run_outbound) and
  `app/mcp/tools/workspace_operations.py` (run_outbound_in_workspace) both take a required
  `strategy_id`, so a tool call cannot run without naming one. Neither signature is changed;
  `tests/mcp/test_read_tools.py` passes unchanged (40 passed, 2026-12-13).
- **The daily sourcing job** (`leadpilot.leads.auto_discover`, GAP-RT-09) is a job, not a
  button.

## How it is built

- `frontend/src/components/strategy/useStrategyChoice.tsx` (useStrategyChoice) — the one hook
  every surface uses: `ask()` only opens the chooser; `onChosen(strategy)` is the single path
  from a click to an action.
- `frontend/src/components/strategy/StrategyPicker.tsx` (StrategyPicker) — gains
  `preselectedId` and `requirement` (StrategyRequirement). The default requirement is the
  pipeline run's (verified, active campaign). The lead-search card passes its own
  (verified only), because that card is rendered for a verified strategy whatever its
  campaign state and a lead search never needed an active campaign.
- `frontend/src/lib/api/pipelineRun.ts` (runChosenStrategy) — the one way a surface starts a
  run: takes the strategy object the chooser returned, refuses a missing id before any
  request, makes one call, and returns a row for success, refusal, rate limit or failure.
- `frontend/src/lib/api/strategies.ts` — its second `runPipeline` copy is removed; the web app
  has one `run-outbound` client.

Toasts: no new toast system (M-98). The strategy-page surfaces keep sonner, the Campaigns and
Pipeline pages keep `useToast`.

## Behaviour changes to existing screens

- Campaigns, sequence card: two steps where there was one (strategy, then options).
- Campaigns: a strategy the server lists as paused or unverified can no longer be posted from
  this button; before, the click posted and showed the server's 409. The chooser shows the
  listed values and disables the row. A 409 is still shown as a refusal when the list was
  stale.
- Strategy page header button: its toast is now the row wording the Pipeline page uses
  (`rowFromResult` / `rowFromError`) instead of its own three branches.

## Tests

`frontend/src/tests/runPipelineEverySurface.test.tsx`,
`frontend/src/tests/pipelineRunStrategyChoice.test.tsx`,
`frontend/src/tests/campaignsPage.test.tsx`, `frontend/src/tests/strategyPicker.test.tsx`.
Run guarded, because vitest exits 0 for a missing file when a sibling filter matches:

```bash
cd frontend && test -f src/tests/runPipelineEverySurface.test.tsx && npx vitest run \
  src/tests/runPipelineEverySurface.test.tsx src/tests/pipelineRunStrategyChoice.test.tsx \
  src/tests/campaignsPage.test.tsx src/tests/strategyPicker.test.tsx
```

## Limitations

- On the Campaigns page a result for a strategy other than the tab's own is reported by toast
  only; no result row is shown for it, on this tab or on its own.
- The strategy-page header button is enabled by its own strategy's search criteria; a
  different strategy chosen in the chooser is not pre-checked for criteria — the server
  decides and its sentence is shown.
- The lead-search card's progress line follows the page's strategy only.
- The structural test reads source text; a button built from a computed label would escape
  its label check (the `run-outbound` and `runPipeline(` checks would still catch a run).
- Not checked in a browser; jsdom only.
