"""Delivery notices API: explain a group of emails that did not arrive.

    GET    /delivery-notices/candidates            emails to choose from
    GET    /delivery-notices                       the notices
    POST   /delivery-notices                       create one, or count first (dry_run)
    PATCH  /delivery-notices/{id}                  title, note, cause
    DELETE /delivery-notices/{id}                  the emails count as before
    DELETE /delivery-notices/{id}/messages/{mid}   take one email out

A notice changes reporting only (app/services/delivery_notices.py). Workspace
roles come from app/services/rbac.py: a viewer reads, and an SDR may not delete.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import User
from app.services import delivery_notices as notices

router = APIRouter(prefix="/delivery-notices", tags=["delivery-notices"])

READ_WINDOW_SECONDS = 60        # RATE_LIMIT_GET is a per-minute limit

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                         max_length=notices.TITLE_MAX)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                        max_length=notices.NOTE_MAX)]
Cause = Literal["sender_blocked", "wrong_address", "provider_limit", "content_blocked", "other"]
Status = Literal["sent", "bounced", "rejected_downstream", "failed"]
#: Three characters, so a stray letter cannot select every mailbox.
Host = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)]
When = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=40)]


class NoticeFilter(BaseModel):
    """Dates are 2026-12-01 (whole days in the account's time zone, both ends
    included) or a full timestamp."""

    model_config = ConfigDict(extra="forbid")

    sending_host_contains: Host | None = None
    mailbox_domain: Host | None = None
    sent_from: When
    sent_to: When
    statuses: list[Status] = Field(default_factory=lambda: list(notices.STATUSES),
                                   min_length=1, max_length=len(notices.STATUSES))


class NoticeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    note: Note
    cause: Cause
    message_ids: list[uuid.UUID] | None = Field(default=None, min_length=1,
                                                max_length=notices.MAX_MESSAGE_IDS)
    filter: NoticeFilter | None = None
    dry_run: bool


class NoticePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    note: Note | None = None
    cause: Cause | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> "NoticePatch":
        if not self.model_fields_set or any(
                getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("send at least one of title, note and cause, and no null")
        return self


def _refused(exc: notices.NoticeError) -> HTTPException:
    return HTTPException(status_code=exc.status,
                         detail={"error": exc.code, "message": exc.message})


def _limit_reads(user: User, scope: str) -> None:
    enforce_rate_limit(str(user.id), scope, "RATE_LIMIT_GET", READ_WINDOW_SECONDS)


# Declared before /{notice_id}, or "candidates" would be read as an id.
@router.get("/candidates")
def candidates(sending_host_contains: Host | None = Query(default=None),
               mailbox_domain: Host | None = Query(default=None),
               sent_from: When | None = Query(default=None),
               sent_to: When | None = Query(default=None),
               statuses: list[Status] | None = Query(default=None, max_length=4),
               limit: int = Query(default=50, ge=1, le=notices.MAX_PAGE),
               offset: int = Query(default=0, ge=0),
               db: Session = Depends(get_db),
               current_user: User = Depends(get_current_user)) -> dict:
    """Emails that can go in a notice, newest first, with the mailbox of each."""
    _limit_reads(current_user, "delivery_notice_candidates")
    try:
        return notices.candidates(db, current_user.id, limit=limit, offset=offset,
                                  host=sending_host_contains, domain=mailbox_domain,
                                  sent_from=sent_from, sent_to=sent_to, statuses=statuses)
    except notices.NoticeError as exc:
        raise _refused(exc) from None


@router.get("")
def list_notices(limit: int = Query(default=50, ge=1, le=notices.MAX_PAGE),
                 offset: int = Query(default=0, ge=0), db: Session = Depends(get_db),
                 current_user: User = Depends(get_current_user)) -> dict:
    _limit_reads(current_user, "delivery_notices")
    return notices.listing(db, current_user.id, limit=limit, offset=offset)


@router.post("")
def create_notice(body: NoticeIn, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    """`dry_run: true` counts and saves nothing. Emails already in a notice are
    never added twice; when nothing is left to add, no notice is made."""
    _limit_reads(current_user, "delivery_notice_create")
    if (body.message_ids is None) == (body.filter is None):
        raise HTTPException(status_code=422, detail={
            "error": "delivery_notice_selection_invalid",
            "message": "Send exactly one of message_ids and filter."})
    chosen = None
    if body.filter is not None:
        chosen = {"host": body.filter.sending_host_contains,
                  "domain": body.filter.mailbox_domain, "sent_from": body.filter.sent_from,
                  "sent_to": body.filter.sent_to, "statuses": body.filter.statuses}
    try:
        return notices.create(db, current_user.id, title=body.title, note=body.note,
                              cause=body.cause, message_ids=body.message_ids, filters=chosen,
                              dry_run=body.dry_run)
    except notices.NoticeError as exc:
        raise _refused(exc) from None


@router.patch("/{notice_id}")
def change_notice(notice_id: uuid.UUID, body: NoticePatch, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    try:
        return notices.update(db, current_user.id, notice_id,
                              body.model_dump(exclude_unset=True))
    except notices.NoticeError as exc:
        raise _refused(exc) from None


@router.delete("/{notice_id}")
def delete_notice(notice_id: uuid.UUID, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)) -> dict:
    try:
        return notices.remove(db, current_user.id, notice_id)
    except notices.NoticeError as exc:
        raise _refused(exc) from None


@router.delete("/{notice_id}/messages/{message_id}")
def remove_message(notice_id: uuid.UUID, message_id: uuid.UUID, db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)) -> dict:
    try:
        return notices.release(db, current_user.id, notice_id, message_id)
    except notices.NoticeError as exc:
        raise _refused(exc) from None
