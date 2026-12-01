"""Lead-pipeline operation tools: resume_lead_verification, rescore_leads_fpta.

WHY THESE EXIST
Each wraps a REST route that had NO connector tool and NO web-app button, so
the only two recovery paths for a stalled lead pipeline were unreachable from
the product:

    POST /strategies/{id}/leads/verify/resume   app/api/leads.py (resume_lead_verification)
    POST /strategies/{id}/leads/fpta/rescore    app/api/leads.py (rescore_strategy_fpta)

A grep of `frontend/src` finds neither path, and `app/mcp/` had neither tool.
The consequence was not theoretical: on the one live strategy, 21 leads sat at
`email_found` and unscored for ten days (GAP-LV-12) while the scorer itself was
healthy -- 54 of its own tests passing. Nothing was broken; the controls simply
could not be reached.

WHAT EACH ONE IS FOR
  resume_lead_verification restarts verify -> finalize for every batch of the
  strategy that still holds EMAIL_FOUND leads, after a spend cap, a verifier
  outage or a step timeout stopped the first run. Finalize scores only leads
  that have no score yet, so a resume never pays the model twice. A batch that
  is still running is left alone.

  rescore_leads_fpta backfills F-P-T-A across the strategy's prospects. It does
  NOT need verification to have finished: `fpta_scoring.SCORABLE` includes
  EMAIL_FOUND, so a lead with a found address can be scored before it is
  verified. `only_unscored=True` (the default) is the safe one -- it never
  overwrites a score someone has already read and acted on.

Security posture:
  - BOTH ARE DESTRUCTIVE BECAUSE THEY SPEND MONEY. resume_lead_verification
    pays the email verifier per lead checked; rescore_leads_fpta pays for a
    model call per lead. Both require leadpilot:write.
  - Both carry the same rate limit as their REST route, and the rescore runs
    inside the same `metered` scope, so the connector cannot outrun the
    account's daily AI cap (P0-5b). A model failure is not an error: the
    deterministic baseline is written and `method` reads `heuristic`.
  - Tenant isolation: the strategy is resolved through
    `crm_service.owned_strategy` against call.user before anything runs, so
    another tenant's id answers 404 (R-C4).
  - Imported customers are consumers and are never scored (local business);
    the same CUSTOMER_SOURCE filter the REST route applies is applied here.
  - Every call writes one `security_audit_events` row as `mcp.<tool>`
    (CONN-AUDIT), including refusals and the nothing-to-resume case.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from app.core.rate_limiting import enforce_rate_limit
from app.mcp import scopes
from app.mcp.context import tool_call
from app.mcp.tools import parse_id
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import crm_service, fpta_scoring, lead_batch_resume

WRITE_TOOLS = frozenset({"resume_lead_verification", "rescore_leads_fpta"})

#: Matches the REST route's cap, so the connector cannot ask for more work in
#: one call than the web app can.
MAX_RESCORE = 1000
DEFAULT_RESCORE = 200


def register(server) -> None:

    @server.tool(
        name="resume_lead_verification",
        title="Resume lead verification",
        description=(
            "Restarts email verification, and then scoring, for this strategy's "
            "lead batches that still hold unverified leads -- after a spend cap, "
            "a verifier outage or a step timeout stopped the first run. This is "
            "the recovery path for a pipeline that stalled with leads parked at "
            "`email_found`. Only leads with no verdict yet are checked and only "
            "leads with no score yet are scored, so a resume never pays twice; a "
            "batch that is still running is left alone. SPENDS MONEY: one email "
            "verifier credit per lead checked. Refused when no batch has leads "
            "waiting. Requires leadpilot:write scope."),
        # NOT idempotent: a repeat call is a no-op only while the running-batch
        # heartbeat still holds. Past that window it re-enqueues verification
        # and spends verifier credits again on leads that still have no
        # verdict (advisory review on #290, Minor 6).
        annotations=destructive("Resume lead verification", idempotent=False),
    )
    def resume_lead_verification(
        strategy_id: Annotated[str, Field(
            description="Strategy UUID from list_strategies")],
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                enforce_rate_limit(str(call.user.id), "leads_source",
                                   "RATE_LIMIT_LEADS_SOURCE")
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
                # dry_run=False: resume_strategy's own default is now a
                # preview (PR2 of 4); this tool's behavior is unchanged.
                result = lead_batch_resume.resume_strategy(call.db, strategy, dry_run=False)
            except HTTPException as exc:
                raise refused(call, "resume_lead_verification", exc,
                              target_type="strategy", target_id=strategy_uuid) from None
            if not result["resumed"] and not result["skipped_running"]:
                # Not a fault: the strategy simply has nothing parked. Audited
                # so the attempt is on the record either way.
                audit(call, "resume_lead_verification", target_type="strategy",
                      target_id=strategy_uuid, outcome="nothing_to_resume")
                raise ToolError(
                    "No lead batch of this strategy has leads waiting for email "
                    "verification.")
            # "resumed" only when a batch was actually rewritten. Reaching
            # here with resumed == [] means every candidate batch is still
            # running, which is a different fact and belongs in the audit row
            # as one (advisory review on #290, Minor 5).
            audit(call, "resume_lead_verification", target_type="strategy",
                  target_id=strategy_uuid,
                  outcome="resumed" if result["resumed"] else "still_running",
                  detail=(f"batches={len(result['resumed'])} "
                          f"still_running={len(result['skipped_running'])} "
                          f"leads_to_verify={result['leads_to_verify']}"))
        resumed, running = len(result["resumed"]), len(result["skipped_running"])
        return {
            "summary": (
                f"Resumed {resumed} batch(es) holding {result['leads_to_verify']} "
                f"lead(s) for email verification"
                + (f"; {running} batch(es) already running were left alone." if running
                   else ".")),
            "strategy_id": str(strategy_uuid),
            **result,
        }

    @server.tool(
        name="rescore_leads_fpta",
        title="Rescore leads (F-P-T-A)",
        description=(
            "Backfills the F-P-T-A score across a strategy's prospects. Does NOT "
            "require verification to have finished: a lead with a found address "
            "can be scored before it is verified, so this is the way to score a "
            "pipeline whose verification stalled. `only_unscored=true` (the "
            "default) is the safe one -- it never overwrites a score someone has "
            "already read and acted on. SPENDS MONEY: one model call per lead, "
            "inside the account's daily AI cap; a model failure is not an error, "
            "the deterministic baseline is written and `method` reads "
            "'heuristic'. Imported customers are never scored. Requires "
            "leadpilot:write scope."),
        annotations=destructive("Rescore leads (F-P-T-A)", idempotent=False),
    )
    def rescore_leads_fpta(
        strategy_id: Annotated[str, Field(
            description="Strategy UUID from list_strategies")],
        only_unscored: Annotated[bool, Field(
            description="Score only leads with no score yet (default, and the "
                        "safe one). False re-scores every scorable lead and "
                        "overwrites existing scores.")] = True,
        # NOT named `limit`: that name means PAGE SIZE across this connector
        # and is capped at 50 (tests/mcp/test_read_tools.py). This is a work
        # cap on one call, matching the REST route's own ceiling.
        max_leads: Annotated[int, Field(
            ge=1, le=MAX_RESCORE,
            description="Most leads to score in this call (work cap, not a "
                        "page size)")] = DEFAULT_RESCORE,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                enforce_rate_limit(str(call.user.id), "fpta_rescore",
                                   "RATE_LIMIT_AI_ACTION")
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
                # Same service call the REST route makes, so the eligibility
                # rules cannot diverge between the two (CONN-SERVICES, M-5).
                result = fpta_scoring.rescore_strategy(
                    call.db, strategy, call.user,
                    only_unscored=only_unscored, limit=max_leads)
                eligible, scored = result["eligible"], result["scored"]
            except HTTPException as exc:
                raise refused(call, "rescore_leads_fpta", exc,
                              target_type="strategy", target_id=strategy_uuid) from None
            audit(call, "rescore_leads_fpta", target_type="strategy",
                  target_id=strategy_uuid, outcome="scored",
                  detail=f"eligible={eligible} scored={scored} "
                         f"only_unscored={only_unscored}")
        return {
            "summary": (f"Scored {scored} of {eligible} eligible lead(s)"
                        + (" that had no score yet." if only_unscored else ".")),
            "strategy_id": str(strategy_uuid),
            "eligible": eligible,
            "scored": scored,
            "only_unscored": only_unscored,
        }
