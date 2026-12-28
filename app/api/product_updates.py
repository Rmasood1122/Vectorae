"""Product updates (docs/features/product-updates.md).

Administrators write, preview, publish and delete drafts under
/admin/product-updates. /product-mail/unsubscribe/{token} is public: it is the
opt-out link in the emails. GET only shows a button, because mail scanners open
links; POST opts out.
"""
from __future__ import annotations

import html
import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, HttpUrl, field_validator, model_validator
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.db.base import get_db
from app.db.models import ProductUpdate, User
from app.services import account_mail
from app.services import product_updates as svc

router = APIRouter(tags=["product-updates"])


class ProductUpdateIn(BaseModel):
    title: str = Field(max_length=150)
    changed_on: date
    what_changed: str = Field(max_length=4000)
    affects: str = Field(max_length=4000)
    better: str = Field(max_length=4000)
    #: Required. "Nothing we know of" is an answer; leaving it out is not.
    weaker: str = Field(max_length=4000)
    vs_competitors: str | None = Field(default=None, max_length=4000)
    competitor_source_url: HttpUrl | None = Field(default=None, max_length=500)

    @field_validator("title", "what_changed", "affects", "better", "weaker")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("This field is required.")
        return value.strip()

    @model_validator(mode="after")
    def _comparison_needs_proof(self) -> "ProductUpdateIn":
        self.vs_competitors = (self.vs_competitors or "").strip() or None
        if self.vs_competitors and not self.competitor_source_url:
            raise ValueError("A comparison with competitors needs the page that proves it.")
        return self


def _missing() -> HTTPException:
    return HTTPException(status_code=404, detail={
        "error": "product_update_not_found", "message": "There is no such draft or update."})


@router.get("/admin/product-updates")
def list_product_updates(db: Session = Depends(get_db),
                         _admin: User = Depends(require_admin)) -> dict:
    return {"updates": svc.list_all(db), "audience": svc.audience_size(db)}


@router.post("/admin/product-updates", status_code=201)
def create_product_update(body: ProductUpdateIn, db: Session = Depends(get_db),
                          _admin: User = Depends(require_admin)) -> dict:
    values = body.model_dump()
    url = values.pop("competitor_source_url")
    row = ProductUpdate(**values, competitor_source_url=str(url) if values["vs_competitors"] else None)
    db.add(row)
    db.commit()
    return svc.out(row)


@router.post("/admin/product-updates/{update_id}/publish")
def publish_product_update(update_id: uuid.UUID, db: Session = Depends(get_db),
                           _admin: User = Depends(require_admin)) -> dict:
    """Email it to every user and administrator. It cannot be called back."""
    changed = svc.publish(db, update_id)
    if changed is None:
        raise _missing()
    if changed:
        from app.workers import notification_tasks  # noqa: PLC0415

        notification_tasks.enqueue_mail(notification_tasks.product_update_mail)
    return {"published": True, "changed": changed}


@router.delete("/admin/product-updates/{update_id}", status_code=204, response_model=None)
def delete_product_update(update_id: uuid.UUID, db: Session = Depends(get_db),
                          _admin: User = Depends(require_admin)) -> None:
    """A draft only: what was emailed stays on record."""
    if not svc.delete_draft(db, update_id):
        raise _missing()


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html lang='en'><head><title>{title}</title>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'></head>"
        "<body style='font-family:sans-serif;max-width:480px;margin:80px auto;padding:0 16px'>"
        f"<h1 style='font-size:1.4rem'>{title}</h1>{body}</body></html>", status_code=status)


_INVALID = ("This link is not valid", "<p>It may be incomplete. Copy the whole link "
            "from the email and try again.</p>", 400)


@router.get("/product-mail/unsubscribe/{token}", response_class=HTMLResponse)
def show_product_mail_opt_out(token: str, db: Session = Depends(get_db)) -> HTMLResponse:
    user = account_mail.user_for_token(db, token)
    if user is None:
        return _page(*_INVALID)
    return _page("Stop product emails?",
                 f"<p>{html.escape(user.email)} will get no more product updates or feedback "
                 "requests. Emails about your account and security still arrive.</p>"
                 "<form method='post'><button style='padding:12px 20px'>Stop these emails"
                 "</button></form>")


@router.post("/product-mail/unsubscribe/{token}", response_class=HTMLResponse)
def product_mail_opt_out(token: str, db: Session = Depends(get_db)) -> HTMLResponse:
    user = account_mail.user_for_token(db, token)
    if user is None:
        return _page(*_INVALID)
    account_mail.opt_out(db, user)
    return _page("Done", "<p>You will get no more product emails from Vectorae.</p>")
