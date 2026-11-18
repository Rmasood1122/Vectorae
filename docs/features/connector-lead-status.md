# Connector tool: set_lead_status

**Tool** `set_lead_status` (MCP, `leadpilot:write`) ·
**Service** `app/services/lead_status.py` ·
**Tool code** `app/mcp/tools/sequence_ops.py` ·
**Tests** `tests/test_lead_status_service.py` (service) + `tests/mcp/test_write_tools.py` (tool) ·
**Gap** GAP-LV-04 · **Rules** CONN-SERVICES (M-5), CONN-AUDIT, R-C4

## Why it exists

GAP-LV-04: domain matching accepted `jandmelectrical.co.uk` for a
Dallas-county contractor and minted an email on it. The lead sat at
`email_found`, outside the strategy's documented US-only scope, and the
connector had no way to retire it. The only lead-level write tool was
`unenroll_lead`, which returned `{stopped: 0}` — correct, because the lead had
never been enrolled, and useless, because the lead stayed enrollable. The
only remaining lever was `pause_campaign`, which stops **all** sending for the
strategy. Containing one bad lead by halting the whole campaign is not a
control, it is a blackout.

## What it does

Moves one lead to a new status under the same transition table the web app
enforces, and runs the one rule every status writer must:
`sequence_engine.stop_for_status` in the same transaction.

| Target | Effect |
|---|---|
| `dropped` | stops every live enrollment, cancels its pending messages, and the send path then refuses the lead (`STOPPING_STATUSES`) |
| same as current | no-op, returns `moved: false`, **not** an error — callers retry |
| anything not in the table for the current status | refused, audited as `refused`, nothing changes |

Allowed moves are unchanged from what the kanban and the CRM grid already
offered: `sourced`/`enriched`/`email_found` → `dropped`; `verified` ↔
`flagged` → `dropped`; and the post-meeting stages. The backend stays
authoritative: a move the UI should not have offered is still refused here.

## Why the table moved into a service

`ALLOWED_TRANSITIONS` lived in `app/api/ui_support.py` as a private
`_ALLOWED_TRANSITIONS`, and `app/api/crm.py` imported that private name out of
another **router** so its two endpoints could not diverge from it. Three
callers already shared router-private state and the connector would have been
a fourth. CONN-SERVICES (M-5) requires router-only logic to move into a
service before the connector exposes it, so the table and the move now live in
`app/services/lead_status.py` and the route calls in. `ui_support` keeps a
module-level alias so `crm.py`'s existing import still resolves; re-pointing
those two call sites is a separate change (R-C1).

## Security and audit

- **Tenant isolation (R-C4):** `crm_service.owned_lead` resolves the lead
  against the calling token's user before any mutation; another tenant's id is
  a 404.
- **Scope:** `leadpilot:write`. Annotated `destructive`, `idempotent`.
- **Audit (CONN-AUDIT):** every call writes `mcp.set_lead_status` to
  `security_audit_events` with the previous and target status, including
  refusals, so a declined move is visible rather than silent. The caller's
  `reason` is recorded **here and only here**.
- **Stop reason (#270 review, Major 1):** what lands on the stopped
  enrollments is derived from the target status —
  `f"{sequence_engine.status_stop_reason(target)}_mcp"` — never the caller's
  text. `sequence_completion.categorize()` reports anything outside its
  vocabulary as an **unauthorised drop**, so passing `"mcp_set_lead_status"`
  (the original default) or model free text through to `stop_for_status`
  made a deliberate connector removal categorise as `other` while the
  identical kanban move categorised as `lead_removed` — the two surfaces
  disagreeing, which is the one thing this shared service exists to prevent.
  `categorize()` matches on prefix, so the `_mcp` suffix still records the
  channel. It also keeps model free text, which can carry lead PII, out of a
  column that completion reports read.

## Deliberately not included

- **No HTTP route.** The service is reachable from the connector and from the
  existing `PATCH /leads/{lead_id}`; adding a third surface nobody asked for
  would be scope creep (R-C1). The web app already has its own route.
- **No CRM mirror.** Both routers enqueue `crm_tasks.enqueue_push` themselves
  after committing; the connector does not, so a move made through the tool
  reaches a connected CRM on the next 15-minute sweep rather than
  immediately. Pulling that into the service would make it depend on the
  worker layer.
- **No bulk form.** `POST /crm/leads/bulk` exists for the UI. A connector
  bulk-drop is a bigger blast radius than GAP-LV-04 needs.

## Known gap this surfaced (not fixed here)

`LeadStatus.PROPOSAL_SENT` has **no entry** in the transition table. Because
the lookup is `.get(current, set())`, a lead in `proposal_sent` cannot be
moved anywhere at all — not to `dropped`, not to `closed_won` — by the
kanban, the CRM grid or this tool. It sits between `meeting_booked` and
`opportunity` in the enum but no transition names it, so it reads as an
oversight rather than a decision. Deciding what `proposal_sent` may become is
a product rule, not a refactor, so it is reported rather than invented
(R-C1). `tests/test_lead_status_service.py` pins the gap exactly in both
directions: it fails if a new status is added without transitions, and it
fails once `proposal_sent` is given some.

## Why sequence status is NOT the tool here

The obvious reading of GAP-LV-06 (three `active` duplicate "Outreach"
sequences) is "add a tool to pause a sequence". Measured against the code,
that would have been a control that controls nothing:

- Nothing on the send dispatch path reads `sequence.status`. The only
  non-bookkeeping read is `app/services/send_time.py:818`, which decides
  send-time *placement*.
- `sequence_engine.enroll_leads` never checks it either, so a `draft` or
  `paused` sequence still enrolls.
- `app/services/autopilot.py:1083-1084` **writes** `ACTIVE` after enrolling,
  i.e. status is an output of enrollment, not a gate on it.

What does gate sending is `Strategy.campaign_state`, checked at five points in
`app/workers/outreach_tasks.py` (141, 223, 2233, 2291, 2403). That is why
GAP-LV-06 is currently held by `pause_campaign` and why a `pause_sequence`
tool was not built. Filed separately: a status field that reads like a send
control but is not one.
