# Connector lead-recovery tools

`resume_lead_verification` and `rescore_leads_fpta` on the MCP connector.

## What they do

| Tool | Wraps | Effect |
|---|---|---|
| `resume_lead_verification` | `POST /strategies/{id}/leads/verify/resume` | restarts verify → finalize for every batch of the strategy still holding `email_found` leads |
| `rescore_leads_fpta` | `POST /strategies/{id}/leads/fpta/rescore` | backfills F-P-T-A across the strategy's scorable prospects |

Both require `leadpilot:write`, both are `destructive_hint: true` because both
spend money, and both write one `mcp.<tool>` row to `security_audit_events`
(CONN-AUDIT) — including refusals.

## Why they exist

Each wrapped route had **no connector tool and no web-app button**. A grep of
`frontend/src` finds neither path (`fpta.ts` defines an API-client function for
the rescore, but no `.tsx` calls it), and `app/mcp/` had neither tool.

So the only two recovery paths for a stalled lead pipeline could not be reached
from the product at all. That is not theoretical. On the one live strategy, 21
leads sat at `email_found` and unscored for ten days (GAP-LV-12) while the
scorer itself was healthy — 54 of its own tests passing. Nothing was broken.
The controls simply could not be reached.

## The distinction that matters

**Scoring does not depend on verification.** `fpta_scoring.SCORABLE` includes
`EMAIL_FOUND`, so a lead with a found address can be scored before it is
verified. That is what makes `rescore_leads_fpta` able to rescue a pipeline
whose verification stalled, and it is why the two tools are separate:

- a pipeline stuck at `email_found` can be **scored now** with
  `rescore_leads_fpta`, and
- **made enrollable** with `resume_lead_verification`, which moves leads on to
  `verified`.

Reaching for the resume when all you need is a score costs verifier credits for
nothing.

## Safety

- **Tenant isolation (R-C4).** The strategy is resolved through
  `crm_service.owned_strategy` against the caller before anything runs, so
  another tenant's id answers 404. `tests/mcp/test_lead_ops_tools.py` proves
  this fires: with the ownership check removed, the rescore scores another
  tenant's leads and the test fails.
- **Spend.** Both carry the same rate limit as their REST route
  (`RATE_LIMIT_LEADS_SOURCE`, `RATE_LIMIT_AI_ACTION`), and the rescore runs
  inside the same `metered` scope, so the connector cannot outrun the account's
  daily AI cap (P0-5b).
- **Never pays twice.** The resume checks only leads with no verdict and scores
  only leads with no score. `only_unscored=true` (the default on the rescore)
  never overwrites a score someone has already read and acted on.
- **Model failure is not an error.** The deterministic baseline is written and
  `method` reads `heuristic`, which is a usable score.
- **Imported customers are never scored** — the same `CUSTOMER_SOURCE` filter
  the REST route applies (local business).
- **A resume with nothing parked is refused**, not silently reported as
  success, and the attempt is still audited.

### `max_leads`, not `limit`

The rescore's work cap is called `max_leads`. Across this connector `limit`
means *page size* and is capped at 50
(`tests/mcp/test_read_tools.py::test_list_tools_paging_params_are_capped_at_50`).
This is a cap on how much work one call does, matching the REST route's own
ceiling of 1000, so reusing the name would have been misleading to callers and
would have broken that guard.

## Not fixed here

The **web app still has no button** for either route. This change makes both
reachable from the connector only. A UI control is a separate piece of work
(GAP-UI-01).

`docs/program/DECISIONS.md` CONN-WRITES enumerates the approved connector write
tools (10 as of v3). These two make 12. That list is a founder record — this
change proposes the addition; a founder records it.

## Tests

`tests/mcp/test_lead_ops_tools.py`: a parked batch is resumed and the chain
started; nothing parked is refused rather than silently successful; an
`email_found` lead is scored without waiting for verification; `only_unscored`
does not overwrite; both refuse another tenant's strategy; both write their
audit row. Plus the connector-wide guards in `tests/mcp/test_write_tools.py`
(scope challenge) and `tests/mcp/test_read_tools.py` (tool inventory, hints,
paging convention).
