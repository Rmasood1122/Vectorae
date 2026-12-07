# Strategy Automation: ICP & Monthly Target Configuration

**Status** SHIPPED · **Route** `GET/PATCH /strategies/{id}/icp`, `GET/PUT/DELETE /strategies/{id}/lead-target` · **Components** `frontend/src/components/strategy/IcpSettings.tsx`, `LeadTargetSettings.tsx`, `RunPipelineButton.tsx` · **Integration** `frontend/src/app/(app)/strategies/detail/page.tsx` · **Services** `app/services/lead_target.py`, `app/mcp/tools/campaigns.py` (update_icp) · **Tests** `tests/test_strategy_icp.py`, `tests/test_lead_target.py` · **Rules** R-C4, R-C6

## The requirement

After a strategy reaches `verified` status, a user should not need to touch anything else. Set search criteria once, set a monthly target, and the system finds new leads every day spread across the month, enrolls them into sequences, and sends emails. No manual "Find leads" clicks.

## What the UI provides

### 1. ICP Settings Card

Displays and edits Ideal Customer Profile (Ideal Customer Profile) search criteria:

- **Industries**: Multi-select from HVAC, Plumbing, Electrical, Fire Protection, Roofing, etc.
- **Locations**: Multi-select US states and countries
- **Company Sizes**: Multi-select from 1-10, 11-50, 51-200, 201-500, 501-1000, 1000+
- **Keywords** (optional): Comma-separated search terms

**View mode**: Shows selected criteria as badges. Button to edit.

**Edit mode**: Checkboxes for each option. Keywords as textarea. Save/Cancel buttons.

**Requirement**: AutopilotLaunch must exist (requires `run-outbound` to be called once). Frontend requests will show "Set search criteria first" error if Autopilot is not launched yet.

### 2. Monthly Lead Target Card

Displays and sets monthly lead sourcing target:

- **Slider**: 1 to `plan.max_leads_per_strategy`
- **Input field**: Direct number entry with validation
- **Info**: Shows current target, days left in month, quota per day, etc.

**View mode**: Shows `{target} leads/month` with sourcing pace. Button to change or set.

**Edit mode**: Slider + input field. Save/Clear buttons. Live validation on max.

**Server validation**:
- Returns 422 `lead_target_invalid` if < 1
- Returns 422 `lead_target_above_plan` if > plan limit
- Frontend shows appropriate error message in toast

### 3. Run Pipeline Button

Calls `POST /strategies/{id}/run-outbound` to start the pipeline once:

- **Disabled** until ICP criteria are set
- **Calls** `run_outbound` with `verified_leads_first=True`
- **Shows** toast with sourcing status (started, in-flight, refused reasons, etc.)
- **Tooltip** when disabled: "Set search criteria first"

## Data flow

### Setting ICP criteria

1. User checks/unchecks industries, locations, company sizes, keywords
2. Clicks Save
3. Frontend calls `PATCH /strategies/{id}/icp` with the criteria
4. Backend updates `AutopilotLaunch.icp_json` (requires WRITE scope)
5. Query cache invalidates; view mode shows new criteria

**Errors**:
- 404: Autopilot not launched (not PENDING anymore; impossible)
- 422 validation: Never (the form only sends valid data)

### Setting monthly lead target

1. User enters or slides to a target number
2. Clicks "Set Target"
3. Frontend calls `PUT /strategies/{id}/lead-target` with the target
4. Backend stores it on the strategy; daily sourcing now paces toward it
5. Query cache invalidates; view mode shows new target

**Errors**:
- 404: Strategy not found or not yours
- 422 `lead_target_invalid`: Target < 1 (frontend validates, button disabled)
- 422 `lead_target_above_plan`: Target > plan limit (frontend shows specific error)

### Running the pipeline

1. User clicks "Run Pipeline"
2. Frontend calls `POST /strategies/{id}/run-outbound`
3. Backend:
   - Fetches latest ICP criteria from `known_icp` (steps through Autopilot, batches, stored)
   - Refuses if no criteria found (returned as `sourcing_refused` / `no_icp`)
   - Starts a lead batch with `AUTO_DISCOVERY_LEADS_PER_RUN` size
   - Dispatches due messages for this strategy only (not cross-tenant)
4. Response includes `sourcing` status (started/in_flight/refused) and message
5. Frontend shows result toast and invalidates lead-target query

## Visibility & prerequisites

**Shown** when:
- Strategy status is `verified` or `executing`
- Wrapped in a "Pipeline Automation" card below AutopilotCard
- Always after AutopilotCard, before OutreachPanel

**Hidden** when:
- Strategy status is not `verified` or `executing` (pending, researching, verifying, etc.)
- Failed or needs_human_review (Automation unavailable; fix the strategy first)

**Requirement**: Autopilot must be launched at least once (creates AutopilotLaunch row). If not, the ICP editor will show "Set search criteria first" error when user tries to view.

## Edge cases & error messages

| Scenario | Message | Action |
|---|---|---|
| No ICP criteria set, click "Run Pipeline" | Button disabled; tooltip "Set search criteria first" | Set at least one industry or location |
| ICP is dataset-only (no keywords/titles), click "Run Pipeline" | `sourcing_message`: "No search criteria for the dataset. Use the provider instead." | The dataset cannot filter on only company size; provider will source instead |
| Monthly target set to 0 | Button disabled; "Target must be 1 or higher" | Set target > 0 |
| Monthly target > plan limit | 422 `lead_target_above_plan` from server; toast shows "Target exceeds plan limit of X leads" | Lower the target |
| Autop ilot batch still running | `sourcing` = `in_flight`; message shows batch ID and progress | Wait for batch to finish; next Run Pipeline will source a new one |
| Plan's monthly spend cap reached | `sourcing` = `refused`; `sourcing_reason` = `monthly_spend_cap_reached` | Upgrade plan or raise cap in account settings |

## Testing

### Unit tests

- `tests/test_strategy_icp.py`: update_icp tool, criteria merging, validation
- `tests/test_lead_target.py`: set/clear/describe target, validation, pacing math

### Integration tests

- Full flow: set ICP, set target, click Run Pipeline, verify batch created
- Cross-plan: Free (100 leads), Starter (500), Growth (2500) all respect limits
- Error paths: No Autopilot, bad criteria, over-quota, in-flight batch

### Manual/e2e

- Create strategy, verify it, set ICP + target, Run Pipeline, check leads sourced
- Edit ICP mid-month; verify next run uses new criteria
- Clear target; verify sourcing stops unless you click Run Pipeline again
- Autopilot-on strategies: Run Pipeline refuses with "autopilot_sources" reason

## Notes

- ICP criteria are **shared** between Autopilot (if on) and manual Run Pipeline. Update ICP, both use the new criteria.
- Monthly target affects **only** the daily auto-sourcing; manual Run Pipeline is unaffected by the pacing (runs once, sources one batch).
- Server-side, criteria live in `AutopilotLaunch.icp_json` (requires Autopilot to be launched). The UI cannot create this row; it fails gracefully with a 404 that the detail page reads as "Set search criteria first".
- Lead target is stored on `Strategy.monthly_lead_target`; independent of Autopilot.
- Both are owned-filtered (R-C4) by the strategy's owner on read and write.
