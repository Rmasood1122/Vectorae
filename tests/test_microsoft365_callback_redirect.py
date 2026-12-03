"""Every OAuth connect callback in this app redirects to
/settings?tab=integrations&<provider>=connected|error (app/api/
crm_integrations.py:frontend_redirect), never raw JSON — see
tests/test_gmail_callback_redirect.py for the original defect (#16).
Pins the Microsoft 365 callback to the same contract, including that a
tampered or wrong-purpose `state` is rejected (app/services/oauth_state.py),
not just a missing one.
"""

from urllib.parse import parse_qs, urlparse

from app.integrations import microsoft365 as ms365_mod
from app.services import oauth_state


class _FakeOAuth:
    def __init__(self, tokens=None, fail=False):
        self.tokens = tokens or {"access_token": "at-secret", "refresh_token": "rt-secret",
                                 "expires_in": 3600, "scope": "openid profile offline_access"}
        self.fail = fail

    def exchange_code(self, code):
        if self.fail:
            raise RuntimeError("microsoft said no")
        return self.tokens

    def fetch_profile_email(self, access_token):
        return "me@founder-org.onmicrosoft.com"


def _query(resp):
    assert resp.status_code in (302, 303), resp.text
    url = urlparse(resp.headers["location"])
    assert url.path == "/settings"
    return {k: v[0] for k, v in parse_qs(url.query).items()}


def test_success_redirects_to_settings(client, test_user, monkeypatch):
    monkeypatch.setattr(ms365_mod, "get_oauth", lambda: _FakeOAuth())
    monkeypatch.setattr("app.api.integrations_microsoft365.get_oauth", lambda: _FakeOAuth())
    resp = client.get("/integrations/microsoft365/callback",
                      params={"code": "c", "state": ms365_mod.make_state(test_user.id)},
                      follow_redirects=False)
    q = _query(resp)
    assert q == {"tab": "integrations", "microsoft365": "connected"}
    assert "secret" not in resp.headers["location"]
    assert client.get("/integrations/microsoft365/status").json()["connected"] is True


def test_microsoft_error_redirects_with_reason(client):
    resp = client.get("/integrations/microsoft365/callback", params={"error": "access_denied"},
                      follow_redirects=False)
    q = _query(resp)
    assert q["microsoft365"] == "error" and "access_denied" in q["reason"]


def test_tampered_state_redirects_with_error(client):
    resp = client.get("/integrations/microsoft365/callback",
                      params={"code": "c", "state": "forged"}, follow_redirects=False)
    assert _query(resp)["microsoft365"] == "error"


def test_missing_state_redirects_with_error(client):
    resp = client.get("/integrations/microsoft365/callback",
                      params={"code": "c"}, follow_redirects=False)
    assert _query(resp)["microsoft365"] == "error"


def test_wrong_purpose_state_redirects_with_error(client, test_user):
    """A state minted for a different OAuth flow is rejected -- the exact
    gap app/services/oauth_state.py exists to close (vs. Gmail's older,
    purpose-less scheme)."""
    other_purpose_state = oauth_state.make(test_user.id, "hubspot")
    resp = client.get("/integrations/microsoft365/callback",
                      params={"code": "c", "state": other_purpose_state},
                      follow_redirects=False)
    assert _query(resp)["microsoft365"] == "error"


def test_failed_exchange_redirects_with_error(client, test_user, monkeypatch):
    monkeypatch.setattr("app.api.integrations_microsoft365.get_oauth",
                        lambda: _FakeOAuth(fail=True))
    resp = client.get("/integrations/microsoft365/callback",
                      params={"code": "c", "state": ms365_mod.make_state(test_user.id)},
                      follow_redirects=False)
    assert _query(resp)["microsoft365"] == "error"


def test_no_refresh_token_redirects_with_error(client, test_user, monkeypatch):
    oauth = _FakeOAuth(tokens={"access_token": "at", "expires_in": 3600})
    monkeypatch.setattr("app.api.integrations_microsoft365.get_oauth", lambda: oauth)
    monkeypatch.setattr(ms365_mod, "get_oauth", lambda: oauth)
    resp = client.get("/integrations/microsoft365/callback",
                      params={"code": "c", "state": ms365_mod.make_state(test_user.id)},
                      follow_redirects=False)
    q = _query(resp)
    assert q["microsoft365"] == "error" and "refresh" in q["reason"].lower()


def test_any_storage_failure_redirects_with_error(client, test_user, monkeypatch):
    """Review L6: every store_tokens failure (not only a missing refresh
    token) lands on Settings with microsoft365=error, never a 500 page."""
    monkeypatch.setattr("app.api.integrations_microsoft365.get_oauth", lambda: _FakeOAuth())

    def _explode(*a, **k):
        raise RuntimeError("encryption key mismatch")

    monkeypatch.setattr("app.api.integrations_microsoft365.store_tokens", _explode)
    resp = client.get("/integrations/microsoft365/callback",
                      params={"code": "c", "state": ms365_mod.make_state(test_user.id)},
                      follow_redirects=False)
    q = _query(resp)
    assert q["microsoft365"] == "error"
    assert "encryption" not in q["reason"]  # internal detail stays in the log
