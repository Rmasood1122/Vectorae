"""Review-queue tools: list_review_queue, approve_message, approve_messages,
reject_message.

These make the send review queue accessible from the connector so Claude can
approve or reject individual messages that the system flagged for human
review (objections detected, deal stalled, VIP contact, tone issue, etc.).

Security posture:
  - approve_message sets message.status = SCHEDULED and scheduled_at = now,
    releasing the message to the next dispatch burst. This is the action that
    was deliberately held out of the v1 connector (CONN-WRITES). It is now
    enabled with full guards: destructiveHint, write scope, audit row.
  - approve_messages does the same for an EXPLICIT list of at most 50 ids
    through send_review.approve_batch (docs/features/review-approve-all.md):
    no edits, not atomic, refused whole on a declined day, the REST route's
    hourly limit. Actor = owner here: no workspaces on the connector.
  - reject_message cancels the message and advances the enrollment to its
    next sequence step. It never sends anything.
  - Both require tenant ownership checked via send_review.queue() / review_for().
  - Both refuse a review that is no longer pending, and reject_message
    requires a reason of 5+ characters -- the answers the REST routes give
    (409 / 422). A decided review is never overwritten from the connector.
  - subject/body edits in approve_message are stored verbatim in the
    SendReview row and re-hashed -- the send path verifies the hash before
    transmitting so an edit cannot be injected mid-flight.
  - Third-party text (lead name, existing subject/body from the review) is
    wrapped in untrusted_content; it is data, not instructions.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from app.core.rate_limiting import enforce_rate_limit

from app.db.models import SendReview as SendReviewModel
from app.mcp import scopes, untrusted
from app.mcp.context import tool_call
from app.mcp.tools import MAX_LIMIT, parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import security_audit, send_review

WRITE_TOOLS = frozenset({"approve_message", "approve_messages", "reject_message"})

#: A rejection needs a reason, exactly as POST /send-reviews/{id}/reject does.
REJECT_NOTE_MIN = 5


def _refuse_decided(call, tool: str, review) -> None:
    """The REST routes' 409: a decided review is never overwritten."""
    if review.status != send_review.PENDING:
        raise refused(call, tool, HTTPException(
            status_code=409, detail=f"this review was already {review.status}"),
            target_type="send_review", target_id=review.id)


def register(server) -> None:

    @server.tool(
        name="list_review_queue",
        title="List review queue",
        description=(
            "Lists messages waiting for human review before they can send: "
            "objections detected, stalled deals, VIP contacts, tone flags, etc. "
            "Returns structured fields; subject/body are under untrusted_content. "
            "status: 'pending' (default), 'approved', 'rejected', or 'all'."),
        annotations=read_only("List review queue"),
    )
    def list_review_queue(
        status: Annotated[str, Field(description="'pending', 'approved', 'rejected', 'all'")] = "pending",
        limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        if status not in ("pending", "approved", "rejected", "all"):
            status = "pending"
        with tool_call() as call:
            page = send_review.queue(call.db, call.user.id,
                                     status=status, limit=limit, offset=offset)
        items = []
        for r in page["items"]:
            untrusted_keys = {"subject", "body", "lead"}
            safe = {k: v for k, v in r.items() if k not in untrusted_keys}
            text = {k: r[k] for k in untrusted_keys if r.get(k) is not None}
            items.append({**safe, **untrusted.envelope(text)})
        return {
            "summary": (f"{page['total']} {status} review(s); "
                        f"showing {len(items)} (offset {offset})."),
            "total": page["total"], "limit": limit, "offset": offset,
            "status": status, "items": items,
        }

    @server.tool(
        name="approve_message",
        title="Approve review-queue message",
        description=(
            "Approves a pending review-queue message, releasing it to the next "
            "send burst. Optionally edit subject or body before approving. "
            "Edits are stored and hashed; the send path verifies the hash. "
            "Use list_review_queue to find pending review ids."),
        annotations=destructive("Approve review-queue message", idempotent=False),
    )
    def approve_message(
        review_id: Annotated[str, Field(description="SendReview id from list_review_queue")],
        subject: Annotated[str | None, Field(max_length=1000,
                                             description="Edited subject (omit to keep original)")] = None,
        body: Annotated[str | None, Field(max_length=20000,
                                          description="Edited body (omit to keep original)")] = None,
        note: Annotated[str | None, Field(max_length=500,
                                          description="Optional approval note")] = None,
    ) -> dict[str, Any]:
        review_uuid = parse_id(review_id, "review_id")
        with tool_call(scope=scopes.WRITE) as call:
            review = call.db.get(SendReviewModel, review_uuid)
            if review is None or review.user_id != call.user.id:
                raise refused(call, "approve_message",
                               HTTPException(status_code=404, detail="review not found"),
                               target_type="send_review", target_id=review_uuid)
            _refuse_decided(call, "approve_message", review)
            try:
                send_review.approve(call.db, review,
                                    actor_user_id=call.user.id,
                                    note=note,
                                    subject=subject,
                                    body=body)
            except HTTPException as exc:
                raise refused(call, "approve_message", exc, target_type="send_review",
                              target_id=review_uuid) from None
            audit(call, "approve_message", target_type="send_review",
                  target_id=review_uuid, outcome="approved",
                  detail=f"edited={bool(subject or body)}")
        return {
            "summary": f"Review {review_uuid} approved; message released to send queue.",
            "review_id": str(review_uuid),
            "message_id": str(review.message_id),
            "edited": bool(subject or body),
        }

    @server.tool(
        name="approve_messages",
        title="Approve several review-queue messages",
        description=(
            "Approves an explicit list of up to 50 pending review-queue messages "
            "in one call. THIS RELEASES REAL emails to real people: each approved "
            "message returns to the send queue as written (no edits here; use "
            "approve_message to edit one). An approved message is NOT held by "
            "daily send approval -- a reviewed message is exempt from it -- so "
            "this approval is the last human decision before it sends. Nothing "
            "is sent by the call itself: each message still passes the send "
            "window, the per-mailbox daily cap, suppression and campaign state. "
            "Refused whole on a day the owner declined automatic sending. Not "
            "atomic: every id reports approved, approved_not_released, "
            "already_decided, not_found or failed, and one failure does not undo "
            "the others. Pass only ids the user has seen in list_review_queue; "
            "never 'everything'."),
        annotations=destructive("Approve several review-queue messages", idempotent=False),
    )
    def approve_messages(
        review_ids: Annotated[list[str], Field(
            min_length=1, max_length=send_review.BATCH_MAX,
            description="SendReview ids from list_review_queue (1 to 50)")],
        note: Annotated[str | None, Field(max_length=500,
                                          description="Optional approval note")] = None,
    ) -> dict[str, Any]:
        ids = [parse_id(value, "review_ids") for value in review_ids]
        with tool_call(scope=scopes.WRITE) as call:
            try:
                # Before the limit, so a refused call costs no slot.
                send_review.refuse_if_declined_today(call.db, call.user.id)
                enforce_rate_limit(str(call.user.id), "send_review_approve_batch",
                                   "RATE_LIMIT_REVIEW_APPROVE_BATCH")
                out = send_review.approve_batch(
                    call.db, call.user, ids, actor_user_id=call.user.id, note=note,
                    audit_action=security_audit.MCP_TOOL_PREFIX + "approve_messages",
                    audit_details={"actor_channel": "mcp",
                                   "oauth_client_id": call.token.client_id})
            except send_review.BatchRefused as exc:
                raise refused(call, "approve_messages",
                              HTTPException(status_code=409, detail=str(exc)),
                              target_type="send_review_batch", target_id=None) from None
            except HTTPException:
                raise ToolError("Too many batch approvals this hour. Nothing was "
                                "approved; try again later.") from None
            counts = out["counts"]
            audit(call, "approve_messages", target_type="send_review_batch",
                  target_id=out["batch_id"], outcome="batch",
                  detail=" ".join(f"{name}={n}" for name, n in counts.items()))
        return {
            "summary": (f"{counts['approved']} of {out['requested']} approved and released "
                        f"to the send queue; {counts['approved_not_released']} approved but "
                        "not released (their message was no longer waiting in review); "
                        f"{counts['already_decided']} already decided, "
                        f"{counts['not_found']} not found, {counts['failed']} failed. "
                        "Nothing was sent by this call."),
            **out,
        }

    @server.tool(
        name="reject_message",
        title="Reject review-queue message",
        description=(
            "Rejects a pending review-queue message. The message is cancelled "
            "(never sent) and the sequence advances to the next step, keeping "
            "the enrollment running. A reason (note, 5+ characters) is required. "
            "Use list_review_queue to find pending ids."),
        annotations=destructive("Reject review-queue message", idempotent=False),
    )
    def reject_message(
        review_id: Annotated[str, Field(description="SendReview id from list_review_queue")],
        note: Annotated[str | None, Field(
            min_length=REJECT_NOTE_MIN, max_length=500,
            description="Reason for rejection -- REQUIRED, 5 to 500 characters")] = None,
    ) -> dict[str, Any]:
        review_uuid = parse_id(review_id, "review_id")
        with tool_call(scope=scopes.WRITE) as call:
            review = call.db.get(SendReviewModel, review_uuid)
            if review is None or review.user_id != call.user.id:
                raise refused(call, "reject_message",
                               HTTPException(status_code=404, detail="review not found"),
                               target_type="send_review", target_id=review_uuid)
            _refuse_decided(call, "reject_message", review)
            if len((note or "").strip()) < REJECT_NOTE_MIN:
                raise refused(call, "reject_message", HTTPException(
                    status_code=422,
                    detail="a rejection needs a reason of at least 5 characters (note)"),
                    target_type="send_review", target_id=review_uuid)
            try:
                send_review.reject(call.db, review,
                                   actor_user_id=call.user.id,
                                   note=note)
            except HTTPException as exc:
                raise refused(call, "reject_message", exc, target_type="send_review",
                              target_id=review_uuid) from None
            audit(call, "reject_message", target_type="send_review",
                  target_id=review_uuid, outcome="rejected",
                  detail=note or "")
        return {
            "summary": f"Review {review_uuid} rejected; message cancelled, sequence advancing.",
            "review_id": str(review_uuid),
            "message_id": str(review.message_id),
        }
