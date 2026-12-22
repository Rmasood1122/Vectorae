# Unsubscribed status, unsubscribe count and nine delivery metrics

Status: built on branch `claude/analytics-unsubscribed-status`, not merged, not
deployed. Owner: founders.

## Why

Vectorae could not say how many recipients had asked not to be emailed again:
the unsubscribe event was recorded (`OutcomeEvent.UNSUBSCRIBED`) but no lead
carried that fact, no sequence stopped for it, and the Analytics page did not
count it. Nine delivery and engagement numbers that an operator needs to judge
a campaign were also missing from the page.

## What changes

1. **Lead status `unsubscribed`** (`app/db/models.py`, `LeadStatus`). VARCHAR
   backed, so no migration.
   - Reachable from every live status: sourced, enriched, email found,
     verified, flagged, contacted, replied (`app/services/lead_status.py`,
     `ALLOWED_TRANSITIONS`).
   - Terminal. `ALLOWED_TRANSITIONS[UNSUBSCRIBED]` is empty, so a move out
     is refused.
   - Stops every sequence the lead is in. It joins `STOPPING_STATUSES`
     (`app/services/sequence_engine.py`), not `CLOSED_STATUSES`, so the CRM
     terminal set that `tests/test_closed_lead_guard.py` pins is unchanged.
   - Stop reason `unsubscribed_status`, categorised as the existing
     `unsubscribed` category in `sequence_completion._PREFIXES`.
2. **Unsubscribed count** in `totals.unsubscribed` for the window, from
   `OutcomeEvent.UNSUBSCRIBED` outcomes. WhatsApp STOP (`OPTED_OUT`) is not
   counted here.
3. **Nine metrics** in `metrics`, computed by `analytics_overview._metrics`:

   | Key | Meaning |
   |---|---|
   | `unsubscribe_rate` | unsubscribes ÷ messages sent in the window |
   | `bounced` | messages bounced in the window |
   | `bounce_rate` | bounced ÷ messages sent in the window |
   | `delivery_rejected` | messages refused by the receiving side for our sender standing (`REJECTED_DOWNSTREAM`) |
   | `clicked` | tracked-link clicks in the window |
   | `click_rate` | clicks ÷ messages sent in the window |
   | `overdue_scheduled` | scheduled messages past their send time and still unsent (stock, now) |
   | `awaiting_review` | messages held for a person to approve (stock, now) |
   | `dropped_leads` | leads removed from the pipeline (stock, now) |

   A rate with nothing sent in the window is `null`, shown as a dash, never 0%.

## Ownership and cost

Every count joins through `Lead` → `Strategy` → `Product` and filters on the
owner, as the rest of the module does (R-C4). The two statements are
conditional sums: one over outcomes, one over messages. The statement-count
ceiling (`OVERVIEW_STATEMENT_CEILING`) is unchanged.

## Frontend

- `OverviewTotals.unsubscribed` and `OverviewMetrics` in
  `frontend/src/lib/api/analyticsOverview.ts`.
- An "Unsubscribed" tile in the KPI row (`KpiTiles.tsx`).
- A "Delivery and engagement" panel (`DeliveryMetrics.tsx`) under the tiles.
- The lead status is added to every exhaustive `Record<LeadStatus, ...>` map
  (`plainWords.ts`, `FunnelView.tsx`, `leads.ts`), so the type-check fails if a
  future status is added without one.

## Not done (reported, not fixed)

- **Kanban column.** The pipeline board has no column for `unsubscribed`. A
  lead reaches it through the status move or an API call, and cannot be seen
  there until the board is extended.
- **Automatic status on an unsubscribe.** Nothing sets `unsubscribed` when a
  recipient clicks the link or replies to unsubscribe. The `UNSUBSCRIBED`
  outcome is recorded by the existing path; wiring the lead status to it
  touches the send-path compliance flow (R-L1, R-L2) and is a separate change.
- **Legal review.** Whether a stopped lead must also be suppressed across
  other strategies is a question for the founders and a lawyer.

## Tests

- `tests/test_analytics_unsubscribed_metrics.py` pins hand-counted rows, a
  second account beside the first in every count (R-C4), the window edge, the
  empty account's `null` rates and the transition and stop rules.
- `tests/test_analytics_overview.py`: two exact `totals` assertions gained
  `unsubscribed`, the requirement this change names (M-62).
- `frontend/src/tests/crm-grid-state.test.ts`: the legal-move list for a
  verified lead gained `unsubscribed`, named in the test (M-62).
- `frontend/src/tests/deliveryMetrics.test.tsx`: rate formatting and the panel.
