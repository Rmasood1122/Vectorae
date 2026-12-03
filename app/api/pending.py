"""Needs approval tab -- everything on the account that waits for a person.

GET /pending      A flat list of items for the signed-in account, each with a
                  stable `id`, a `category` from one fixed set, `title`,
                  `detail`, `created_at`, an `action_url` (the page that
                  handles it) and, where an existing approve route applies,
                  an `approve` descriptor {method, path, body}.

This route is read-only. It adds no approve route of its own: an item is
approved through the route its descriptor names, unchanged.

Categories and the rule for each are in app/services/pending_items.py; the
spec is docs/features/needs-approval-tab.md. `summary.by_category` holds the
TOTAL per category (the list is capped per category) and `summary.total`
their sum, so a nav badge can show one number without the full payload.

`current_user` is the workspace OWNER (app/services/auth.py resolves the
selected workspace), so the list is keyed by the account owner's id. The
CALLER's role and whether they signed in as a person are passed along only to
decide whether an `approve` descriptor is offered: a caller the approve route
would refuse (app/api/send_approval.py _require_person / _require_manager, or
the workspace gate in app/services/rbac.py) gets the link, not a button that
answers 403. The approve route itself is unchanged and still decides.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.base import get_db
from app.db.models import User
from app.services import pending_items

router = APIRouter(tags=["pending"])


@router.get("/pending")
def get_pending(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Everything waiting for this account's approval or action."""
    return pending_items.collect(
        db, current_user.id,
        role=getattr(request.state, "workspace_role", None) or "owner",
        is_person=getattr(request.state, "auth_via", None) != "api_key")
