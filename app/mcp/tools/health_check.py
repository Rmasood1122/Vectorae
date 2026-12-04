"""Connector exposure for the Doctor's pipeline-health checks (PR3 of 4,
docs/features/pipeline-health-checks.md).

Two tools, both thin wrappers over the exact services the REST routes call
(CONN-SERVICES, M-5) -- nothing here re-implements a query or a write:

  get_pipeline_health_report  READ.  Calls doctor.examine_account(db,
                              user_id), the same call GET /doctor makes.
  apply_pipeline_health_fix   WRITE (leadpilot:write). Calls
                              doctor_fixes.apply_fix(db, user, finding_code,
                              ...), the same call
                              POST /doctor/fix/{finding_code} makes.

Rate limiting and the daily AI cap live INSIDE doctor_fixes.apply_fix
itself (its own module docstring says so, explicitly for this reason), so
this tool inherits them by construction instead of re-implementing
`_metered_ai` the way campaigns.rescore_leads/recover_leads must -- those
call services that do NOT meter themselves.

ERROR MAPPING mirrors app/api/doctor.py's run_doctor_fix exactly:
  doctor_fixes.NoFixForFinding  -> 422 finding_has_no_fix
  doctor_fixes.UnknownFindingCode -> 404 unknown_finding_code
  doctor_fixes.StrategyRequired -> 422 strategy_id_required
  any other HTTPException (ownership 404, rate limit / spend cap 429) ->
      relayed as-is

Every call, applied/previewed or refused, writes one security_audit_events
row via campaigns.audit/refused (actor_channel="mcp", DECISIONS CONN-AUDIT),
on every branch -- M-91's lesson: an untested success path is where a
connector tool actually breaks.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import Field

from app.mcp import scopes
from app.mcp.context import tool_call
from app.mcp.tools import optional_id, read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import doctor, doctor_fixes

WRITE_TOOLS = frozenset({"apply_pipeline_health_fix"})


def register(server) -> None:

    @server.tool(
        name="get_pipeline_health_report",
        title="Get pipeline health report",
        description=(
            "Runs the Doctor's full account-level health check: a severity-ordered "
            "list of findings across leads, sending and limits -- the exact report "
            "GET /doctor shows in the web app -- each with its own code, plain-words "
            "title and detail, a suggested fix, and (for a strategy-scoped finding) "
            "its strategy_id. Also returns the account's most recent automatic "
            "repairs and whether automatic repair is switched on. Read-only; call "
            "apply_pipeline_health_fix with a finding's code to preview or apply its "
            "fix."),
        annotations=read_only("Get pipeline health report"),
    )
    def get_pipeline_health_report() -> dict[str, Any]:
        with tool_call() as call:
            report = doctor.examine_account(call.db, call.user.id)
        counts = report["summary"]
        return {
            "summary": (f"{len(report['findings'])} finding(s), status "
                        f"{report['status']} (critical {counts['critical']}, "
                        f"warning {counts['warning']}, info {counts['info']})."),
            **report,
        }

    @server.tool(
        name="apply_pipeline_health_fix",
        title="Apply pipeline health fix",
        description=(
            "Previews (dry_run=true, the DEFAULT) or applies (dry_run=false) the "
            "fix for ONE finding code from get_pipeline_health_report. Fixable, all "
            "needing strategy_id: leads_recoverable and leads_stranded (another "
            "pass for a strategy's recoverable/stranded dropped leads, via the same "
            "lead recovery recover_leads uses), batch_unverified_emails (resumes "
            "verification for batches stuck with an email found but never "
            "verified), leads_unscored (backfills F-P-T-A for a strategy's unscored "
            "leads), lead_search_stuck (clears a lead search that stopped and never "
            "finished, so a new one can start; marks it failed, deletes and changes "
            "no lead, starts and spends nothing, and never touches a search that "
            "made progress in the last few minutes). sequences_overlap and send_approval_diverged are report-only "
            "by product decision -- refused with a message saying so, distinct "
            "from any other code, which is refused as not a Doctor finding code at "
            "all. Nothing is written or spent under dry_run=true. Applying costs "
            "the same provider calls, model calls, rate limits and daily AI cap the "
            "equivalent web-app button does. Another account's strategy_id is "
            "refused as not found, whatever the finding_code. Requires "
            "leadpilot:write scope."),
        annotations=destructive("Apply pipeline health fix", idempotent=True),
    )
    def apply_pipeline_health_fix(
        finding_code: str,
        strategy_id: str | None = None,
        dry_run: bool = True,
        # NOT called `limit`: every MCP tool property named `limit` must cap
        # at 50 (tests/mcp/test_read_tools.py), because there it means a PAGE
        # size (same note as campaigns.rescore_leads/recover_leads). This caps
        # how many leads the underlying fix touches, not how much is returned.
        max_leads: Annotated[int, Field(ge=1, le=5000)] = 1000,
    ) -> dict[str, Any]:
        strategy_uuid = optional_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                out = doctor_fixes.apply_fix(
                    call.db, call.user, finding_code,
                    strategy_id=strategy_uuid, dry_run=dry_run, limit=max_leads)
            except doctor_fixes.NoFixForFinding:
                exc = HTTPException(status_code=422, detail={
                    "error": "finding_has_no_fix",
                    "message": f"'{finding_code}' is report-only by product decision; "
                               "no safe automatic fix exists for it."})
                raise refused(call, "apply_pipeline_health_fix", exc,
                              target_type="finding", target_id=finding_code) from None
            except doctor_fixes.UnknownFindingCode:
                exc = HTTPException(status_code=404, detail={
                    "error": "unknown_finding_code",
                    "message": f"'{finding_code}' is not a Doctor finding code."})
                raise refused(call, "apply_pipeline_health_fix", exc,
                              target_type="finding", target_id=finding_code) from None
            except doctor_fixes.StrategyRequired as exc2:
                exc = HTTPException(status_code=422, detail={
                    "error": "strategy_id_required", "message": str(exc2)})
                raise refused(call, "apply_pipeline_health_fix", exc,
                              target_type="finding", target_id=finding_code) from None
            except HTTPException as exc:
                raise refused(call, "apply_pipeline_health_fix", exc,
                              target_type="finding", target_id=finding_code) from None
            detail = f"finding_code={finding_code} dry_run={dry_run}"
            if strategy_uuid is not None:
                detail += f" strategy_id={strategy_uuid}"
            audit(call, "apply_pipeline_health_fix", target_type="finding",
                  target_id=finding_code,
                  outcome="applied" if out.get("applied") else "previewed",
                  detail=detail)
        verb = "Would apply" if dry_run else "Applied"
        where = f" on strategy {strategy_uuid}" if strategy_uuid is not None else ""
        return {
            "summary": f"{verb} the fix for '{finding_code}'{where}.",
            **out,
        }
