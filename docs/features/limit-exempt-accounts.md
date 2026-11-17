# Limit-exempt accounts

**Setting** `LIMIT_EXEMPT_EMAILS` (env var, default empty) ·
**Code** `app/core/limit_exempt.py` ·
**Tests** `tests/test_limit_exempt.py` ·
**Decision** LIMIT-EXEMPT (`docs/program/DECISIONS.md`)

> **Status: proposed.** The decision row LIMIT-EXEMPT in `DECISIONS.md` is
> agent-drafted and waits for founder confirmation before this takes effect.

## What it does

Only a **verified** account (`email_verified = true`) is exempt. An unverified
account with the same address is not.

The operator names accounts, by email, that run without spend or quantity
limits. For an account on the list:

| Limit | Normal behaviour | Exempt account |
|---|---|---|
| Daily AI limit (plan, P0-5) | 429 `daily_ai_limit_reached`; model calls refused | none |
| Monthly spend cap (F07 Spend Guard) | forecast refusal, calls refused, batch stopped | none, whatever cap is stored for the account |
| Strategy budget (F-AI-01) and Quickstart run budget | run stops as `budget_exhausted` | not armed |
| Plan quantities: strategies, leads per strategy, site pages, sequence steps | 402 `plan_limit_exceeded` | unlimited (sequence steps still end at the API's own maximum of 20) |

Spend is still written to `api_usage` and `enrichment_attempts`, so the Usage
page and the admin cost reports show what the account costs.

## What it does not change

- Channels and features the plan does not include (402 as before).
- Request rate limits (`RATE_LIMIT_*`), `LEADS_MAX_PER_RUN`, the per-request
  strategy budget ceiling (`PIPELINE_MAX_USD_CEILING`, a 422 on the request).
- Daily send approval, deliverability limits, suppression, and every
  send-path compliance check.
- Any other account. The default (empty) exempts nobody.

## Operating it

1. Set `LIMIT_EXEMPT_EMAILS` to the account's login email on **both**
   `leadpilot-api` and `leadpilot-worker` (comma-separated for several).
2. Redeploy both services. The value is read at process start.
3. To restore the limits, remove the email and redeploy. Nothing is stored in
   the database, so there is nothing to undo.

## Effect on other gaps

- GAP-RT-09 (daily auto-discovery, `AUTO_DISCOVERY_LEADS_PER_RUN` leads per
  active strategy — see `app/workers/lead_tasks.py`, not restated here per
  M-64; reduced from 1000 to 50 under GAP-LV-07): for an
  exempt account, sourcing is **not** capped by Spend Guard or the daily AI
  limit. Its spend is bounded only by the provider accounts' limits.

## Risk the operator accepts

An exempt account has **no spending ceiling inside Vectorae**. A loop, a very
large import or daily auto-discovery (`AUTO_DISCOVERY_LEADS_PER_RUN` leads per
active strategy per day)
spends until the model or data provider's own account limit stops it. Set a
monthly limit in the Anthropic console and watch the Hunter and Apollo quotas
before adding an account.
