# Lead source choice — pick Apollo or the shared dataset per run

> **SUPERSEDED 2026-12-12 — do not build on this.** The `source` field this
> document describes was removed from the API, and sourcing has been
> dataset-only since 2026-12-07 (PR #399). There is no Apollo option and no
> fallback. See `docs/features/source-param-removal.md`. The text below
> records what was true when it was written.


## Why this exists

The sourcing API has always accepted a `source` field (`SourceLeadsRequest` in
`app/api/schemas.py`: `"provider"` | `"dataset"` | omitted). **The web app never
sent it.** `frontend/src/lib/api/outreach.ts` posted only `{ max_leads }`, so
every batch fell through to `business_dataset.choose_source` with nothing
requested, and that function resolves an omitted source against
`DEFAULT_LEAD_SOURCE`, which ships as `"dataset"` (`app/config.py`
`default_lead_source`).

The consequence: whenever the shared business dataset held **one** row matching
the strategy's ICP, the batch used the dataset. Apollo ran only as the
empty-match fallback. A user could not ask for Apollo at all from the UI — not
by configuration, but because the field was never on the wire.

Observed effect on a live account: 542 leads across one strategy, all
`source: "bulk_import"` or `"dataset"`, none `"apollo"`. The dataset rows
carried company names with no contacts, so they enriched to nothing and ended
`dropped`.

## What changed

Frontend only. No API, schema, migration or route change — the server contract
was already correct.

| File | Change |
|---|---|
| `frontend/src/lib/leadOutreach.ts` | New `LeadSourceChoice` type, `LEAD_SOURCE_OPTIONS`, and `wireSource()` — the pure rule mapping a UI choice to the wire value. |
| `frontend/src/lib/api/outreach.ts` | `sourceLeads(strategyId, maxLeads, source?)`. The `source` key is added to the body **only** when a source is given. |
| `frontend/src/components/strategy/OutreachPanel.tsx` | A "Where to look" `NativeSelect` above the start button, wired into the sourcing mutation. |

## The three choices

| Label | Wire value | Behaviour |
|---|---|---|
| Apollo - live search (uses paid credits) | `source: "provider"` | The configured `LEAD_SOURCE_PROVIDER` (Apollo). Leads land with `source="apollo"`. **Screen default.** |
| Shared business dataset (no provider credits) | `source: "dataset"` | Filters the admin-imported dataset. Refused with `409 DATASET_NO_MATCH` when nothing matches. |
| Automatic - let the server decide | key omitted | Exactly the pre-change behaviour: `DEFAULT_LEAD_SOURCE`, dataset falling back to the provider on an empty match. |

## Why Apollo is the default

`DEFAULT_LEAD_SOURCE` is `"dataset"` server-side, and that default is what made
Apollo unreachable. Defaulting the control to Apollo makes the common intent —
"find me new people" — the one-click path, and makes the alternative explicit
rather than invisible. `"Automatic"` is kept so the server-side default stays
reachable without a code change, and so this control cannot silently diverge
from `DEFAULT_LEAD_SOURCE` for deployments that set it deliberately.

This replaces the need to set `DEFAULT_LEAD_SOURCE=provider` as an env var to
get Apollo sourcing.

## Costs and gates (unchanged by this feature)

Choosing Apollo spends real money, so every existing gate still applies and
none is bypassed:

- `enforce_rate_limit(..., "leads_source", ...)` on the route.
- The verification gate: a strategy that has not passed all 10 passes is
  refused with 409.
- `max_leads_per_strategy` (plan) → 402, and `LEADS_MAX_PER_RUN` (200) caps a
  single run.
- `spend_guard.guard_enrichment_run` forecasts the run against the **account
  monthly cap** and refuses with 429 *before* the batch row is created. Note
  this is the monthly cap, not the strategy's research `budget_usd`.
- Suppression, Guardrails exclusions and per-strategy dedupe all run per lead
  in `app/workers/lead_tasks.py` regardless of source.

## Verifying it works

After sourcing with Apollo selected:

1. The batch's `source_provider` is `"apollo"`.
2. New leads carry `source: "apollo"` (set in `app/integrations/apollo.py`).
3. Leads progress `sourced → enriched → email_found → verified` rather than
   landing `dropped` with `dropped_reason: "no_email_found"`.

A worker must be awake for any of this: the sourcing chain is Celery work, and
a sleeping worker queues the batch silently (MEMORY.md M-23). Check
`GET /health` reports `celery: ok` first.

## Tests

`frontend/src/tests/leadOutreach.test.ts`:

- omitting the source puts **no** `source` key on the wire (the server default
  must still decide);
- `"provider"` and `"dataset"` are posted verbatim;
- `wireSource("auto")` is `undefined`;
- `LEAD_SOURCE_OPTIONS` offers exactly the values the API accepts, Apollo first.
