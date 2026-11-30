"""Review-queue tools: list_review_queue, approve_message, reject_message.

These make the send review queue accessible from the connector so Claude can
approve or reject individual messages that the system flagged for human
review (objections detected, deal stalled, VIP contact, tone issue, etc.).

Security posture:
  - approve_message sets message.status = SCHEDULED and scheduled_at = now,
    releasing the message to the next dispatch burst. This is the action that
    was deliberately held out of the v1 connector (CONN-WRITES). It is now
    enabled with full guards: destructiveHint, write scope, audit row.
  - reject_message cancels the message. After a first touch was sent the
    enrollment advances to its next sequence step; when the rejected message
    was the first touch the enrollment is stopped instead. The summary, the
    `outcome` field and the audit row say which. It never sends anything.
  - Both require tenant ownership checked via send_review.queue() / review_for().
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
            "(never sent). If an earlier step of the sequence was sent to this "
            "lead, the sequence advances to the next step and the enrollment "
            "keeps running. If it was the first touch (nothing sent yet), the "
            "enrollment is STOPPED and no follow-up goes out; to fix the copy "
            "instead, use approve_message with an edited subject/body. The "
            "result's `outcome` and summary say which happened. Use "
            "list_review_queue to find pending ids."),
        annotations=destructive("Reject review-queue message", idempotent=False),
    )
    def reject_message(
        review_id: Annotated[str, Field(description="SendReview id from list_review_queue")],
        note: Annotated[str | None, Field(max_length=500,
                                          description="Reason for rejection")] = None,
    ) -> dict[str, Any]:
        review_uuid = parse_id(review_id, "review_id")
        with tool_call(scope=scopes.WRITE) as call:
            review = call.db.get(SendReviewModel, review_uuid)
            if review is None or review.user_id != call.user.id:
                raise refused(call, "reject_message",
                               HTTPException(status_code=404, detail="review not found"),
                               target_type="send_review", target_id=review_uuid)
            try:
                send_review.reject(call.db, review,
                                   actor_user_id=call.user.id,
                                   note=note)
            except HTTPException as exc:
                raise refused(call, "reject_message", exc, target_type="send_review",
                              target_id=review_uuid) from None
            outcome = send_review.reject_outcome(call.db, review)
            # The outcome leads the detail: audit() keeps 300 characters and a
            # long note must not push it out.
            audit(call, "reject_message", target_type="send_review",
                  target_id=review_uuid, outcome="rejected",
                  detail=f"{outcome}: {note}" if note else outcome)
            message_id = str(review.message_id)
        return {
            "summary": f"Review {review_uuid} rejected; {send_review.OUTCOME_TEXT[outcome]}.",
            "review_id": str(review_uuid),
            "message_id": message_id,
            "outcome": outcome,
        }
