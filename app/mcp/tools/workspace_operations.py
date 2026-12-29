"""Workspace operations: multi-workspace strategies, sequences, messages, outbound.

These tools wrap core operations with explicit workspace_id support,
enabling cross-workspace campaigns from a single session.
"""

from __future__ import annotations

from typing import Any, Annotated, Literal

from fastapi import HTTPException
from pydantic import Field

from sqlalchemy import func, select

from app.core.rate_limiting import enforce_rate_limit
from app.db.models import (Lead, LeadStatus, Message, MessageStatus, Product,
                           Sequence, SequenceEnrollment, SequenceStatus, Strategy)
from app.mcp import scopes, untrusted
from app.mcp.context import tool_call, ToolCall
from app.mcp.tools import MAX_LIMIT, iso, parse_id, read_only
from app.mcp.tools.campaigns import require_can_manage_sequences
from app.services import (crm_service, strategy_read, sequence_engine, sequence_launch,
                          autopilot, security_audit)
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

# What the two sequence tools are to `rbac.enforce`: a write on a sequence
# path, so a member holding the `can_manage_sequences` grant passes the coarse
# gate in `tool_call` exactly as they do in the REST API.
SEQUENCE_RBAC_PATH = "/sequences"

WRITE_TOOLS = frozenset({"enroll_leads_in_sequence_cross_workspace",
                          "activate_sequence_in_workspace",
                          "run_outbound_in_workspace",
                          "verify_imported_leads_in_workspace"})


def _as_status(enum_cls, raw: str, field: str):
    """A typo must be refused, not silently return an empty page.

    The broken code passed the raw string to `filter_by(status=...)`, so a
    misspelling read as "no rows of that status" -- indistinguishable from a
    real empty result.
    """
    try:
        return enum_cls(raw)
    except ValueError:
        allowed = ", ".join(sorted(member.value for member in enum_cls))
        raise ToolError(
            f"{field}={raw!r} is not a status. Use one of: {allowed}.") from None


def _owned_messages(user):
    """Every message id this user owns.

    `Message` has NO strategy_id column (M-88 recorded the same mistake in the
    reschedule tool); a message reaches its strategy through its sequence, and
    the strategy reaches its owner through its product -- the one ownership
    path `crm_service.owned_strategy` uses (R-C4).
    """
    return (select(Message.id)
            .join(Sequence, Sequence.id == Message.sequence_id)
            .join(Strategy, Strategy.id == Sequence.strategy_id)
            .join(Product, Product.id == Strategy.product_id)
            .where(Product.user_id == user.id))


def _count(db, stmt) -> int:
    return int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


def register(server) -> None:

    @server.tool(
        name="run_outbound_in_workspace",
        title="Run outbound in workspace",
        description=(
            "Runs the pipeline for one verified, active strategy in any workspace you "
            "can act in, exactly as run_outbound does: starts one lead-sourcing batch "
            "unless one is in flight or it is refused, enrols new verified leads into "
            "the standing sequence, nudges Autopilot and dispatches that strategy's due "
            "messages. Read `summary` and `nothing_happened`. Can start paid sourcing; "
            "rate limited per strategy. Requires leadpilot:write scope."),
        annotations=ToolAnnotations(title="Run outbound in workspace", read_only_hint=False,
                                    destructive_hint=True, idempotent_hint=False,
                                    open_world_hint=False),
    )
    def run_outbound_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
        source: Literal["apollo", "hunter", "dataset"] | None = None,
    ) -> dict[str, Any]:
        from app.mcp.tools.campaigns import run_pipeline_tool  # noqa: PLC0415

        strategy_uuid = parse_id(strategy_id, "strategy_id")
        # scopes.WRITE: this starts paid sourcing, enrols and dispatches. It was
        # registered as a read tool while it raised for every caller.
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id) as call:
            result = run_pipeline_tool(call, "run_outbound_in_workspace", strategy_uuid, source)
        return {**result, "workspace_id": workspace_id}

    @server.tool(
        name="list_sequences_in_workspace",
        title="List sequences in workspace",
        description=(
            "Lists sequences in any workspace, showing status (draft, active, completed), "
            "enrollment count and step count."),
        annotations=read_only("List sequences in workspace"),
    )
    def list_sequences_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        # Was `sequence_engine.list_sequences(...)`, a function that exists
        # nowhere in app/services/, so every caller got `AttributeError` behind
        # the bare "Error executing tool ..." (M-91). This is the same query
        # `sequence_ops.list_sequences` already runs -- newest first, as this
        # tool's own reference entry promises -- rather than a new rule.
        with tool_call(workspace_id=workspace_id) as call:
            crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            rows = call.db.execute(
                select(Sequence).where(Sequence.strategy_id == strategy_uuid)
                .order_by(Sequence.created_at.desc(), Sequence.id)
                .offset(offset).limit(limit)
            ).scalars().all()
            total = call.db.query(Sequence).filter(
                Sequence.strategy_id == strategy_uuid).count()
            # Keyed on this page's own sequence ids, every one of them already
            # under the owned strategy (R-C4), so a neighbouring strategy
            # cannot inflate the count.
            enrolled = dict(call.db.execute(
                select(SequenceEnrollment.sequence_id, func.count())
                .where(SequenceEnrollment.sequence_id.in_([s.id for s in rows]))
                .group_by(SequenceEnrollment.sequence_id)).all())
            items = [
                {
                    "id": str(seq.id),
                    "name": seq.name,
                    "channel": seq.channel.value if seq.channel else None,
                    "status": seq.status.value,
                    "created_at": iso(seq.created_at),
                    # Counted, not guessed: the broken code read
                    # `seq.enrollments_count`, an attribute no model declares,
                    # behind a hasattr that would have reported 0 for every
                    # sequence had the line above it not already raised.
                    "step_count": len(seq.steps),
                    "enrollment_count": enrolled.get(seq.id, 0),
                }
                for seq in rows
            ]

        return {
            "summary": f"{len(items)} of {total} sequences in workspace {workspace_id}.",
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(items) < total,
            "items": items,
        }

    @server.tool(
        name="get_leads_in_workspace",
        title="Get leads in workspace",
        description=(
            "Lists leads from a strategy in any workspace, showing status (verified, "
            "flagged, dropped, enriched), booking likelihood and email."),
        annotations=read_only("Get leads in workspace"),
    )
    def get_leads_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
        status: Annotated[str | None, Field(
            description="Filter by status: verified, flagged, dropped, enriched, etc"
        )] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        wanted = _as_status(LeadStatus, status, "status") if status else None
        with tool_call(workspace_id=workspace_id) as call:
            # 404s for another tenant's id before any row is read (R-C4).
            crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            # owned_leads_select is the single place lead tenant scoping is
            # expressed; it joins strategies -> products -> user.
            stmt = crm_service.owned_leads_select(call.user, strategy_uuid)
            if wanted is not None:
                stmt = stmt.where(Lead.status == wanted)

            total = _count(call.db, stmt)
            leads = call.db.scalars(
                stmt.order_by(Lead.fpta_overall.desc().nullslast(), Lead.id)
                .offset(offset).limit(limit)).all()

        items = []
        for lead in leads:
            items.append({
                "id": str(lead.id),
                "name": lead.full_name if hasattr(lead, 'full_name') else None,
                "company": lead.company if hasattr(lead, 'company') else None,
                "email": lead.email,
                "status": lead.status.value if hasattr(lead.status, 'value') else str(lead.status),
                "ai_booking_likelihood": lead.ai_booking_likelihood if hasattr(lead, 'ai_booking_likelihood') else None,
            })

        has_more = offset + len(items) < total
        return {
            "summary": f"{len(items)} of {total} leads in workspace {workspace_id}.",
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
            "items": items,
        }

    @server.tool(
        name="list_messages_in_workspace",
        title="List messages in workspace",
        description=(
            "Lists messages from a strategy in any workspace, with status "
            "(sent, scheduled, awaiting_review, failed, etc)."),
        annotations=read_only("List messages in workspace"),
    )
    def list_messages_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
        status: Annotated[str | None, Field(
            description="Filter by status: sent, scheduled, awaiting_review, failed, etc"
        )] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        strategy_uuid = parse_id(strategy_id, "strategy_id")
        wanted = _as_status(MessageStatus, status, "status") if status else None
        with tool_call(workspace_id=workspace_id) as call:
            crm_service.owned_strategy(call.db, strategy_uuid, call.user)
            # Messages carry sequence_id, not strategy_id: reach the strategy
            # through the sequence that owns the message.
            stmt = (select(Message)
                    .join(Sequence, Sequence.id == Message.sequence_id)
                    .where(Sequence.strategy_id == strategy_uuid))
            if wanted is not None:
                stmt = stmt.where(Message.status == wanted)

            total = _count(call.db, stmt)
            messages = call.db.scalars(
                stmt.order_by(Message.created_at.desc(), Message.id)
                .offset(offset).limit(limit)).all()

        items = []
        for msg in messages:
            items.append({
                "id": str(msg.id),
                "lead_id": str(msg.lead_id) if hasattr(msg, 'lead_id') else None,
                "sequence_id": str(msg.sequence_id) if hasattr(msg, 'sequence_id') else None,
                "status": msg.status.value if hasattr(msg.status, 'value') else str(msg.status),
                "scheduled_at": iso(msg.scheduled_at) if hasattr(msg, 'scheduled_at') else None,
                "sent_at": iso(msg.sent_at) if hasattr(msg, 'sent_at') else None,
                "channel": msg.channel.value if hasattr(msg.channel, 'value') else str(msg.channel),
            })

        has_more = offset + len(items) < total
        return {
            "summary": f"{len(items)} of {total} messages in workspace {workspace_id} (status={status or 'any'}).",
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
            "items": items,
        }

    @server.tool(
        name="workspace_summary",
        title="Workspace summary",
        description=(
            "Returns a summary of a workspace: strategies count, total leads and "
            "sent/scheduled/awaiting-review message counts, all scoped to the "
            "workspace owner. Does not report spend."),
        annotations=read_only("Workspace summary"),
    )
    def workspace_summary(
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces"
        )],
    ) -> dict[str, Any]:
        with tool_call(workspace_id=workspace_id) as call:
            # R-C4. Every count below is scoped to this workspace's owner.
            # The broken version counted Lead and the messages table with NO
            # owner filter at all, and Strategy by a `user_id` column that
            # Strategy does not have -- so a working version of it would have
            # reported every account on the deployment.
            strategies = _count(call.db, (
                select(Strategy.id)
                .join(Product, Product.id == Strategy.product_id)
                .where(Product.user_id == call.user.id)))

            leads = _count(call.db, crm_service.owned_leads_select(call.user))

            owned = _owned_messages(call.user)
            sent = _count(call.db, owned.where(Message.status == MessageStatus.SENT))
            scheduled = _count(call.db, owned.where(
                Message.status == MessageStatus.SCHEDULED))
            awaiting_review = _count(call.db, owned.where(
                Message.status == MessageStatus.AWAITING_REVIEW))

        return {
            "summary": f"Workspace {workspace_id} summary.",
            "workspace_id": workspace_id,
            "strategies_count": strategies,
            "leads_total": leads,
            "messages": {
                "sent": sent,
                "scheduled": scheduled,
                "awaiting_review": awaiting_review,
                "total": sent + scheduled + awaiting_review,
            },
        }

    @server.tool(
        name="verify_imported_leads_in_workspace",
        title="Verify imported leads in workspace",
        description=(
            "Declares a strategy's own bulk-imported (CSV-uploaded) leads VERIFIED, in any "
            "workspace you can act in. dry_run defaults to true and only counts what would "
            "change. To apply, pass dry_run=false with the reason and the expected_count from "
            "the preview; it is refused if the eligible count has changed since. The result "
            "counts leads with no clean verifier verdict (without_clean_verdict): confirm "
            "those knowingly. Sourced and dataset leads are never affected. "
            "Requires leadpilot:write scope."),
        annotations=ToolAnnotations(title="Verify imported leads in workspace",
                                    read_only_hint=False, destructive_hint=True,
                                    idempotent_hint=False, open_world_hint=False),
    )
    def verify_imported_leads_in_workspace(
        strategy_id: str,
        workspace_id: Annotated[str, Field(description="Workspace id from list_workplaces")],
        dry_run: bool = True,
        reason: str | None = None,
        expected_count: Annotated[int | None, Field(ge=0)] = None,
    ) -> dict[str, Any]:
        from app.services import bulk_verify_imported  # noqa: PLC0415

        strategy_uuid = parse_id(strategy_id, "strategy_id")
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id) as call:
            try:
                strategy = crm_service.owned_strategy(call.db, strategy_uuid, call.user)
                if dry_run:
                    report = bulk_verify_imported.preview(call.db, strategy.id).as_dict()
                    return {"dry_run": True, "workspace_id": workspace_id, **report,
                            "summary": (f"{report['eligible']} imported lead(s) would be "
                                        "verified. Nothing changed.")}
                if expected_count is None:
                    raise ToolError(
                        "expected_count is required to apply: preview with dry_run=true "
                        "and pass the eligible count you were shown.")
                result = bulk_verify_imported.apply(
                    call.db, strategy, reason=reason or "", expected_count=expected_count,
                    owner_id=bulk_verify_imported.owner_of(call.db, strategy) or call.user.id)
            except HTTPException as exc:
                raise refused(call, "verify_imported_leads_in_workspace", exc,
                              target_type="strategy", target_id=strategy_uuid) from None

            audit(call, "verify_imported_leads_in_workspace", target_type="strategy",
                  target_id=strategy_uuid, outcome="verified",
                  detail=f"count={result['verified']}, workspace={workspace_id}")

        return {"dry_run": False, "workspace_id": workspace_id, **result,
                "summary": f"Verified {result['verified']} imported lead(s)."}

    # ===== WRITE TOOLS: Cross-workspace enrollment and activation =====

    def destructive(title: str, *, idempotent: bool) -> ToolAnnotations:
        return ToolAnnotations(title=title, read_only_hint=False, destructive_hint=True,
                               idempotent_hint=idempotent, open_world_hint=False)

    def audit(call: ToolCall, tool: str, *, target_type: str, target_id, outcome: str,
              detail: str | None = None) -> None:
        """One security_audit_events row per call (CONN-AUDIT). `user_id` is
        the real signed-in person (`call.actor`), not the workspace owner
        `call.user` -- otherwise a cross-workspace write is logged as the
        owner's own act (sequence-permissions). Matches campaigns.audit();
        kept as its own copy rather than imported, to avoid a bigger merge."""
        details = {"actor_channel": "mcp", "oauth_client_id": call.token.client_id,
                   "outcome": outcome}
        if detail:
            details["detail"] = detail[:300]
        security_audit.record(call.db, action="mcp." + tool,
                              user_id=(call.actor or call.user).id, owner_user_id=call.user.id,
                              target_type=target_type, target_id=target_id, details=details)
        call.db.commit()

    def refused(call: ToolCall, tool: str, exc: HTTPException, *, target_type: str,
                target_id) -> HTTPException:
        call.db.rollback()
        audit(call, tool, target_type=target_type, target_id=target_id,
              outcome=f"refused_{exc.status_code}", detail=str(exc.detail)[:200])
        return exc

    @server.tool(
        name="enroll_leads_in_sequence_cross_workspace",
        title="Enroll leads in sequence (cross-workspace)",
        description=(
            "Enrolls verified leads from any workspace into a sequence (from any workspace), "
            "scheduling their first step message. Only 'verified' status leads can be enrolled. "
            "Idempotent: already-enrolled leads are skipped. Requires leadpilot:write scope."),
        annotations=destructive("Enroll leads in sequence", idempotent=True),
    )
    def enroll_leads_in_sequence_cross_workspace(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces")],
    ) -> dict[str, Any]:
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id,
                       rbac_path=SEQUENCE_RBAC_PATH) as call:
            try:
                # tool_call() used to discard the caller's role, so any
                # write-scoped token could enroll regardless (sequence-permissions).
                require_can_manage_sequences(call, "enroll_leads_in_sequence_cross_workspace",
                                             target_id=sequence_uuid)

                # Get sequence and verify ownership in this workspace
                seq = call.db.get(Sequence, sequence_uuid)
                if seq is None:
                    raise HTTPException(status_code=404, detail="sequence not found")

                # Verify the sequence's strategy is owned by the user
                crm_service.owned_strategy(call.db, seq.strategy_id, call.user)

                # Same launch gate the REST route applies (sequence-permissions).
                sequence_launch.launch_checks(call.db, seq)

                # Enroll verified leads
                skipped: dict[str, int] = {}
                enrolled = sequence_engine.enroll_leads(call.db, seq, skipped=skipped)
            except (ValueError, HTTPException) as exc:
                if isinstance(exc, ValueError):
                    raise ToolError(str(exc)) from None
                raise refused(call, "enroll_leads_in_sequence_cross_workspace", exc,
                              target_type="sequence", target_id=sequence_uuid) from None

            audit(call, "enroll_leads_in_sequence_cross_workspace", target_type="sequence",
                  target_id=sequence_uuid, outcome="enrolled",
                  detail=f"count={enrolled}, workspace={workspace_id}")

        return {
            "summary": f"Enrolled {enrolled} lead(s) in sequence {sequence_uuid}.",
            "sequence_id": str(sequence_uuid),
            "workspace_id": workspace_id,
            "enrolled": enrolled,
            **({"skipped": skipped} if skipped else {}),
        }

    @server.tool(
        name="activate_sequence_in_workspace",
        title="Activate sequence (cross-workspace)",
        description=(
            "Activates a sequence in any workspace, launching it for all enrolled leads. "
            "If DRAFT or PENDING_APPROVAL, moves to ACTIVE. Messages start generating immediately. "
            "Requires leadpilot:write scope."),
        annotations=destructive("Activate sequence", idempotent=False),
    )
    def activate_sequence_in_workspace(
        sequence_id: Annotated[str, Field(description="Sequence UUID from list_sequences")],
        workspace_id: Annotated[str, Field(
            description="Workspace id from list_workplaces")],
    ) -> dict[str, Any]:
        sequence_uuid = parse_id(sequence_id, "sequence_id")
        with tool_call(scope=scopes.WRITE, workspace_id=workspace_id,
                       rbac_path=SEQUENCE_RBAC_PATH) as call:
            try:
                from datetime import datetime, timezone  # noqa: PLC0415

                require_can_manage_sequences(call, "activate_sequence_in_workspace",
                                             target_id=sequence_uuid)

                # Get sequence and verify ownership
                sequence = call.db.get(Sequence, sequence_uuid)
                if sequence is None:
                    raise HTTPException(status_code=404, detail="sequence not found")

                crm_service.owned_strategy(call.db, sequence.strategy_id, call.user)

                old_status = sequence.status

                # Already active
                if sequence.status == SequenceStatus.ACTIVE:
                    return {
                        "summary": f"Sequence '{sequence.name}' is already ACTIVE.",
                        "sequence_id": str(sequence_uuid),
                        "workspace_id": workspace_id,
                        "status": sequence.status.value,
                    }

                # Can only activate DRAFT or PENDING_APPROVAL
                if sequence.status not in (SequenceStatus.DRAFT, SequenceStatus.PENDING_APPROVAL):
                    raise HTTPException(
                        status_code=409,
                        detail={"error": "cannot_activate",
                               "message": f"Status is {sequence.status.value}"})

                # Same launch gate the REST route applies (sequence-permissions).
                sequence_launch.launch_checks(call.db, sequence)

                # Activate
                sequence.status = SequenceStatus.ACTIVE
                sequence.approved_at = datetime.now(timezone.utc)
                call.db.add(sequence)
                call.db.flush()

            except HTTPException as exc:
                raise refused(call, "activate_sequence_in_workspace", exc,
                              target_type="sequence", target_id=sequence_uuid) from None

            audit(call, "activate_sequence_in_workspace", target_type="sequence",
                  target_id=sequence_uuid, outcome="activated",
                  detail=f"{old_status.value}->ACTIVE, workspace={workspace_id}")

        return {
            "summary": f"Sequence '{sequence.name}' activated and ready to send.",
            "sequence_id": str(sequence_uuid),
            "workspace_id": workspace_id,
            "status": "active",
            "previous_status": old_status.value,
        }
