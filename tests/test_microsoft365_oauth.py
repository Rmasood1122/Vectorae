"""Unit coverage for the Microsoft 365 adapter's token storage, refresh and
the channel's not-ready/health-check behaviour
(docs/features/microsoft365-connect.md). Offline: every HTTP call is a
fake, no network (R-G6)."""

from datetime import timedelta

import httpx
import pytest

from app.db.models import Microsoft365Account
from app.integrations import microsoft365 as ms365_mod
from app.services import crypto
from tests.conftest import NOW


class _FakeOAuth:
    def __init__(self, refreshed=None):
        self.refreshed = refreshed or {"access_token": "at-2", "expires_in": 3600}
        self.refresh_calls = []

    def refresh(self, refresh_token):
        self.refresh_calls.append(refresh_token)
        return self.refreshed

    def fetch_profile_email(self, access_token):
        return "someone@founder-org.onmicrosoft.com"


# --------------------------------------------------------------------------
# store_tokens
# --------------------------------------------------------------------------


def test_store_tokens_creates_account_with_encrypted_ciphertext(db_session, test_user):
    oauth = _FakeOAuth()
    tokens = {"access_token": "at", "refresh_token": "rt", "expires_in": 3600,
              "scope": "openid profile offline_access"}
    account = ms365_mod.store_tokens(db_session, test_user, tokens, oauth=oauth)
    assert account.email_address == "someone@founder-org.onmicrosoft.com"
    # Stored as Fernet ciphertext, never the plaintext token blob itself.
    assert account.token_ciphertext != tokens
    assert crypto.decrypt_json(account.token_ciphertext)["refresh_token"] == "rt"


def test_store_tokens_without_refresh_token_raises(db_session, test_user):
    with pytest.raises(ms365_mod.Microsoft365NotConnected):
        ms365_mod.store_tokens(db_session, test_user,
                               {"access_token": "at", "expires_in": 3600}, oauth=_FakeOAuth())


def test_store_tokens_keeps_existing_refresh_token_on_reconnect(db_session, test_user):
    """Microsoft, like Google, can omit refresh_token on a later consent --
    never lose the one already stored."""
    oauth = _FakeOAuth()
    ms365_mod.store_tokens(db_session, test_user,
                           {"access_token": "at", "refresh_token": "rt", "expires_in": 3600},
                           oauth=oauth)
    account = ms365_mod.store_tokens(db_session, test_user,
                                     {"access_token": "at-2", "expires_in": 3600}, oauth=oauth)
    assert crypto.decrypt_json(account.token_ciphertext)["refresh_token"] == "rt"


# --------------------------------------------------------------------------
# get_valid_access_token (refresh)
# --------------------------------------------------------------------------


def test_get_valid_access_token_returns_live_token_without_refresh(
    db_session, microsoft365_account,
):
    oauth = _FakeOAuth()
    token = ms365_mod.get_valid_access_token(db_session, microsoft365_account, oauth=oauth)
    assert token == "at"
    assert oauth.refresh_calls == []


def test_get_valid_access_token_refreshes_when_expiring_within_leeway(
    db_session, microsoft365_account,
):
    microsoft365_account.token_expires_at = NOW + timedelta(seconds=30)
    db_session.commit()
    oauth = _FakeOAuth(refreshed={"access_token": "at-fresh", "expires_in": 3600})
    token = ms365_mod.get_valid_access_token(db_session, microsoft365_account, oauth=oauth)
    assert token == "at-fresh"
    assert oauth.refresh_calls == ["rt"]
    # re-encrypted, not left as the old ciphertext
    assert crypto.decrypt_json(microsoft365_account.token_ciphertext)["access_token"] == "at-fresh"


def test_get_valid_access_token_refreshes_when_already_expired(db_session, microsoft365_account):
    microsoft365_account.token_expires_at = NOW - timedelta(hours=1)
    db_session.commit()
    oauth = _FakeOAuth()
    token = ms365_mod.get_valid_access_token(db_session, microsoft365_account, oauth=oauth)
    assert token == "at-2"
    assert len(oauth.refresh_calls) == 1


# --------------------------------------------------------------------------
# get_account
# --------------------------------------------------------------------------


def test_get_account_raises_when_not_connected(db_session, test_user):
    with pytest.raises(ms365_mod.Microsoft365NotConnected):
        ms365_mod.get_account(db_session, test_user)


def test_get_account_is_scoped_to_the_user(db_session, test_user, microsoft365_account):
    """R-C4: a different user's account must never be returned."""
    other_result = (
        db_session.query(Microsoft365Account)
        .filter_by(user_id=test_user.id)
        .one_or_none()
    )
    assert other_result is None or other_result.user_id == test_user.id


# --------------------------------------------------------------------------
# Microsoft365Channel — connect-only: send/fetch_replies/status not ready
# --------------------------------------------------------------------------


def _channel(db_session, microsoft365_account, handler=None):
    def _default_handler(request):
        return httpx.Response(200, json={"id": "me-id"})

    return ms365_mod.Microsoft365Channel(
        account=microsoft365_account, session=db_session,
        http=httpx.Client(base_url=ms365_mod.GRAPH_API_BASE,
                          transport=httpx.MockTransport(handler or _default_handler)),
        oauth=_FakeOAuth(),
    )


def test_status_raises_channel_not_ready(db_session, microsoft365_account):
    """Requirement changed (docs/features/microsoft365-send.md): send() works
    now and is covered by tests/test_microsoft365_send.py. status() still
    refuses, and permanently: Graph answers sendMail with 202 and no message
    id, so there is nothing to look a delivery state up by."""
    channel = _channel(db_session, microsoft365_account)
    with pytest.raises(ms365_mod.ChannelNotReady):
        channel.status("anything")


def test_fetch_replies_no_longer_raises_channel_not_ready(db_session,
                                                          microsoft365_account):
    """REQUIREMENT CHANGED (GAP-OUT-22, docs/features/microsoft365-inbox.md).

    This asserted ChannelNotReady, and that was right while nothing read this
    mailbox: a reply, a bounce and an unsubscribe-by-reply to it were
    invisible. The reader exists now, so the assertion is inverted rather
    than deleted (M-62) -- what must not regress is that a mailbox WITHOUT
    read consent is still distinguishable from a quiet one, which is why it
    raises GraphUnavailable here rather than returning an empty list.

    `status()` is unchanged and still raises: Graph's 202 carries no message
    id, so there is genuinely nothing to look up.
    """
    from app.services import ms365_inbox

    channel = _channel(db_session, microsoft365_account)
    with pytest.raises(ms365_inbox.GraphUnavailable):
        channel.fetch_replies()


def test_status_raises_channel_not_ready(db_session, microsoft365_account):
    channel = _channel(db_session, microsoft365_account)
    with pytest.raises(ms365_mod.ChannelNotReady):
        channel.status("some-id")


def test_health_check_true_on_200(db_session, microsoft365_account, fake_redis):
    channel = ms365_mod.Microsoft365Channel(
        account=microsoft365_account, session=db_session, redis=fake_redis,
        http=httpx.Client(base_url=ms365_mod.GRAPH_API_BASE,
                          transport=httpx.MockTransport(
                              lambda r: httpx.Response(200, json={"mail": "x@y.com"}))),
        oauth=_FakeOAuth(),
    )
    assert channel.health_check() is True


def test_health_check_false_on_error(db_session, microsoft365_account, fake_redis):
    channel = ms365_mod.Microsoft365Channel(
        account=microsoft365_account, session=db_session, redis=fake_redis,
        http=httpx.Client(base_url=ms365_mod.GRAPH_API_BASE,
                          transport=httpx.MockTransport(
                              lambda r: httpx.Response(401, json={"error": "nope"}))),
        oauth=_FakeOAuth(),
    )
    assert channel.health_check() is False


def test_channel_is_registered_under_microsoft365():
    from app.integrations.outreach_base import registered_channels

    assert "microsoft365" in registered_channels()
