"""Integration endpoints — Microsoft 365 OAuth connect flow (connect-only;
docs/features/microsoft365-connect.md). Mirrors app/api/integrations.py's
Gmail flow, but signs `state` with app/services/oauth_state.py (purpose-
bound and expiring) rather than Gmail's older unbound scheme — the same
mechanism the HubSpot/Salesforce connect flows already use."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.base import get_db
from app.db.models import Microsoft365Account, User
from app.integrations.microsoft365 import (
    Microsoft365NotConnected,
    get_oauth,
    make_state,
    parse_state,
    store_tokens,
)
from app.services import oauth_state

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations/microsoft365", tags=["integrations"])


@router.get("/auth-url")
def microsoft365_auth_url(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Step 1: the client opens this URL in a browser to grant access.

    Owner is the authenticated user (JWT) — same contract as
    GET /integrations/gmail/auth-url.
    """
    from app.config import settings  # noqa: PLC0415

    if not settings.microsoft_client_id or not settings.microsoft_client_secret:
        raise HTTPException(
            status_code=503,
            detail="Microsoft 365 is not configured on the server: set "
                   "MICROSOFT_CLIENT_ID and MICROSOFT_CLIENT_SECRET.",
        )
    state = make_state(current_user.id)
    return {"auth_url": get_oauth().build_auth_url(state), "state": state}


@router.get("/callback", include_in_schema=False)
def microsoft365_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Step 2: Microsoft redirects here; we exchange the code and store
    ENCRYPTED tokens. Never logs or returns the tokens themselves.

    No get_current_user dependency here on purpose — Microsoft's redirect
    is a plain browser navigation with no Authorization header. The
    signed, purpose-bound, expiring `state` value is what proves which
    user this callback belongs to.

    Every outcome redirects to /settings?tab=integrations&microsoft365=
    connected|error[&reason=...], the same contract as every other
    provider's callback (app/api/crm_integrations.py:frontend_redirect).
    """
    from app.api.crm_integrations import frontend_redirect  # noqa: PLC0415

    if error:
        return frontend_redirect("microsoft365", "error",
                                 f"Microsoft returned an error: {error}")
    if not code:
        return frontend_redirect("microsoft365", "error", "missing code")

    try:
        user_id = parse_state(state)
    except oauth_state.InvalidState as exc:
        return frontend_redirect("microsoft365", "error", str(exc))

    from app.services.account_erasure import is_tombstone  # noqa: PLC0415

    user = db.get(User, user_id)
    if user is None or is_tombstone(user):   # an erased account stays erased
        return frontend_redirect("microsoft365", "error", "user for this state not found")

    oauth = get_oauth()
    try:
        tokens = oauth.exchange_code(code)
    except Exception:
        logger.warning("microsoft365 token exchange failed for user %s", user_id)
        return frontend_redirect("microsoft365", "error",
                                 "token exchange with Microsoft failed")

    try:
        store_tokens(db, user, tokens, oauth=oauth)
    except Microsoft365NotConnected as exc:
        return frontend_redirect("microsoft365", "error", str(exc))
    except Exception:  # noqa: BLE001 -- review L6: never a 500 page in the user's tab
        db.rollback()
        logger.exception("storing Microsoft 365 tokens failed for user %s", user_id)
        return frontend_redirect("microsoft365", "error",
                                 "could not save the Microsoft 365 connection")
    return frontend_redirect("microsoft365", "connected")


@router.get("/status")
def microsoft365_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Owner is the authenticated user (JWT) — same contract as
    GET /integrations/gmail/status."""
    account = db.execute(
        select(Microsoft365Account).where(Microsoft365Account.user_id == current_user.id)
    ).scalar_one_or_none()
    if account is None:
        return {"connected": False}
    return {
        "connected": True,
        "email_address": account.email_address,
        "scopes": account.scopes,
        "token_expires_at": account.token_expires_at,
    }
