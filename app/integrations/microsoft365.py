"""Microsoft 365 adapter — connect-only.

This chunk implements OAuth 2.0 per user against the Microsoft identity
platform (Entra ID) — auth URL, code exchange, ENCRYPTED token storage,
automatic refresh — plus the OutreachChannel skeleton and health check.
It deliberately does NOT implement send() or fetch_replies(): those need
their own review (the send path is compliance-guarded, R-L1) and their own
slot in the custom-SMTP/Gmail sender-priority chain (MEMORY.md M-70/M-71/
M-72), so they are out of scope here. See docs/features/microsoft365-connect.md.

Work/school (organizational) accounts only — the Entra ID app registration's
"Supported account types" must be set accordingly, and this module hard-codes
the /organizations authority for that reason. A personal Microsoft account
(outlook.com/hotmail.com) is out of scope; see the spec for why.

Endpoints and scopes were checked against Microsoft's own current docs
(learn.microsoft.com/entra/identity-platform/v2-oauth2-auth-code-flow,
graph.microsoft.com/v1.0/me) on 2026-12-03. Reuses the same plumbing as
every other adapter (retry/backoff, structured logging, circuit breaker)
via BaseHttpAdapter, and the same encrypted-token-storage pattern as
app/integrations/gmail.py (Microsoft365Account mirrors GmailAccount).

Scope is deliberately minimal for this chunk: openid, profile,
offline_access and User.Read. Mail.Send is NOT requested yet — adding it
later needs a new consent, and (same caveat GmailAccount already has for
calendar.events/gmail.compose) an account connected under this scope will
not gain Mail.Send retroactively; the user reconnects.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import Microsoft365Account, User
from app.integrations.outreach_base import (
    InboundMessage,
    OutboundMessage,
    OutreachChannel,
    SendResult,
    register_channel,
)
from app.integrations.plumbing import BaseHttpAdapter
from app.services import crypto, oauth_state

logger = logging.getLogger(__name__)

OAUTH_PURPOSE = "microsoft365"

# Work/school accounts only (the user's own choice for this feature): the
# "/organizations" authority refuses a personal Microsoft account at
# Microsoft's own login page, before this app ever sees a token.
MS_AUTHORITY = "https://login.microsoftonline.com/organizations"
MS_AUTH_ENDPOINT = f"{MS_AUTHORITY}/oauth2/v2.0/authorize"
MS_TOKEN_ENDPOINT = f"{MS_AUTHORITY}/oauth2/v2.0/token"
GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"

MICROSOFT365_SCOPES = [
    "openid",
    "profile",
    "offline_access",  # required for a refresh_token
    "https://graph.microsoft.com/User.Read",
]


class Microsoft365NotConnected(Exception):
    pass


class ChannelNotReady(NotImplementedError):
    """send()/fetch_replies()/status() are not implemented in this chunk."""


# --------------------------------------------------------------------------
# OAuth flow
# --------------------------------------------------------------------------


class Microsoft365OAuth:
    """Auth URL generation, code exchange, token refresh (plain OAuth 2.0,
    Microsoft identity platform v2.0)."""

    def __init__(self, http: httpx.Client | None = None):
        self.http = http or httpx.Client(timeout=30.0)

    def build_auth_url(self, state: str) -> str:
        params = {
            "client_id": settings.microsoft_client_id,
            "redirect_uri": self._redirect_uri(),
            "response_type": "code",
            "response_mode": "query",
            "scope": " ".join(MICROSOFT365_SCOPES),
            "state": state,
        }
        return f"{MS_AUTH_ENDPOINT}?{urlencode(params)}"

    def exchange_code(self, code: str) -> dict:
        resp = self.http.post(MS_TOKEN_ENDPOINT, data={
            "client_id": settings.microsoft_client_id,
            "client_secret": settings.microsoft_client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": self._redirect_uri(),
            "scope": " ".join(MICROSOFT365_SCOPES),
        })
        resp.raise_for_status()
        return resp.json()  # access_token, refresh_token, expires_in, scope, ...

    def refresh(self, refresh_token: str) -> dict:
        resp = self.http.post(MS_TOKEN_ENDPOINT, data={
            "client_id": settings.microsoft_client_id,
            "client_secret": settings.microsoft_client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
            "scope": " ".join(MICROSOFT365_SCOPES),
        })
        resp.raise_for_status()
        return resp.json()  # access_token, refresh_token (rotates), expires_in, ...

    def fetch_profile_email(self, access_token: str) -> str | None:
        """The connected mailbox's address. Graph's `mail` property is the
        primary SMTP address; some accounts return it null (a guest account,
        or a tenant that never set it), so this falls back to
        userPrincipalName -- the sign-in id, usually but not always the same
        address as `mail`. Documented, not silently assumed."""
        try:
            resp = self.http.get(
                f"{GRAPH_API_BASE}/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            resp.raise_for_status()
            data = resp.json()
            return data.get("mail") or data.get("userPrincipalName")
        except httpx.HTTPError:
            logger.warning("could not fetch Microsoft 365 profile email", exc_info=True)
            return None

    @staticmethod
    def _redirect_uri() -> str:
        from app.api.crm_integrations import redirect_uri  # noqa: PLC0415

        return redirect_uri("microsoft365")


def get_oauth() -> Microsoft365OAuth:
    """Factory the API layer uses — tests monkeypatch THIS function."""
    return Microsoft365OAuth()


# --------------------------------------------------------------------------
# Encrypted token storage + automatic refresh
# --------------------------------------------------------------------------


def _expiry_from(tokens: dict) -> datetime | None:
    expires_in = tokens.get("expires_in")
    if expires_in is None:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))


def store_tokens(session: Session, user: User, tokens: dict,
                 oauth: Microsoft365OAuth | None = None) -> Microsoft365Account:
    """Create/update the user's Microsoft365Account with ENCRYPTED tokens."""
    oauth = oauth or get_oauth()
    account = session.query(Microsoft365Account).filter_by(user_id=user.id).one_or_none()
    if account is None:
        account = Microsoft365Account(user_id=user.id)
        session.add(account)

    existing: dict = {}
    if account.token_ciphertext:
        try:
            existing = crypto.decrypt_json(account.token_ciphertext)
        except ValueError:
            existing = {}
    merged = {**existing, **{k: v for k, v in tokens.items() if v is not None}}
    if "refresh_token" not in merged:
        raise Microsoft365NotConnected(
            "Microsoft did not return a refresh_token — re-run the auth flow "
            "(offline_access must be granted)."
        )

    account.token_ciphertext = crypto.encrypt_json(merged)
    account.token_expires_at = _expiry_from(tokens) or account.token_expires_at
    account.scopes = tokens.get("scope") or account.scopes or " ".join(MICROSOFT365_SCOPES)
    if tokens.get("access_token"):
        account.email_address = (
            oauth.fetch_profile_email(tokens["access_token"]) or account.email_address
        )
    session.commit()
    return account


def get_valid_access_token(session: Session, account: Microsoft365Account,
                           oauth: Microsoft365OAuth | None = None) -> str:
    """Return a live access token, refreshing (and re-encrypting) if it
    expires within the configured leeway. Microsoft rotates the
    refresh_token on most refreshes — the new one is always kept."""
    oauth = oauth or get_oauth()
    tokens = crypto.decrypt_json(account.token_ciphertext)

    leeway = timedelta(seconds=settings.microsoft_token_refresh_leeway_seconds)
    expires_at = account.token_expires_at
    needs_refresh = (
        not tokens.get("access_token")
        or expires_at is None
        or expires_at <= datetime.now(timezone.utc) + leeway
    )
    if needs_refresh:
        refreshed = oauth.refresh(tokens["refresh_token"])
        tokens = {**tokens, **{k: v for k, v in refreshed.items() if v is not None}}
        account.token_ciphertext = crypto.encrypt_json(tokens)
        account.token_expires_at = _expiry_from(refreshed) or account.token_expires_at
        session.commit()
        logger.info("microsoft365 access token refreshed for account %s", account.id)

    return tokens["access_token"]


def get_account(session: Session, user: User) -> Microsoft365Account:
    account = session.query(Microsoft365Account).filter_by(user_id=user.id).one_or_none()
    if account is None:
        raise Microsoft365NotConnected(
            f"user {user.email} has no connected Microsoft 365 account"
        )
    return account


# --------------------------------------------------------------------------
# The channel (connect + health check only — send/fetch_replies land later)
# --------------------------------------------------------------------------


@register_channel
class Microsoft365Channel(BaseHttpAdapter, OutreachChannel):
    channel = "email"
    provider = "microsoft365"
    base_url = GRAPH_API_BASE

    _NOT_READY = ("Microsoft 365 sending is not implemented yet "
                  "(docs/features/microsoft365-connect.md) — this chunk only "
                  "connects the mailbox and proves the token works.")

    def __init__(self, account: Microsoft365Account, session: Session,
                 oauth: Microsoft365OAuth | None = None, **kwargs):
        super().__init__(**kwargs)
        self.account = account
        self.session = session
        self.oauth = oauth or get_oauth()

    def _auth(self) -> dict:
        token = get_valid_access_token(self.session, self.account, self.oauth)
        return {"headers": {"Authorization": f"Bearer {token}"}}

    def send(self, message: OutboundMessage) -> SendResult:
        raise ChannelNotReady(self._NOT_READY)

    def fetch_replies(self, since: datetime | None = None) -> list[InboundMessage]:
        raise ChannelNotReady(self._NOT_READY)

    def status(self, provider_message_id: str) -> dict:
        raise ChannelNotReady(self._NOT_READY)

    def health_check(self) -> bool:
        if self.breaker.is_open():
            return False
        try:
            # GET /me (User.Read, already requested at connect time).
            self.call("GET", "/me")
            return True
        except Exception:
            return False


# --------------------------------------------------------------------------
# OAuth state (purpose-bound, expiring — app/services/oauth_state.py)
# --------------------------------------------------------------------------


def make_state(user_id: uuid.UUID) -> str:
    return oauth_state.make(user_id, OAUTH_PURPOSE)


def parse_state(state: str | None) -> uuid.UUID:
    return oauth_state.parse(state, OAUTH_PURPOSE)
