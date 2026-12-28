"""Microsoft 365 adapter — OAuth, sending, health check.

OAuth 2.0 per user against the Microsoft identity platform (Entra ID) —
auth URL, code exchange, ENCRYPTED token storage, automatic refresh — plus
sending through Microsoft Graph. See docs/features/microsoft365-connect.md
and docs/features/microsoft365-send.md.

send() posts a base64 MIME message to /me/sendMail. NOT Graph's JSON
message object: that refuses any header which does not start with `x-`,
so it cannot carry List-Unsubscribe or List-Unsubscribe-Post, which R-L2
requires on every commercial email. MIME carries the same RFC 5322 bytes
the Gmail path already sends, so one compliance footer and one preflight
describe both channels.

fetch_replies() is still NOT implemented (its own chunk): a reply, a
bounce and an unsubscribe-by-reply to this mailbox are invisible, exactly
as they were for custom SMTP before GAP-OUT-19. poll_replies iterates
GmailAccount and smtp_inbox only, so nothing calls it.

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

Scopes: openid, profile, offline_access, User.Read and Mail.Send
(delegated). A mailbox connected BEFORE Mail.Send was requested does not
gain it retroactively — Microsoft's consent is what the user granted at
the time — so `can_send()` reads the row's stored scopes and the send path
skips such a mailbox until its owner reconnects.
"""

from __future__ import annotations

import base64
import logging
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import make_msgid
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
from app.integrations.plumbing import (BaseHttpAdapter, ExternalAPIError,
                                      OutcomeUnknown)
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

# What `Message.sender_ref` holds for an email sent from this channel, so a
# per-mailbox count is possible at all (M-70's second bug: SMTP messages are
# tagged `smtp:<id>` while the Gmail allowance reads a bare `<id>`).
SENDER_REF_PREFIX = "ms365:"

MAIL_SEND_SCOPE = "https://graph.microsoft.com/Mail.Send"
# Reading the mailbox back (GAP-OUT-22). Mail.ReadBasic is NOT enough:
# it withholds the body, and a delivery notice's bounced recipient and
# status code live in RFC 3464's `message/delivery-status` part -- so
# without the body a bounce cannot be matched to the send it failed.
MAIL_READ_SCOPE = "https://graph.microsoft.com/Mail.Read"

MICROSOFT365_SCOPES = [
    "openid",
    "profile",
    "offline_access",  # required for a refresh_token
    "https://graph.microsoft.com/User.Read",
    MAIL_SEND_SCOPE,   # delegated "Send mail as a user"
    MAIL_READ_SCOPE,   # delegated "Read user mail"
]


def can_send(account: Microsoft365Account) -> bool:
    """Whether this mailbox's stored consent covers sending.

    An account connected before Mail.Send was requested does NOT gain it
    when the scope list changes -- Microsoft's consent is what the user
    granted at the time, and the row's `scopes` string is our only record
    of it. Graph answers 403 ErrorAccessDenied on every message for such a
    mailbox, so the send path skips it rather than failing each email, and
    the owner reconnects. Same caveat GmailAccount already carries for
    calendar.events/gmail.compose.
    """
    return "Mail.Send" in (account.scopes or "")


def can_read(account: Microsoft365Account) -> bool:
    """Whether this mailbox's stored consent covers reading it back.

    Exactly can_send's rule, for exactly its reason: a mailbox connected
    before Mail.Read was requested does not gain it, so `ms365_inbox` skips
    that mailbox instead of calling Graph and collecting a 403 per folder
    per poll. The owner reconnects. Checked against the STORED string, never
    against MICROSOFT365_SCOPES -- the list says what we ask for now, the
    row says what this mailbox actually granted.

    `Mail.ReadWrite` is accepted because it is a superset: a tenant that
    consented to it can read. `Mail.ReadBasic` is deliberately NOT, even
    though its name contains neither -- it withholds the message body, so a
    bounce could not be matched to the send that failed.
    """
    scopes = account.scopes or ""
    return "Mail.Read " in f"{scopes} " or "Mail.ReadWrite" in scopes


def sends_today(session: Session, account_id: uuid.UUID,
                now: datetime | None = None) -> int:
    """Messages this mailbox sent today (UTC), plus any it has claimed.

    By `sent_at`, never `created_at`: a step-1 row is created at enrolment,
    so a created-today count reads 0 for ever (M-70). Keyed on the
    `sender_ref` the send path writes for this channel -- NOT on
    `sequence_engine.allowance_left`, which keys on a bare account id and
    would therefore never see a single one of these sends.
    """
    from sqlalchemy import and_, func, or_, select  # noqa: PLC0415

    from app.db.models import Message, MessageStatus  # noqa: PLC0415

    now = now or datetime.now(timezone.utc)
    day_start = now.astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return session.execute(
        select(func.count()).select_from(Message).where(
            Message.sender_ref == f"{SENDER_REF_PREFIX}{account_id}",
            or_(Message.status == MessageStatus.SENDING,
                and_(Message.sent_at.is_not(None), Message.sent_at >= day_start)),
        )
    ).scalar_one()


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

    def fetch_sign_in_name(self, access_token: str) -> str | None:
        """userPrincipalName. Its domain is one the tenant has PROVEN to be its
        own; `mail` is a plain attribute an administrator can set to anything."""
        try:
            resp = self.http.get(f"{GRAPH_API_BASE}/me",
                                 headers={"Authorization": f"Bearer {access_token}"})
            resp.raise_for_status()
            return resp.json().get("userPrincipalName")
        except httpx.HTTPError:
            logger.warning("could not fetch the Microsoft 365 sign-in name", exc_info=True)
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

    def __init__(self, account: Microsoft365Account, session: Session,
                 oauth: Microsoft365OAuth | None = None, **kwargs):
        super().__init__(**kwargs)
        self.account = account
        self.session = session
        self.oauth = oauth or get_oauth()

    def _auth(self) -> dict:
        token = get_valid_access_token(self.session, self.account, self.oauth)
        return {"headers": {"Authorization": f"Bearer {token}"}}

    # ---- sending ---------------------------------------------------------
    def send(self, message: OutboundMessage) -> SendResult:
        """Send one RFC 5322 message through Graph's /me/sendMail.

        MIME, not Graph's JSON message object: `internetMessageHeaders`
        refuses any header that does not start with `x-`, so the JSON object
        cannot carry the List-Unsubscribe pair R-L2 requires. The bytes are
        exactly what build_mime emits for Gmail -- compliance headers arrive
        pre-built in message.headers and this channel only transports them.

        Graph answers 202 with an EMPTY body: no message id, no thread id,
        and no sent message to read one back from. So the Message-ID is
        minted here and written into the MIME, which is what a follow-up
        sets In-Reply-To to; without it nothing threads.
        """
        # build_mime lives in gmail.py (the F03 preflight inspects it there);
        # imported inside the function so a test that monkeypatches it is
        # testing this channel too.
        from app.integrations.gmail import build_mime  # noqa: PLC0415

        mime = build_mime(self.account.email_address, message)
        rfc_message_id = mime.get("Message-ID") or make_msgid(
            domain=(self.account.email_address or "@localhost").rsplit("@", 1)[-1])
        if not mime.get("Message-ID"):
            mime["Message-ID"] = rfc_message_id

        # Standard base64, NOT Gmail's urlsafe alphabet: Graph rejects "-"
        # and "_" with "Invalid base64 string for MIME content".
        wire = mime.as_bytes()
        # R-L2, on the bytes themselves. It raises; the send path holds it.
        from app.services import unsubscribe_gate  # noqa: PLC0415

        unsubscribe_gate.check_wire(wire, message)
        payload = base64.b64encode(wire)

        try:
            # Never retried once it may have reached Graph: a timeout or a
            # 5xx does not prove the email was not sent.
            self.call("POST", "/me/sendMail", content=payload,
                      content_type="text/plain", idempotent=False)
        except OutcomeUnknown as exc:
            return SendResult(
                ok=False,
                error=(f"{exc} -- Microsoft did not confirm this send, so it is "
                       "not resent automatically; check the mailbox's Sent folder"),
                permanent_failure=True,
                raw={"status": exc.status, "outcome_unknown": True},
            )
        except Exception as exc:
            status_code = getattr(exc, "status", None)
            return SendResult(
                ok=False,
                error=str(exc),
                permanent_failure=status_code in (400, 403),
                raw={"status": status_code},
            )

        return SendResult(
            ok=True,
            # Graph returns nothing to key on, so the Message-ID we minted is
            # the only durable handle this send has.
            provider_message_id=rfc_message_id,
            rfc_message_id=rfc_message_id,
            rfc_references=message.headers.get("References") if message.headers else None,
            raw={"accepted": True},
        )

    # ---- reading ---------------------------------------------------------
    def list_folder(self, folder: str, *, since: str, top: int) -> dict:
        """One mail folder's messages, HEADER FIELDS ONLY, oldest first.

        `$select` is the privacy control, not an optimisation: without it
        Graph returns `bodyPreview` for every message in the folder, so a
        listing alone would disclose the opening of mail this product has no
        business reading. The fields asked for are exactly what the triage in
        `app/services/ms365_inbox.py` needs to decide whether to open one.

        `$filter` on receivedDateTime takes an unquoted datetime literal.
        """
        return self.call(
            "GET", f"/me/mailFolders/{folder}/messages",
            params={
                "$select": "id,internetMessageId,conversationId,subject,"
                           "from,receivedDateTime",
                "$filter": f"receivedDateTime ge {since}",
                "$orderby": "receivedDateTime",
                "$top": str(top),
            },
        )

    def fetch_mime(self, message_id: str) -> bytes:
        """One message's raw RFC 5322 bytes.

        NOT through `call()`, which parses the response as JSON and is typed
        to return a dict. Graph serves `$value` as the message itself, and
        those bytes are wanted precisely because Graph's JSON object omits
        RFC 3464's structured `message/delivery-status` part -- the only
        place a bounce states which recipient failed and with what code.

        So this shares the circuit breaker and the token, and deliberately
        does NOT retry: a read that fails is simply not advanced past, and
        the next poll reads it again (`ms365_inbox.poll_account` moves its
        watermark only as far as the message it has routed).

        An answer about ONE message, whatever its status, does not count
        against the breaker: five refused messages in a row would close it for
        the readable ones behind them, a request to stop among them. No answer
        at all does count, and so does a listing that fails (`call()`).
        """
        self.breaker.check()
        try:
            resp = self.http.request(
                "GET", f"/me/messages/{message_id}/$value",
                headers=self._auth().get("headers", {}),
            )
        except httpx.HTTPError as exc:
            self.breaker.record_failure()
            # Fixed text, never the exception's: provider text must not reach
            # a user (ERRORS.md section 5, pinned by the AST scan in
            # tests/test_gaps_sweep_2.py). The detail is logged instead, where
            # the `from exc` chain also keeps it for a traceback.
            logger.warning("microsoft365: reading a message failed: %s: %s",
                           type(exc).__name__, exc)
            raise ExternalAPIError(self.provider, "/me/messages/$value",
                                   "the message could not be read") from exc
        if resp.status_code >= 400:
            raise ExternalAPIError(
                self.provider, "/me/messages/$value",
                f"HTTP {resp.status_code}: {resp.text[:300]}",
                status=resp.status_code, body=resp.text[:2000])
        self.breaker.record_success()
        return resp.content or b""

    def fetch_replies(self, since: datetime | None = None) -> list[InboundMessage]:
        """Replies and delivery notices in this mailbox (GAP-OUT-22).

        The channel is the transport; which folders are read, what is opened
        and what is discarded unread is decided in
        `app/services/ms365_inbox.py`, beside the reasons.
        """
        from app.services import ms365_inbox  # noqa: PLC0415

        return ms365_inbox.fetch_replies(self.session, self.account,
                                         since=since, channel=self)

    def status(self, provider_message_id: str) -> dict:
        """Graph's 202 carries no id, so there is nothing to look up. The
        send either raised or was accepted -- see send()'s return."""
        raise ChannelNotReady(
            "Microsoft Graph's sendMail returns no message id, so delivery "
            "status cannot be read back for a message sent this way.")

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
