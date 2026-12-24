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

WRITE_TOOLS = frozenset({"approve_message", "bulk_approve_messages", "reject_message"})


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
        name="bulk_approve_messages",
        title="Approve many review-queue messages",
        description=(
            "Approves MANY pending review-queue messages in one call, as the "
            "reviewer read them -- no edit. Use it to clear a backlog that "
            "approve_message would need one call per message for. Takes up to "
            f"{send_review.BULK_APPROVE_MAX} review ids from list_review_queue, in ONE "
            "transaction. One bad id never aborts the rest: each id comes back "
            "with its own outcome -- approved, already_decided, not_found, or "
            "tagged_as_spam (stays pending: edit it with approve_message). "
            "Approving decides WHO stops waiting for a human; it never decides "
            "what the send path checks, so suppression, consent, unsubscribe, "
            "the daily send approval and every copy guard still run before "
            "anything transmits. Requires leadpilot:write scope."),
        annotations=destructive("Approve many review-queue messages", idempotent=False),
    )
    def bulk_approve_messages(
        review_ids: Annotated[list[str], Field(
            min_length=1, max_length=send_review.BULK_APPROVE_MAX,
            description=("SendReview ids from list_review_queue, 1-"
                         f"{send_review.BULK_APPROVE_MAX}. Duplicates are counted once."))],
    ) -> dict[str, Any]:
        # Every id is parsed BEFORE anything is approved. A value that is not
        # a uuid is the caller's mistake, not one bad row among good ones, and
        # approving half the call first would leave the caller unable to tell
        # what happened.
        parsed = [parse_id(rid, "review_ids") for rid in review_ids]
        with tool_call(scope=scopes.WRITE) as call:
            # approve_many is the ONE bulk writer and goes through
            # _apply_approval, the single writer of the approved transition.
            # Re-implementing it here is how the connector came to decide
            # reviews the routes refused (MEMORY.md M-93).
            result = send_review.approve_many(
                call.db, call.user.id, parsed, actor_user_id=call.user.id)
            counts = {k: result[k] for k in ("approved", "already_decided", "not_found",
                                             "tagged_as_spam")}
            audit(call, "bulk_approve_messages", target_type="send_review",
                  target_id=None, outcome="approved",
                  detail=("approved={approved} already_decided={already_decided} "
                          "not_found={not_found} tagged_as_spam={tagged_as_spam}").format(**counts))
        return {
            "summary": (f"Approved {counts['approved']} of {result['requested']} "
                        f"review(s); released to the send queue. "
                        f"{counts['already_decided']} already decided, "
                        f"{counts['not_found']} not found, "
                        f"{counts['tagged_as_spam']} still tagged as spam and need an edit."),
            "requested": result["requested"],
            "counts": counts,
            "items": result["items"],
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
                outcome = send_review.reject(call.db, review,
                                             actor_user_id=call.user.id,
                                             note=note)
            except HTTPException as exc:
                raise refused(call, "reject_message", exc, target_type="send_review",
                              target_id=review_uuid) from None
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
