"""Human review queue for high-risk sends (Part 1, Feature 5).

GET  /send-reviews                 the queue, oldest first
GET  /send-reviews/count           the pending count (for the nav badge)
GET  /send-reviews/{id}            one held message, with its triggers
POST /send-reviews/{id}/approve    send it — optionally with an edit
POST /send-reviews/{id}/reject     never send it; a reason is required
POST /send-reviews/bulk-approve    approve many at once, as-is (no edit)
POST /send-reviews/vip-pause       switch the executive hold off for 1-7 days, or back on (0)

These are new paths. `/sequences/{id}/review*` (Feature A7) reviews a
sequence's CONTENT before launch and is untouched; this reviews one MESSAGE at
send time, for reasons no pre-launch review could know.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import SendReview, User
from app.services import security_audit, send_review

router = APIRouter(tags=["send-reviews"])


class ApproveIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)
    #: A reviewer may fix the copy instead of rejecting it — the whole point of
    #: a human gate is that the human can improve the message, not only veto it.
    subject: str | None = Field(default=None, max_length=500)
    body: str | None = None
    #: Send it from this mailbox instead of the one it was written for.
    sender_account_id: uuid.UUID | None = None


class BulkApproveIn(BaseModel):
    #: Explicit ids, not a filter: the reviewer scopes what they are approving.
    #: `GET /send-reviews` returns the ids, so clearing a backlog is page,
    #: approve, repeat. Capped because one call must not do unbounded work.
    review_ids: list[uuid.UUID] = Field(min_length=1,
                                        max_length=send_review.BULK_APPROVE_MAX)


class VipPauseIn(BaseModel):
    #: 0 switches the hold back on now.
    days: int = Field(ge=0, le=send_review.VIP_PAUSE_MAX_DAYS)


class RejectIn(BaseModel):
    #: Required, and long enough to be a reason rather than a shrug. A
    #: rejected message is never sent; the next person to read the queue needs
    #: to know why, and so does the campaign post-mortem.
    note: str = Field(min_length=5, max_length=500)


def _owned(db: Session, review_id: uuid.UUID, current_user: User) -> SendReview:
    """404 rather than 403 for another account's review, so its existence
    cannot be probed."""
    review = db.get(SendReview, review_id)
    if review is None or review.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="review not found")
    return review


@router.get("/send-reviews")
def list_send_reviews(
    status: str = Query(default=send_review.PENDING,
                        pattern="^(pending|approved|rejected|all)$"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Oldest first — a queue, not a feed. The message that has been waiting
    longest is the one most at risk of going stale."""
    return send_review.queue(db, current_user.id, status=status, limit=limit, offset=offset)


@router.get("/send-reviews/count")
def count_send_reviews(db: Session = Depends(get_db),
                       current_user: User = Depends(get_current_user)) -> dict:
    """Cheap enough for the nav badge to poll."""
    return {"pending": send_review.pending_count(db, current_user.id)}


@router.post("/send-reviews/bulk-approve")
def bulk_approve_send_reviews(body: BulkApproveIn,
                              db: Session = Depends(get_db),
                              current_user: User = Depends(get_current_user)) -> dict:
    """Approve many held messages at once, as the reviewer read them.

    The queue's only decision route was one message per call, and when the ICP
    IS executives every message queues -- a queue nobody can finish. This
    takes no edit (editing is per-message) and decides only WHO stops waiting
    for a human: each approved message goes back to SCHEDULED and still leaves
    through the ordinary dispatch path, so suppression, consent, unsubscribe,
    the daily send approval and every copy guard run unchanged (R-L1).

    Answers 200 with a per-id outcome. Another account's id, and one that does
    not exist, both report `not_found` -- never distinguished, so a review's
    existence cannot be probed. An already-decided id reports
    `already_decided` instead of being re-approved, and never aborts the rest.
    """
    enforce_rate_limit(str(current_user.id), "send_review_decision", "RATE_LIMIT_CRM_WRITE")
    return send_review.approve_many(db, current_user.id, body.review_ids,
                                    actor_user_id=current_user.id)


@router.post("/send-reviews/vip-pause")
def pause_vip_hold(body: VipPauseIn, request: Request, db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)) -> dict:
    """Stop holding emails to executives for this account for `days` days.

    It comes back on by itself. The other review reasons, and every check in
    the send path, are unaffected (R-L1)."""
    enforce_rate_limit(str(current_user.id), "send_review_decision", "RATE_LIMIT_CRM_WRITE")
    until = send_review.pause_vip_hold(db, current_user, body.days)
    actor = getattr(request.state, "actor", None) or current_user
    security_audit.record(
        db, request=request, user_id=actor.id, owner_user_id=current_user.id,
        action=(security_audit.SEND_REVIEW_VIP_PAUSED if until
                else security_audit.SEND_REVIEW_VIP_RESUMED),
        target_type="user", target_id=current_user.id, details={"days": body.days})
    db.commit()
    return {"vip_hold_paused_until": until.isoformat() if until else None}


@router.get("/send-reviews/{review_id}")
def get_send_review(review_id: uuid.UUID, db: Session = Depends(get_db),
                    current_user: User = Depends(get_current_user)) -> dict:
    return send_review.review_out(db, _owned(db, review_id, current_user))


@router.post("/send-reviews/{review_id}/approve")
def approve_send_review(review_id: uuid.UUID, body: ApproveIn,
                        db: Session = Depends(get_db),
                        current_user: User = Depends(get_current_user)) -> dict:
    """Approve and return the message to the send queue.

    An edit re-hashes the approved copy, so what the reviewer read and changed
    is exactly what the send path checks against before transmitting."""
    enforce_rate_limit(str(current_user.id), "send_review_decision", "RATE_LIMIT_CRM_WRITE")
    review = _owned(db, review_id, current_user)   # the service answers 409 if decided
    send_review.approve(db, review, actor_user_id=current_user.id, note=body.note,
                        subject=body.subject, body=body.body,
                        sender_account_id=body.sender_account_id)
    return send_review.review_out(db, review)


@router.post("/send-reviews/{review_id}/reject")
def reject_send_review(review_id: uuid.UUID, body: RejectIn,
                       db: Session = Depends(get_db),
                       current_user: User = Depends(get_current_user)) -> dict:
    """Never send this message.

    The message is cancelled. After a first touch was sent the enrollment
    keeps running and the sequence advances; when the rejected message WAS the
    first touch the enrollment is stopped, so no follow-up goes to someone who
    was never written to. `reject_outcome` in the response says which."""
    enforce_rate_limit(str(current_user.id), "send_review_decision", "RATE_LIMIT_CRM_WRITE")
    review = _owned(db, review_id, current_user)   # the service answers 409 if decided
    outcome = send_review.reject(db, review, actor_user_id=current_user.id, note=body.note)
    return send_review.review_out(db, review, reject_outcome=outcome)
