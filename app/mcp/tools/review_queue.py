"""Review-queue tools: list_review_queue, approve_message, reject_message.

These make the send review queue accessible from the connector so Claude can
approve or reject individual messages that the system flagged for human
review (objections detected, deal stalled, VIP contact, tone issue, etc.).

Security posture:
  - approve_message sets message.status = SCHEDULED and scheduled_at = now,
    releasing the message to the next dispatch burst. This is the action that
    was deliberately held out of the v1 connector (CONN-WRITES). It is now
    enabled with full guards: destructiveHint, write scope, audit row.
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
from pydantic import Field

from app.db.models import SendReview as SendReviewModel
from app.mcp import scopes, untrusted
from app.mcp.context import tool_call
from app.mcp.tools import MAX_LIMIT, parse_id, read_only
from app.mcp.tools.campaigns import audit, destructive, refused
from app.services import send_review

WRITE_TOOLS = frozenset({"approve_message", "reject_message"})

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
