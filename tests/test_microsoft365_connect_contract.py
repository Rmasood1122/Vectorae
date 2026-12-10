"""Pins the Microsoft 365 connect contract the same way
tests/test_gmail_connect_contract.py pins Gmail's: the backend's
{auth_url, state} shape, the 503 when unconfigured, and that the frontend
reads the same key the backend returns.
"""

import re
from pathlib import Path

from app.integrations import microsoft365 as ms365_mod

ROOT = Path(__file__).resolve().parents[1]


class _FakeOAuth:
    def build_auth_url(self, state: str) -> str:
        return f"https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize?state={state}"


def test_backend_returns_auth_url_key(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "microsoft_client_id", "client-id")
    monkeypatch.setattr(settings, "microsoft_client_secret", "secret")
    monkeypatch.setattr(ms365_mod, "get_oauth", lambda: _FakeOAuth())
    body = client.get("/integrations/microsoft365/auth-url").json()
    assert body["auth_url"].startswith("https://login.microsoftonline.com/")
    assert "url" not in body


def test_missing_microsoft_credentials_is_a_clear_503(client, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "microsoft_client_id", "")
    r = client.get("/integrations/microsoft365/auth-url")
    assert r.status_code == 503
    assert "MICROSOFT_CLIENT_ID" in r.json()["detail"]


def test_organizations_only_authority_hard_coded():
    """Work/school accounts only (the user's own choice for this feature) —
    the authority segment, not a setting, decides this."""
    assert ms365_mod.MS_AUTHORITY.endswith("/organizations")
    assert "/common" not in ms365_mod.MS_AUTH_ENDPOINT
    assert "/consumers" not in ms365_mod.MS_AUTH_ENDPOINT


def test_mail_send_scope_is_requested():
    """Requirement changed (docs/features/microsoft365-send.md): this mailbox
    is now a send channel, so the consent must cover sending. Before this it
    asserted the opposite, because send() raised ChannelNotReady and an
    unused scope would only have triggered a pointless re-consent.

    offline_access stays asserted beside it: without a refresh_token the
    mailbox stops sending an hour after it is connected.
    """
    assert ms365_mod.MAIL_SEND_SCOPE in ms365_mod.MICROSOFT365_SCOPES
    assert "offline_access" in ms365_mod.MICROSOFT365_SCOPES


def test_frontend_reads_the_same_key():
    api_ts = (ROOT / "frontend/src/lib/api/integrations.ts").read_text()
    page = (ROOT / "frontend/src/app/(app)/settings/page.tsx").read_text()
    assert re.search(r"microsoft365AuthUrl\(\): Promise<\{ auth_url: string \}>", api_ts)
    assert "const { auth_url } = await microsoft365AuthUrl()" in page
