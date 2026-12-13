"""Write tools (Phase 3, DECISIONS.md CONN-WRITES): create_strategy,
pause_campaign, resume_campaign. Plus the read tool list_products, which
create_strategy needs to be usable.

Each write tool is `destructiveHint: true` (the client asks the person
before every call), needs the `leadpilot:write` scope, and is a thin wrapper
over the service the web app's routes call -- strategy_write.create and
campaign_control.pause/resume -- so the plan limit (402), the daily AI cap
and the F07 monthly forecast (429), the deliverability preflight (409), the
send-time gate and the per-user rate limit are exactly the web app's. A
refusal reaches the model as the same detail the web app shows.

Every call, done or refused, writes one security_audit_events row:
action "mcp.<tool>", details {actor_channel: "mcp", oauth_client_id,
outcome} (DECISIONS.md CONN-AUDIT).

Nothing here sends or schedules a message. Resuming lets an already
approved campaign's scheduled messages continue through the full send-time
gate, daily send approval included.
"""

from __future__ import annotations

import dataclasses
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.rate_limiting import enforce_rate_limit
from app.db.models import FlowType, Workspace
from app.mcp import scopes
from app.mcp.context import ToolCall, http_detail, tool_call
from app.mcp.tools import MAX_LIMIT, parse_id, read_only
from app.mcp.tools.strategies import strategy_url
from app.services import (
    campaign_control,
    crm_service,
    security_audit,
    spend_guard,
    strategy_read,
    strategy_write,
)
from app.services import usage_meter
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

WRITE_TOOLS = frozenset({"create_strategy", "pause_campaign", "resume_campaign",
                         "update_icp", "run_outbound", "update_spend_cap",
                         "rescore_leads", "recover_leads", "source_dataset_leads",
                         "set_auto_run_schedule", "clear_auto_run_schedule"})


def _metered_ai(call: ToolCall, limit_key: str) -> None:
    """Rate-limit and daily-cap a connector tool that spends on AI/providers.

    The REST routes wrap this work in `enforce_rate_limit(...)` plus
    `metered(...)`; the worker uses `usage_meter.owner_scope`. A connector
    tool that calls the same service must apply the same two, or it is a way
    around both -- `tool_call` opens neither. Refusals come back as HTTP
    errors from shared code, so they are translated to ToolError here rather
    than escaping as a 429 the connector cannot render.
    """
    from fastapi import HTTPException  # noqa: PLC0415

    from app.api.metering import refuse_if_daily_limit_reached  # noqa: PLC0415
    from app.core.rate_limiting import enforce_rate_limit  # noqa: PLC0415

    try:
        enforce_rate_limit(str(call.user.id), limit_key, "RATE_LIMIT_AI_ACTION")
        refuse_if_daily_limit_reached(call.db, call.user.id)
    except HTTPException as exc:
        detail = exc.detail
        message = detail.get("message") if isinstance(detail, dict) else str(detail)
        raise ToolError(message or "this account has reached its limit") from None


def destructive(title: str, *, idempotent: bool) -> ToolAnnotations:
    return ToolAnnotations(title=title, read_only_hint=False, destructive_hint=True,
                           idempotent_hint=idempotent, open_world_hint=False)


def audit(call: ToolCall, tool: str, *, target_type: str, target_id, outcome: str,
          detail: str | None = None) -> None:
    """One security_audit_events row per call (CONN-AUDIT). `user_id` is the
    real signed-in person (`call.actor`), not the workspace owner
    `call.user`, or a cross-workspace write is logged as the owner's own act
    (sequence-permissions)."""
    details = {"actor_channel": "mcp", "oauth_client_id": call.token.client_id,
               "outcome": outcome}
    if detail:
        details["detail"] = detail[:300]
    security_audit.record(call.db, action=security_audit.MCP_TOOL_PREFIX + tool,
                          user_id=(call.actor or call.user).id, owner_user_id=call.user.id,
                          target_type=target_type, target_id=target_id, details=details)
    call.db.commit()


def resolve_same_workspace_permission(db: Session, call: ToolCall, *,
                                      owner_user_id) -> ToolCall:
    """Re-resolves `call.role`/`call.can_manage_sequences` for a tool that
    takes no `workspace_id` (sequence_ops.py).

    `tool_call()` gives such a tool no way to know which workspace the
    target belongs to, so it assumes the caller acts on their own data and
    defaults to owner/True (app/mcp/context.py). But a sequence's strategy
    is reached through `crm_service.owned_strategy`/`_owned_sequence`,
    which lets ANY workspace member through -- a tenant check (R-C4), not
    an RBAC one -- so a team member acting on another user's sequence kept
    that owner default unconditionally and `require_can_manage_sequences`
    had nothing real to check (the connector half of GAP-OUT-16: "team
    members act as the owner"). Skip the re-resolution only when the actor
    truly is the resource's own owner; otherwise look up their real role in
    that owner's workspace and fail closed (viewer/no grant) if no
    workspace or membership is found.
    """
    if call.actor is None or call.actor.id == owner_user_id:
        return call
    from app.services import workspaces  # noqa: PLC0415

    ws = db.execute(select(Workspace).where(
        Workspace.owner_user_id == owner_user_id)).scalar_one_or_none()
    if ws is None:
        return dataclasses.replace(call, role="viewer", can_manage_sequences=False)
    try:
        ctx = workspaces.resolve(db, call.actor, str(ws.id))
    except HTTPException:
        return dataclasses.replace(call, role="viewer", can_manage_sequences=False)
    return dataclasses.replace(call, role=ctx.role, can_manage_sequences=ctx.can_manage_sequences)


def require_can_manage_sequences(call: ToolCall, tool: str, *, target_id) -> None:
    """sequence-permissions: owner/manager always; sdr/viewer only with an
    explicit grant. Audits the refusal itself too (CONN-AUDIT: every call,
    done or refused, writes one row)."""
    if not call.can_manage_sequences:
        message = ("Handling sequences needs the owner or a manager of this "
                   "workspace, or a permission one of them has granted you.")
        audit(call, tool, target_type="sequence", target_id=target_id,
              outcome="refused_403", detail=message)
        raise ToolError(message)


def refused(call: ToolCall, tool: str, exc: HTTPException, *, target_type: str,
            target_id) -> HTTPException:
    """Record the refusal, then hand the same HTTPException back to
    tool_call, which turns it into the tool error the model reads."""
    call.db.rollback()
    audit(call, tool, target_type=target_type, target_id=target_id,
          outcome=f"refused_{exc.status_code}", detail=http_detail(exc))
    return exc


def run_pipeline_tool(call: ToolCall, tool: str, strategy_uuid, source: str | None = None) -> dict[str, Any]:
    """The body of `run_outbound` and `run_outbound_in_workspace`: the same
    service, rate limit and refusals as POST /strategies/{id}/run-outbound
    (app/services/pipeline_run.py), so there is one behaviour (M-93). One
    audit row per call, done or refused."""
    from app.services import pipeline_run  # noqa: PLC0415

    # Before the audited block: a refused loop must not write a row per call.
    enforce_rate_limit(pipeline_run.rate_identity(call.user.id, strategy_uuid),
                       pipeline_run.RATE_SCOPE, pipeline_run.RATE_SETTING)
    try:
        strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
        problem = pipeline_run.refusal(strategy, tool)
        if problem:
            raise HTTPException(status_code=409, detail=problem)
    except HTTPException as exc:
        raise refused(call, tool, exc, target_type="strategy",
                      target_id=strategy_uuid) from None
    result = pipeline_run.run(call.db, strategy, call.user, source_requested=source)
    outcome = ("failed" if not result["ok"] else
               "nothing_happened" if result["nothing_happened"] else result["sourcing"])
    audit(call, tool, target_type="strategy", target_id=strategy_uuid, outcome=outcome)
    return result


def register(server) -> None:

    @server.tool(
        name="list_products",
        title="List products",
        description=(
            "Lists the signed-in user's Vectorae products and skills (what a "
            "strategy is created for), with how many past clients and strategies "
            "each has. Use offset/limit (limit 1-50) to page."),
        annotations=read_only("List products"),
    )
    def list_products(
        limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        with tool_call() as call:
            page = strategy_read.list_products(call.db, call.user, limit=limit, offset=offset)
        has_more = offset + len(page["items"]) < page["total"]
        return {
            "summary": (f"{len(page['items'])} of {page['total']} products "
                        f"(offset {offset}); has_more={has_more}."),
            "total": page["total"], "limit": limit, "offset": offset,
            "has_more": has_more, "items": page["items"],
        }

    @server.tool(
        name="list_workplaces",
        title="List workplaces",
        description=(
            "Lists every Vectorae workspace the signed-in account belongs to, "
            "including their own personal workspace and any shared workspaces they "
            "are a member of. Returns the workspace id, name, slug, role "
            "(owner|manager|sdr|viewer), and whether it is the account's own "
            "personal workspace. Pass the workspace id to other tools as "
            "workspace_id to read or act on data in that workspace."),
        annotations=read_only("List workplaces"),
    )
    def list_workplaces() -> dict[str, Any]:
        from app.services import workspaces  # noqa: PLC0415
        with tool_call() as call:
            memberships = workspaces.memberships(call.db, call.user)
        return {
            "summary": f"{len(memberships)} workspace(s) accessible.",
            "workplaces": memberships,
        }

    @server.tool(
        name="create_strategy",
        title="Create strategy",
        description=(
            "Creates a new strategy for one of the user's products and starts its "
            "AI research pipeline, which spends AI budget: up to max_budget_usd "
            "(server default when omitted), within the plan's strategy limit and the "
            "account's daily and monthly AI spend caps. flow_type: with_clients "
            "(needs past clients on the product) or no_clients; omitted, it is "
            "inferred. Does not find leads, write messages or send anything. "
            "Limited to the same hourly number of new strategies as the web app."),
        annotations=destructive("Create strategy", idempotent=False),
    )
    def create_strategy(
        product_id: str,
        flow_type: Literal["with_clients", "no_clients"] | None = None,
        max_budget_usd: Annotated[float | None, Field(gt=0, le=1000)] = None,
    ) -> dict[str, Any]:
        product_uuid = parse_id(product_id, "product_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                enforce_rate_limit(str(call.user.id), strategy_write.RATE_LIMIT_SCOPE,
                                   strategy_write.RATE_LIMIT_SETTING)
                strategy = strategy_write.create(
                    call.db, call.user, product_uuid,
                    flow_type=FlowType(flow_type) if flow_type else None,
                    max_budget_usd=max_budget_usd)
            except HTTPException as exc:
                raise refused(call, "create_strategy", exc, target_type="product",
                              target_id=product_uuid) from None
            status = strategy_read.pipeline_status(call.db, strategy)
            audit(call, "create_strategy", target_type="strategy", target_id=strategy.id,
                  outcome="created")
            out = {
                "id": str(strategy.id), "product_id": str(strategy.product_id),
                "flow_type": strategy.flow_type.value, "status": strategy.status.value,
                "budget_usd": status["budget_usd"], "planned_steps": status["planned_steps"],
                "url": strategy_url(strategy.id),
            }
        budget = (f" with a budget of ${out['budget_usd']:.2f}"
                  if out["budget_usd"] is not None else "")
        return {"summary": (f"Strategy {out['id']} created ({out['flow_type']}){budget}; "
                            f"research has started."), **out}

    @server.tool(
        name="pause_campaign",
        title="Pause campaign",
        description=(
            "Pauses the outreach campaign of one strategy: no further message of "
            "that strategy is sent until it is resumed. Messages already sent are "
            "not affected."),
        annotations=destructive("Pause campaign", idempotent=True),
    )
    def pause_campaign(strategy_id: str) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
                state = campaign_control.pause(call.db, strategy, call.user)
            except HTTPException as exc:
                raise refused(call, "pause_campaign", exc, target_type="strategy",
                              target_id=strategy_uuid) from None
            audit(call, "pause_campaign", target_type="strategy", target_id=strategy_uuid,
                  outcome="paused")
        return {"summary": f"Campaign of strategy {strategy_uuid} paused.",
                "strategy_id": str(strategy_uuid), **state}

    @server.tool(
        name="resume_campaign",
        title="Resume campaign",
        description=(
            "Resumes the paused outreach campaign of one strategy, after the "
            "deliverability preflight passes. Its scheduled messages then continue "
            "to send, each still subject to daily send approval and every "
            "compliance check at send time. Refused with the reason when the "
            "preflight blocks it."),
        annotations=destructive("Resume campaign", idempotent=True),
    )
    def resume_campaign(strategy_id: str) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
                state = campaign_control.resume(call.db, strategy)
            except HTTPException as exc:
                raise refused(call, "resume_campaign", exc, target_type="strategy",
                              target_id=strategy_uuid) from None
            audit(call, "resume_campaign", target_type="strategy", target_id=strategy_uuid,
                  outcome="resumed")
        return {"summary": f"Campaign of strategy {strategy_uuid} resumed.",
                "strategy_id": str(strategy_uuid), **state}

    @server.tool(
        name="update_icp",
        title="Update ICP",
        description=(
            "Updates the Apollo/Hunter lead-search criteria (ICP) for a strategy's "
            "next autopilot advance. Provide at least one of: titles, industries, "
            "locations, company_size_ranges, keywords. The new criteria replace the "
            "cached ICP and clear any retry back-off, so the next run-outbound call "
            "immediately uses them. Only the signed-in user's own strategies are "
            "accessible. Requires leadpilot:write scope."),
        annotations=destructive("Update ICP", idempotent=True),
    )
    def update_icp(
        strategy_id: str,
        titles: list[str] | None = None,
        industries: list[str] | None = None,
        locations: list[str] | None = None,
        company_size_ranges: list[str] | None = None,
        keywords: list[str] | None = None,
    ) -> dict[str, Any]:
        from sqlalchemy import select  # noqa: PLC0415
        from sqlalchemy.orm.attributes import flag_modified  # noqa: PLC0415

        from app.db.models import AutopilotLaunch  # noqa: PLC0415
        from app.services import icp_extraction  # noqa: PLC0415

        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            except HTTPException as exc:
                raise refused(call, "update_icp", exc, target_type="strategy",
                              target_id=strategy_uuid) from None
            launch = call.db.execute(
                select(AutopilotLaunch).where(
                    AutopilotLaunch.strategy_id == strategy.id)
            ).scalar_one_or_none()
            # No autopilot record is NOT a refusal. A strategy that never ran
            # autopilot could not have its ICP set at all, while the refusal
            # from dataset sourcing told the caller to come here -- a hatch
            # that was locked for exactly the strategy it was refusing (M-76).
            current = dict(launch.icp_json) if (
                launch is not None and isinstance(launch.icp_json, dict)) else (
                icp_extraction.icp_override(strategy) or {})
            updated: dict[str, Any] = {
                "titles": titles if titles is not None else current.get("titles", []),
                "industries": industries if industries is not None else current.get("industries", []),
                "locations": locations if locations is not None else current.get("locations", []),
                "company_size_ranges": (company_size_ranges if company_size_ranges is not None
                                        else current.get("company_size_ranges", [])),
                "keywords": keywords if keywords is not None else current.get("keywords", []),
            }
            # The override is what `extract_icp_criteria` reads, so it is what
            # actually steers dataset sourcing and the daily job. Writing only
            # the autopilot row left the value cached where nothing on the
            # sourcing path looked.
            icp_extraction.set_icp_override(call.db, strategy, updated)
            if launch is not None:
                launch.icp_json = updated
                flag_modified(launch, "icp_json")
                launch.retry_after = None
            call.db.commit()
            audit(call, "update_icp", target_type="strategy", target_id=strategy_uuid,
                  outcome="updated")
        return {
            "summary": (f"ICP updated for strategy {strategy_uuid}. "
                        "Call run_outbound to source new leads with these criteria."),
            "strategy_id": str(strategy_uuid),
            "criteria": updated,
            "icp": updated,          # kept: the field this tool has always returned
        }

    @server.tool(
        name="set_auto_run_schedule",
        title="Run the pipeline daily at a chosen local time",
        description=(
            "Switches ON a DAILY automatic Run Pipeline for ONE strategy, at a local "
            "time in a time zone you give, and reports the schedule. It runs "
            "server-side on the hourly sweep, so no browser, phone or computer has to "
            "be on. It does exactly what run_outbound does, with 'verified leads "
            "first' ALWAYS on, so an unattended run never pays for new leads while "
            "verified leads it already has sit uncontacted. `timezone` must be an IANA "
            "region name such as America/New_York -- an abbreviation like 'EST' is "
            "refused because it cannot follow daylight saving, so it would send an "
            "hour late all summer. `local_time` is 24-hour HH:MM. Calling it again "
            "MOVES the schedule. Off by default on every strategy. This causes real "
            "mail to be sent unattended: check the strategy's sequences do not enrol "
            "one lead more than once first. Requires leadpilot:write scope."),
        annotations=destructive("Set daily pipeline schedule", idempotent=True),
    )
    def set_auto_run_schedule(
        strategy_id: str,
        local_time: Annotated[str, Field(
            description="24-hour local time of day, HH:MM, e.g. 09:00")],
        timezone: Annotated[str, Field(
            description=("IANA zone NAME, e.g. America/New_York. Not an abbreviation "
                         "(EST) and not an offset (UTC-5)."))],
    ) -> dict[str, Any]:
        from datetime import datetime  # noqa: PLC0415

        from app.services import pipeline_schedule  # noqa: PLC0415

        strategy_uuid = parse_id(strategy_id, "strategy_id")
        try:
            parsed = datetime.strptime(local_time.strip(), "%H:%M").time()
        except ValueError:
            raise ToolError(
                "local_time must be a 24-hour HH:MM time, for example 09:00") from None
        with tool_call(scope=scopes.WRITE) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            except HTTPException as exc:
                raise refused(call, "set_auto_run_schedule", exc,
                              target_type="strategy", target_id=strategy_uuid) from None
            try:
                pipeline_schedule.set_schedule(call.db, strategy, local_time=parsed,
                                               timezone_name=timezone)
            except pipeline_schedule.InvalidSchedule as bad:
                raise ToolError(str(bad)) from None
            described = pipeline_schedule.describe(strategy)

            # Auto-enable pre-auth for 30 days when auto-run is scheduled, so user
            # doesn't need to approve daily sends for the whole month. This satisfies
            # the "click once, everything automatic for a month" requirement while
            # respecting the daily_send_approval_enabled compliance gate.
            from app.services import send_approval_pre_auth  # noqa: PLC0415
            try:
                send_approval_pre_auth.create_or_replace(
                    call.db,
                    call.user.id,
                    actor_id=call.user.id,
                    days=30,
                )
            except send_approval_pre_auth.PreAuthError:
                pass  # feature gate off or not configured — schedule still set

            # Flush first, then let audit() commit both, so a mis-called
            # audit cannot leave the schedule saved with no audit row (M-91).
            call.db.flush()
            audit(call, "set_auto_run_schedule", target_type="strategy",
                  target_id=strategy_uuid, outcome="scheduled",
                  detail=f"{described['local_time']} {described['timezone']} (pre-auth 30d)")
        return {
            "summary": (f"The pipeline will run daily at {described['local_time']} "
                        f"{described['timezone']}, starting with the next one due."),
            "strategy_id": str(strategy_uuid),
            **described,
        }

    @server.tool(
        name="clear_auto_run_schedule",
        title="Stop running the pipeline daily",
        description=(
            "Switches OFF the daily automatic Run Pipeline for ONE strategy. Nothing "
            "else about the strategy changes and messages already scheduled are left "
            "alone -- this stops the daily RUN, not the sending of what is already "
            "queued (use pause_campaign for that). Succeeds whether or not a schedule "
            "was set. Requires leadpilot:write scope."),
        annotations=destructive("Clear daily pipeline schedule", idempotent=True),
    )
    def clear_auto_run_schedule(strategy_id: str) -> dict[str, Any]:
        from app.services import pipeline_schedule  # noqa: PLC0415

        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            except HTTPException as exc:
                raise refused(call, "clear_auto_run_schedule", exc,
                              target_type="strategy", target_id=strategy_uuid) from None
            was_on = pipeline_schedule.describe(strategy)["enabled"]
            pipeline_schedule.clear_schedule(call.db, strategy)
            call.db.flush()
            audit(call, "clear_auto_run_schedule", target_type="strategy",
                  target_id=strategy_uuid,
                  outcome="cleared" if was_on else "already_off")
        return {
            "summary": ("The daily pipeline run is switched off." if was_on
                        else "This strategy had no daily run scheduled."),
            "strategy_id": str(strategy_uuid),
            "enabled": False,
            "was_enabled": was_on,
        }

    @server.tool(
        name="run_outbound",
        title="Run outbound pipeline",
        description=(
            "Runs the pipeline for ONE verified, active strategy and reports what each "
            "step really did (the web app's Run Pipeline button): (1) starts one "
            "lead-sourcing batch with the strategy's search criteria, unless one is "
            "already in flight or it is refused (plan lead room, spend cap, no criteria "
            "on record); (2) enrols verified, not-yet-enrolled leads into the strategy's "
            "standing sequence, if it has one; (3) nudges Autopilot (autopilot: queued "
            "or off); (4) dispatches this strategy's messages that are due now. Read "
            "`summary` and `nothing_happened`. Can start paid sourcing, so it is rate "
            "limited per strategy. Call update_icp first to change the search criteria. "
            "Requires leadpilot:write scope."),
        annotations=destructive("Run outbound pipeline", idempotent=False),
    )
    def run_outbound(
        strategy_id: str,
        source: Literal["apollo", "hunter", "dataset"] | None = None,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE) as call:
            return run_pipeline_tool(call, "run_outbound", strategy_uuid, source)

    @server.tool(
        name="source_dataset_leads",
        title="Source leads from shared dataset",
        description=(
            "Sources new leads for a verified strategy from the shared business dataset — "
            "no Apollo or Hunter credits are spent. Extracts the strategy's ICP, queries "
            "the shared business-records database, and queues the enrichment pipeline. "
            "Requires the strategy to be in VERIFIED status. Call get_pipeline_status to "
            "track progress. Requires leadpilot:write scope."
        ),
        annotations=destructive("Source leads from shared dataset", idempotent=False),
    )
    def source_dataset_leads(
        strategy_id: str,
        max_leads: Annotated[int | None, Field(
            description=(
                "Maximum leads to source (1–500). Capped at the platform maximum and the "
                "strategy's remaining lead room. Omit to use the platform default."
            )
        )] = None,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        if max_leads is not None and not (1 <= max_leads <= 500):
            raise ToolError("max_leads must be between 1 and 500")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            except HTTPException as exc:
                raise refused(call, "source_dataset_leads", exc,
                               target_type="strategy", target_id=strategy_uuid) from None
            from app.db.models import StrategyStatus  # noqa: PLC0415
            if strategy.status is not StrategyStatus.VERIFIED:
                raise ToolError(
                    f"strategy status is '{strategy.status.value}' — "
                    "source_dataset_leads requires a verified strategy"
                )
            # One search at a time (M-46), the Find-leads route's own rule
            # (M-93): refused before anything is metered or paid for, and
            # again under the strategy row lock just before the batch row.
            from app.services import pipeline_run  # noqa: PLC0415
            try:
                pipeline_run.refuse_if_search_running(call.db, strategy)
            except pipeline_run.SearchInFlight as running:
                raise HTTPException(status_code=409, detail=running.detail()) from None
            _metered_ai(call, "leads_source")
            from app.workers import lead_tasks  # noqa: PLC0415
            room = lead_tasks.strategy_lead_room(call.db, strategy.id)
            if room is not None and room <= 0:
                raise ToolError(
                    "This strategy has reached its plan lead limit. "
                    "Upgrade your plan or use a different strategy."
                )
            from app.api.metering import metered  # noqa: PLC0415
            from app.services.icp_extraction import (  # noqa: PLC0415
                ensure_pattern_key,
                extract_icp_criteria,
            )
            with metered(call.db, call.user, "icp"):
                criteria = extract_icp_criteria(call.db, strategy)
                ensure_pattern_key(call.db, strategy, criteria)
            from app.services import business_dataset  # noqa: PLC0415
            # Criteria the dataset cannot filter on (titles / sizes only) match
            # nothing: counting them would count the whole dataset.
            if (not business_dataset.can_filter(criteria)
                    or business_dataset.count(call.db, criteria) == 0):
                raise HTTPException(status_code=409, detail={
                    "error": "dataset_no_match",
                    "message": (
                        "No leads found. Add industries, keywords, or locations to your search criteria. "
                        "Update the ICP with update_icp and try again."
                    ),
                })
            source_provider = business_dataset.choose_source(call.db, criteria)
            from app.config import settings as _settings  # noqa: PLC0415
            requested = min(
                max_leads or _settings.leads_max_per_run,
                _settings.leads_max_per_run,
                room if room is not None else _settings.leads_max_per_run,
            )
            from app.api import spend_guard as spend_guard_api  # noqa: PLC0415
            try:
                forecast = spend_guard_api.guard_enrichment_run(
                    call.db, call.user, strategy, requested)
            except HTTPException as exc:
                detail = exc.detail
                message = detail.get("message") if isinstance(detail, dict) else str(detail)
                raise ToolError(message or "spend cap reached") from None
            from app.db.models import LeadBatch  # noqa: PLC0415
            try:
                pipeline_run.refuse_if_search_running(call.db, strategy, lock=True)
            except pipeline_run.SearchInFlight as running:
                call.db.rollback()          # do not hold the row lock past the answer
                raise HTTPException(status_code=409, detail=running.detail()) from None
            batch = LeadBatch(
                strategy_id=strategy.id,
                requested_leads=requested,
                icp_criteria_json=criteria,
                source_provider=source_provider,
                verifier_provider=_settings.email_verifier_provider,
            )
            call.db.add(batch)
            call.db.commit()
            call.db.refresh(batch)
            spend_guard_api.link(call.db, forecast, batch_id=batch.id)
            lead_tasks.start_lead_chain(str(batch.id))
            audit(call, "source_dataset_leads", target_type="strategy",
                  target_id=strategy_uuid, outcome="sourcing_started",
                  detail=f"batch_id={batch.id} requested={requested}")
        return {
            "summary": (
                f"Dataset sourcing started for strategy {strategy_uuid}. "
                f"Requesting {requested} lead(s) from the shared business dataset "
                f"(batch {batch.id}). Call get_pipeline_status to track progress."
            ),
            "strategy_id": str(strategy_uuid),
            "batch_id": str(batch.id),
            "requested_leads": requested,
            "source_provider": source_provider,
        }

    @server.tool(
        name="rescore_leads",
        title="Rescore leads",
        description=(
            "Re-runs F-P-T-A scoring across a strategy's prospects. Every dimension "
            "records BOTH scores -- the deterministic heuristic and the model's "
            "adjustment -- side by side with which one was used, plus whether it "
            "rested on real evidence or on the dimension's no-evidence floor. "
            "`only_unscored=true` (the default) is the safe one: it never overwrites "
            "a score someone has already read and acted on. Pass false to rescore "
            "every prospect, which is what to do after the ICP or the scoring rules "
            "change. Costs model calls, so it is metered and rate limited. A model "
            "failure is not an error: the heuristic baselines are written and the "
            "score is still usable. Requires leadpilot:write scope."),
        annotations=destructive("Rescore leads", idempotent=True),
    )
    def rescore_leads(
        strategy_id: str,
        only_unscored: bool = True,
        max_leads: int = 1000,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        # NOT called `limit`: every MCP tool property named `limit` must cap
        # at 50 (tests/mcp/test_read_tools.py), because there it means a PAGE
        # size. This caps how much WORK is done, not how much is returned.
        if not 1 <= max_leads <= 5000:
            raise ToolError("max_leads must be between 1 and 5000")
        with tool_call(scope=scopes.WRITE) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            except HTTPException as exc:
                raise refused(call, "rescore_leads", exc, target_type="strategy",
                              target_id=strategy_uuid) from None
            from sqlalchemy import select  # noqa: PLC0415

            from app.db.models import Lead  # noqa: PLC0415
            from app.services import fpta_scoring, local_business  # noqa: PLC0415

            where = [Lead.strategy_id == strategy_uuid,
                     Lead.status.in_(fpta_scoring.SCORABLE),
                     # Imported customers are consumers: never scored.
                     Lead.source != local_business.CUSTOMER_SOURCE]
            if only_unscored:
                where.append(Lead.fpta_scored_at.is_(None))
            leads = call.db.execute(
                select(Lead).where(*where).limit(max_leads)).scalars().all()
            # SAME GUARDS AS THE REST TWIN. score_leads makes model calls, and
            # neither score_leads nor tool_call opens a usage scope, so
            # without these the account's daily AI cap (M-49) is never armed
            # and the connector is an unmetered way to spend. Sign-up is open
            # (M-1), so that is reachable without a sale.
            _metered_ai(call, "fpta_rescore")
            with usage_meter.user_scope(call.db, call.user.id, "lead_scoring"):
                scored = fpta_scoring.score_leads(call.db, strategy, list(leads))
            audit(call, "rescore_leads", target_type="strategy",
                  target_id=strategy_uuid, outcome="scored",
                  detail=f"scored={scored} only_unscored={only_unscored}")
        return {
            "summary": (f"Rescored {scored} prospect(s) on strategy {strategy_uuid}"
                        + (" (unscored only)." if only_unscored else " (all)."))
                       if scored else
                       ("No prospect needed scoring. With only_unscored=true that "
                        "means every scorable prospect already has a score; pass "
                        "false to rescore them anyway."),
            "strategy_id": str(strategy_uuid),
            "scored": scored,
            "only_unscored": only_unscored,
        }

    @server.tool(
        name="recover_leads",
        title="Recover dropped leads",
        description=(
            "Gives a strategy's recoverable DROPPED leads another pass, instead of "
            "re-sourcing and paying a provider again for leads already bought. "
            "Recovers only leads dropped by a FAILURE -- no domain found, the "
            "domain-lookup provider erred, a domain that did not match the company, "
            "a geography refusal, a missing or mangled contact name, or an email "
            "search that found nothing, or a provider that rejected that one "
            "lead's request. It also re-runs STRANDED leads -- left at 'enriched' "
            "with no email because their pipeline run died (a provider outage) -- "
            "reported separately as `stranded`; they are not filtered by "
            "`reasons`, and a batch still running is never touched. It NEVER touches a lead dropped by a "
            "decision: suppression, this account's exclusion list, a data-subject "
            "objection at the provider, or a duplicate address. An unrecognised "
            "drop reason is left alone too. "
            "`dry_run=true` (the DEFAULT) writes nothing and reports what it would "
            "do, broken down by reason -- call it that way first. Applying it "
            "returns those leads to 'enriched' and re-runs find-emails, verify and "
            "finalize for their batches, so it costs provider calls and every "
            "original limit applies again (spend guard, suppression, exclusions, "
            "and the rule that an automatic 'verified' needs a named role). "
            "Requires leadpilot:write scope."),
        annotations=destructive("Recover dropped leads", idempotent=False),
    )
    def recover_leads(
        strategy_id: str,
        dry_run: bool = True,
        reasons: str = "",
        max_leads: int = 1000,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        # See rescore_leads: `limit` is reserved for page size in MCP tools.
        if not 1 <= max_leads <= 5000:
            raise ToolError("max_leads must be between 1 and 5000")
        wanted = {part.strip() for part in reasons.split(",") if part.strip()} or None
        with tool_call(scope=scopes.WRITE) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            except HTTPException as exc:
                raise refused(call, "recover_leads", exc, target_type="strategy",
                              target_id=strategy_uuid) from None
            from app.services import lead_recovery  # noqa: PLC0415

            survey = lead_recovery.survey(call.db, strategy)
            if not dry_run:
                # Applying re-enqueues find-emails -> verify for every batch,
                # which is paid provider work. A dry run spends nothing and is
                # deliberately not limited, exactly as in the REST handler.
                _metered_ai(call, "lead_recovery")
            try:
                out = lead_recovery.recover(call.db, strategy, reasons=wanted,
                                            limit=max_leads, dry_run=dry_run)
            except ValueError as exc:
                raise ToolError(str(exc)) from None
            if not dry_run:
                audit(call, "recover_leads", target_type="strategy",
                      target_id=strategy_uuid, outcome="recovered",
                      detail=(f"recovered={out['recovered']} stranded={out['stranded']} "
                              f"by_reason={out['by_reason']}"))
        verb = "Would recover" if dry_run else "Recovered"
        return {
            "summary": (
                f"{verb} {out['recovered']} of {survey['dropped_total']} dropped "
                f"lead(s) on strategy {strategy_uuid}, plus {out['stranded']} stranded "
                f"at 'enriched' with no email. "
                f"By reason: {out['by_reason'] or 'none'}. "
                + ("Nothing was written -- call again with dry_run=false to apply."
                   if dry_run else
                   f"Re-running the pipeline for {len(out['batches'])} batch(es).")),
            **out,
            "dropped_total": survey["dropped_total"],
            "not_recoverable": survey["by_reason"]["terminal"],
            "unclassified": survey["by_reason"]["unknown"],
        }

    @server.tool(
        name="update_spend_cap",
        title="Update monthly spend cap",
        description=(
            "Updates the account's monthly AI spend cap (the ceiling that governs "
            "autopilot lead sourcing, enrichment, and scoring). Raising it unblocks "
            "autopilot when it was refused with 'monthly_spend_cap_reached'. "
            "Optionally clears the autopilot retry_after lock on a strategy so the "
            "next run_outbound executes immediately instead of waiting until UTC midnight. "
            "Only the account owner or manager may set the cap. Requires leadpilot:write scope."),
        annotations=destructive("Update monthly spend cap", idempotent=True),
    )
    def update_spend_cap(
        monthly_cap_usd: Annotated[float, Field(gt=0, le=10_000,
                                                description="New monthly cap in USD (e.g. 20.0)")],
        strategy_id: Annotated[str | None, Field(
            description="If provided, also clears the autopilot retry_after lock on this "
                        "strategy so the next advance runs immediately.")] = None,
    ) -> dict[str, Any]:
        from sqlalchemy import select  # noqa: PLC0415

        from app.db.models import AutopilotLaunch  # noqa: PLC0415

        with tool_call(scope=scopes.WRITE) as call:
            old_row = spend_guard.cap_row(call.db, call.user.id)
            old_cap = (old_row.monthly_cap_micros / 1_000_000
                       if old_row and old_row.monthly_cap_micros else None)
            spend_guard.set_cap(call.db, call.user.id,
                                cap_usd=monthly_cap_usd, email_alerts=True,
                                actor_id=call.user.id)
            cleared_strategy = None
            if strategy_id is not None:
                strategy_uuid = parse_id(strategy_id, "strategy_id")
                try:
                    strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
                except HTTPException as exc:
                    raise refused(call, "update_spend_cap", exc, target_type="strategy",
                                  target_id=strategy_uuid) from None
                launch = call.db.execute(
                    select(AutopilotLaunch).where(
                        AutopilotLaunch.strategy_id == strategy.id)
                ).scalar_one_or_none()
                if launch is not None and launch.retry_after is not None:
                    launch.retry_after = None
                    call.db.commit()
                    cleared_strategy = str(strategy_uuid)
            audit(call, "update_spend_cap", target_type="user", target_id=call.user.id,
                  outcome="updated",
                  detail=f"cap ${old_cap} -> ${monthly_cap_usd}")
        summary = (f"Monthly spend cap updated from ${old_cap or 0:.2f} to "
                   f"${monthly_cap_usd:.2f}.")
        if cleared_strategy:
            summary += f" retry_after cleared on strategy {cleared_strategy}."
        return {
            "summary": summary,
            "old_cap_usd": old_cap,
            "new_cap_usd": monthly_cap_usd,
            "retry_after_cleared_for_strategy": cleared_strategy,
        }
