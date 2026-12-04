"""Account security view (docs/features/account-security-view.md).

Founder requirement: "Every client can see where, when and on which device
their account was signed in, and can also check the activity."

What must hold:
  * GET /auth/sessions lists the signed-in PERSON's own sign-ins, one item per
    session family, newest first, paginated, with no token material;
  * DELETE /auth/sessions/{family_id} ends one sign-in (another account's id is
    a 404), POST /auth/sessions/revoke-others ends every other one;
  * GET /auth/activity lists the person's own security events with a plain
    label, and only allow-listed detail keys;
  * sign-in, failed sign-in, session revoked and API key created/revoked are
    recorded, a failed-sign-in flood is coalesced, and an audit failure never
    fails a sign-in;
  * a personal API key reaches none of these routes.

All addresses are synthetic (R-S5); 203.0.113.0/24 is the documentation range.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import api_keys as api_keys_svc
from app.services import auth as auth_svc
from app.services import auth_sessions, security_audit, workspaces

from .conftest import auth_headers

PASSWORD = "CorrectHorse!1"
ALICE = "alice.security@example.com"
BOB = "bob.security@example.com"
COOKIE = settings.auth_refresh_cookie_name
WEB = {"X-Auth-Transport": "cookie"}
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

CHROME_WINDOWS = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SAFARI_IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) "
                 "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 "
                 "Mobile/15E148 Safari/604.1")
FIREFOX_LINUX = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"


@pytest.fixture(scope="module")
def password_hash():
    # 600k PBKDF2 iterations: hash once for the module, not once per test.
    return auth_svc.hash_password(PASSWORD)


def _account(db, email, password_hash):
    user = m.User(email=email, password_hash=password_hash, email_verified=True)
    db.add(user)
    db.commit()
    return user


@pytest.fixture()
def alice(db_session, password_hash):
    return _account(db_session, ALICE, password_hash)


@pytest.fixture()
def bob(db_session, password_hash):
    return _account(db_session, BOB, password_hash)


class SignIn:
    """One signed-in device: its access token and its refresh token."""

    def __init__(self, resp, web: bool):
        body = resp.json()
        self.access = body["access_token"]
        if web:
            header = [v for v in resp.headers.get_list("set-cookie")
                      if v.startswith(f"{COOKIE}=")][0]
            self.refresh = header.split(";", 1)[0].split("=", 1)[1]
        else:
            self.refresh = body["refresh_token"]
        claims = jwt.decode(self.refresh, options={"verify_signature": False})
        self.family = claims["fam"]
        self.session_id = claims["jti"]

    def headers(self, *, cookie: bool = True) -> dict:
        out = {"Authorization": f"Bearer {self.access}"}
        if cookie:
            out.update(WEB)
            out["Cookie"] = f"{COOKIE}={self.refresh}"
        return out


def _login(client, email=ALICE, *, agent=CHROME_WINDOWS, web=True, password=PASSWORD):
    client.cookies.clear()
    headers = {"User-Agent": agent, **(WEB if web else {})}
    resp = client.post("/auth/login", json={"email": email, "password": password},
                       headers=headers)
    client.cookies.clear()
    return resp


def _sign_in(client, email=ALICE, **kw) -> SignIn:
    resp = _login(client, email, **kw)
    assert resp.status_code == 200, resp.text
    return SignIn(resp, kw.get("web", True))


def _events(db, action=None, user=None):
    db.expire_all()
    query = select(m.SecurityAuditEvent).order_by(m.SecurityAuditEvent.created_at)
    if action is not None:
        query = query.where(m.SecurityAuditEvent.action == action)
    if user is not None:
        query = query.where(m.SecurityAuditEvent.user_id == user.id)
    return db.execute(query).scalars().all()


def _live_rows(db, family):
    db.expire_all()
    return db.execute(select(m.AuthSession).where(
        m.AuthSession.family_id == uuid.UUID(str(family)),
        m.AuthSession.revoked_at.is_(None))).scalars().all()


def _refresh(client, device: SignIn):
    client.cookies.clear()
    return client.post("/auth/refresh", headers={**WEB, "Cookie": f"{COOKIE}={device.refresh}"})


def _event(db, *, action, user_id, owner_user_id=None, ip="203.0.113.7",
           agent=CHROME_WINDOWS, details=None, at=NOW):
    row = m.SecurityAuditEvent(
        id=uuid.uuid4(), user_id=user_id, owner_user_id=owner_user_id or user_id,
        action=action, ip=ip, user_agent=agent, details_json=details, created_at=at)
    db.add(row)
    db.commit()
    return row


# --------------------------------------------------------------------------
# GET /auth/sessions
# --------------------------------------------------------------------------


class TestSessionList:
    def test_a_person_sees_only_their_own_sign_ins(self, client, alice, bob):
        laptop = _sign_in(client, agent=CHROME_WINDOWS)
        phone = _sign_in(client, agent=SAFARI_IPHONE)
        other = _sign_in(client, BOB, agent=FIREFOX_LINUX)

        resp = client.get("/auth/sessions", params={"limit": 50}, headers=phone.headers())
        assert resp.status_code == 200, resp.text
        body = resp.json()
        ids = [item["id"] for item in body["items"]]
        assert set(ids) == {laptop.family, phone.family}
        assert other.family not in json.dumps(body)
        assert body["total"] == 2 and body["limit"] == 50 and body["offset"] == 0
        by_id = {item["id"]: item for item in body["items"]}
        assert by_id[phone.family]["current"] is True
        assert by_id[laptop.family]["current"] is False
        assert body["current_known"] is True
        assert by_id[phone.family]["device"] == "Safari on iPhone"
        assert by_id[laptop.family]["device"] == "Chrome on Windows"
        assert by_id[laptop.family]["user_agent"] == CHROME_WINDOWS[:160]
        assert by_id[laptop.family]["ip"] == "testclient"
        assert by_id[laptop.family]["active"] is True
        assert by_id[laptop.family]["kind"] == "sign_in"
        assert by_id[laptop.family]["ended_at"] is None
        assert by_id[laptop.family]["first_seen_at"] and by_id[laptop.family]["last_active_at"]

        theirs = client.get("/auth/sessions", params={"limit": 50},
                            headers=other.headers()).json()
        assert [item["id"] for item in theirs["items"]] == [other.family]

    def test_newest_first(self, client, db_session, alice):
        first = _sign_in(client)
        second = _sign_in(client)
        # Pin both timestamps: two sign-ins inside one clock tick would
        # otherwise be ordered by chance (M-69).
        for device, at in ((first, NOW), (second, NOW + timedelta(hours=1))):
            row = db_session.get(m.AuthSession, uuid.UUID(device.session_id))
            row.created_at = at
        db_session.commit()
        items = client.get("/auth/sessions", params={"limit": 50},
                           headers=second.headers()).json()["items"]
        assert [item["id"] for item in items] == [second.family, first.family]

    def test_a_refreshed_sign_in_is_still_one_item(self, client, alice):
        device = _sign_in(client)
        rotated = _refresh(client, device)
        assert rotated.status_code == 200, rotated.text
        after = SignIn(rotated, True)
        assert after.family == device.family and after.session_id != device.session_id
        body = client.get("/auth/sessions", params={"limit": 50},
                          headers=after.headers()).json()
        assert body["total"] == 1
        assert body["items"][0]["id"] == device.family
        assert body["items"][0]["current"] is True and body["items"][0]["active"] is True

    def test_no_token_material_in_the_response(self, client, db_session, alice):
        device = _sign_in(client)
        after = SignIn(_refresh(client, device), True)
        resp = client.get("/auth/sessions", params={"limit": 50}, headers=after.headers())
        text = resp.text
        rows = db_session.execute(select(m.AuthSession).where(
            m.AuthSession.user_id == alice.id)).scalars().all()
        assert len(rows) == 2
        for row in rows:
            assert str(row.id) not in text          # the refresh token's jti
        for secret in (device.refresh, after.refresh, device.access, after.access):
            assert secret not in text

        def keys(value):
            if isinstance(value, dict):
                for key, inner in value.items():
                    yield key
                    yield from keys(inner)
            elif isinstance(value, list):
                for inner in value:
                    yield from keys(inner)

        # The one key that may say "token": a number of seconds, asserted in
        # TestRevoke, that tells the page how long a signed-out device lingers.
        lifetime = "access_token_lifetime_seconds"
        assert resp.json()[lifetime] == settings.jwt_access_ttl_seconds
        for key in keys(resp.json()):
            if key == lifetime:
                continue
            for banned in ("token", "jti", "hash", "secret", "scope", "replaced_by"):
                assert banned not in key.lower(), key

    def test_pagination_is_explicit(self, client, alice):
        devices = [_sign_in(client) for _ in range(3)]
        head = devices[-1].headers()
        first = client.get("/auth/sessions", params={"limit": 2}, headers=head).json()
        assert len(first["items"]) == 2 and first["total"] == 3 and first["limit"] == 2
        rest = client.get("/auth/sessions", params={"limit": 2, "offset": 2},
                          headers=head).json()
        assert len(rest["items"]) == 1 and rest["total"] == 3
        assert not {i["id"] for i in first["items"]} & {i["id"] for i in rest["items"]}
        # No limit named: the page size used is stated, so a client cannot
        # mistake a page for the whole list (M-97).
        default = client.get("/auth/sessions", headers=head).json()
        assert default["limit"] >= 1 and default["total"] == 3
        assert client.get("/auth/sessions", params={"limit": 0}, headers=head).status_code == 422
        assert client.get("/auth/sessions", params={"limit": 101},
                          headers=head).status_code == 422

    def test_this_session_is_unknown_without_the_refresh_cookie(self, client, alice):
        """The access token names no session; only the refresh cookie does."""
        device = _sign_in(client, web=False)
        body = client.get("/auth/sessions", params={"limit": 50},
                          headers=device.headers(cookie=False)).json()
        assert body["current_known"] is False
        assert [item["current"] for item in body["items"]] == [False]

    def test_another_accounts_refresh_cookie_marks_nothing(self, client, alice, bob):
        mine = _sign_in(client)
        theirs = _sign_in(client, BOB)
        headers = {"Authorization": f"Bearer {mine.access}", **WEB,
                   "Cookie": f"{COOKIE}={theirs.refresh}"}
        body = client.get("/auth/sessions", params={"limit": 50}, headers=headers).json()
        assert body["current_known"] is False
        assert [item["id"] for item in body["items"]] == [mine.family]

    def test_an_ended_sign_in_says_why_and_when(self, client, alice):
        gone = _sign_in(client)
        here = _sign_in(client)
        client.cookies.clear()
        assert client.post("/auth/logout", headers={
            **WEB, "Cookie": f"{COOKIE}={gone.refresh}"}).status_code == 204
        body = client.get("/auth/sessions", params={"limit": 50}, headers=here.headers()).json()
        ended = {item["id"]: item for item in body["items"]}[gone.family]
        assert ended["active"] is False
        assert ended["ended_reason"] == "logout"
        assert ended["ended_label"] == "Signed out"
        assert ended["ended_at"]
        only_active = client.get("/auth/sessions", params={"limit": 50, "active_only": True},
                                 headers=here.headers()).json()
        assert [item["id"] for item in only_active["items"]] == [here.family]
        assert only_active["total"] == 1

    def test_an_expired_sign_in_is_ended(self, client, db_session, alice):
        old = _sign_in(client)
        here = _sign_in(client)
        row = db_session.get(m.AuthSession, uuid.UUID(old.session_id))
        row.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
        db_session.commit()
        body = client.get("/auth/sessions", params={"limit": 50}, headers=here.headers()).json()
        ended = {item["id"]: item for item in body["items"]}[old.family]
        assert ended["active"] is False and ended["ended_reason"] == "expired"

    def test_a_connector_is_named(self, client, db_session, alice):
        here = _sign_in(client)
        db_session.add(m.OAuthClient(client_id="client-abc", client_name="Claude",
                                     redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
                                     scope="leadpilot:read"))
        tokens = auth_sessions.start_connector_session(
            db_session, alice, client_id="client-abc", scope="leadpilot:read offline_access")
        db_session.commit()
        body = client.get("/auth/sessions", params={"limit": 50}, headers=here.headers())
        item = {i["id"]: i for i in body.json()["items"]}[str(tokens.session.family_id)]
        assert item["kind"] == "connector"
        assert item["connector_name"] == "Claude"
        assert item["current"] is False
        assert tokens.access_token not in body.text
        assert "leadpilot:read" not in body.text

    def test_unauthenticated_is_refused(self, anon_client):
        assert anon_client.get("/auth/sessions", params={"limit": 5}).status_code == 401
        assert anon_client.get("/auth/activity", params={"limit": 5}).status_code == 401
        assert anon_client.delete(f"/auth/sessions/{uuid.uuid4()}").status_code == 401
        assert anon_client.post("/auth/sessions/revoke-others").status_code == 401

    def test_reads_are_rate_limited(self, client, alice, monkeypatch):
        from app.core.config import settings as core_settings

        device = _sign_in(client)
        monkeypatch.setattr(core_settings, "RATE_LIMIT_GET", 2)
        codes = [client.get("/auth/sessions", params={"limit": 5},
                            headers=device.headers()).status_code for _ in range(3)]
        assert codes == [200, 200, 429]


# --------------------------------------------------------------------------
# Revoking
# --------------------------------------------------------------------------


class TestRevoke:
    def test_revoking_ends_the_sign_in_and_its_refresh_fails(self, client, db_session, alice):
        laptop = _sign_in(client)
        phone = _sign_in(client)
        resp = client.delete(f"/auth/sessions/{laptop.family}", headers=phone.headers())
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "revoked" and body["current"] is False
        assert body["access_token_lifetime_seconds"] == settings.jwt_access_ttl_seconds
        minutes = settings.jwt_access_ttl_seconds // 60
        assert f"{minutes} minutes" in body["message"]

        assert _live_rows(db_session, laptop.family) == []
        row = db_session.get(m.AuthSession, uuid.UUID(laptop.session_id))
        assert row.revoked_reason == auth_sessions.USER_REVOKED
        assert _refresh(client, laptop).status_code == 401
        assert _refresh(client, phone).status_code == 200

        events = _events(db_session, security_audit.AUTH_SESSION_REVOKED, alice)
        assert len(events) == 1
        assert events[0].target_id == laptop.family

    def test_a_second_revoke_is_idempotent(self, client, db_session, alice):
        laptop = _sign_in(client)
        phone = _sign_in(client)
        assert client.delete(f"/auth/sessions/{laptop.family}",
                             headers=phone.headers()).json()["status"] == "revoked"
        again = client.delete(f"/auth/sessions/{laptop.family}", headers=phone.headers())
        assert again.status_code == 200
        assert again.json()["status"] == "already_ended"
        assert len(_events(db_session, security_audit.AUTH_SESSION_REVOKED, alice)) == 1

    def test_another_accounts_sign_in_is_a_404(self, client, db_session, alice, bob):
        mine = _sign_in(client)
        theirs = _sign_in(client, BOB)
        foreign = client.delete(f"/auth/sessions/{theirs.family}", headers=mine.headers())
        missing = client.delete(f"/auth/sessions/{uuid.uuid4()}", headers=mine.headers())
        assert foreign.status_code == 404 and missing.status_code == 404
        assert foreign.json() == missing.json()
        assert foreign.json()["detail"]["error"] == "session_not_found"
        assert len(_live_rows(db_session, theirs.family)) == 1
        assert _events(db_session, security_audit.AUTH_SESSION_REVOKED) == []
        assert client.delete("/auth/sessions/not-a-uuid",
                             headers=mine.headers()).status_code == 422

    def test_revoking_this_session_behaves_like_logout(self, client, db_session, alice):
        device = _sign_in(client)
        resp = client.delete(f"/auth/sessions/{device.family}", headers=device.headers())
        assert resp.status_code == 200 and resp.json()["current"] is True
        cleared = [v for v in resp.headers.get_list("set-cookie") if v.startswith(f"{COOKIE}=")]
        assert cleared and "max-age=0" in cleared[0].lower()
        assert _refresh(client, device).status_code == 401
        event = _events(db_session, security_audit.AUTH_SESSION_REVOKED, alice)[0]
        assert event.details_json["current"] is True

    def test_revoking_a_connector_stops_its_access_token_now(self, client, db_session, alice):
        here = _sign_in(client)
        tokens = auth_sessions.start_connector_session(
            db_session, alice, client_id="client-abc", scope="leadpilot:read")
        db_session.commit()
        family = tokens.session.family_id
        assert auth_sessions.connector_session_live(
            db_session, session_id=tokens.session.id, family_id=family, user_id=alice.id)
        resp = client.delete(f"/auth/sessions/{family}", headers=here.headers())
        assert resp.status_code == 200 and resp.json()["status"] == "revoked"
        db_session.expire_all()
        assert not auth_sessions.connector_session_live(
            db_session, session_id=tokens.session.id, family_id=family, user_id=alice.id)

    def test_sign_out_everywhere_else(self, client, db_session, alice, bob):
        one, two, here = (_sign_in(client) for _ in range(3))
        theirs = _sign_in(client, BOB)
        resp = client.post("/auth/sessions/revoke-others", headers=here.headers())
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["signed_out"] == 2
        assert body["access_token_lifetime_seconds"] == settings.jwt_access_ttl_seconds
        assert _refresh(client, one).status_code == 401
        assert _refresh(client, two).status_code == 401
        assert len(_live_rows(db_session, here.family)) == 1
        assert len(_live_rows(db_session, theirs.family)) == 1
        events = _events(db_session, security_audit.AUTH_OTHER_SESSIONS_REVOKED, alice)
        assert len(events) == 1 and events[0].details_json["sign_ins_ended"] == 2
        assert _refresh(client, here).status_code == 200

    def test_everywhere_else_needs_to_know_this_session(self, client, db_session, alice):
        other = _sign_in(client)
        here = _sign_in(client, web=False)
        resp = client.post("/auth/sessions/revoke-others", headers=here.headers(cookie=False))
        assert resp.status_code == 409
        assert resp.json()["detail"]["error"] == "current_session_unknown"
        assert len(_live_rows(db_session, other.family)) == 1
        # The native app, SDK and CLI name their session in the body, as they
        # do for /auth/logout.
        named = client.post("/auth/sessions/revoke-others",
                            json={"refresh_token": here.refresh},
                            headers=here.headers(cookie=False))
        assert named.status_code == 200 and named.json()["signed_out"] == 1
        assert here.refresh not in named.text
        assert _live_rows(db_session, other.family) == []
        assert len(_live_rows(db_session, here.family)) == 1

    def test_an_api_key_reaches_none_of_it(self, client, db_session, alice):
        device = _sign_in(client)
        _row, key = api_keys_svc.create(db_session, alice.id, "Automation")
        headers = {"X-API-Key": key}
        client.headers.pop("Authorization", None)
        for resp in (
            client.get("/auth/sessions", params={"limit": 5}, headers=headers),
            client.get("/auth/activity", params={"limit": 5}, headers=headers),
            client.delete(f"/auth/sessions/{device.family}", headers=headers),
            client.post("/auth/sessions/revoke-others",
                        json={"refresh_token": device.refresh}, headers=headers),
        ):
            assert resp.status_code == 403, resp.text
            assert resp.json()["detail"]["error"] == "security_api_key_refused"
        assert len(_live_rows(db_session, device.family)) == 1
        assert _events(db_session, security_audit.AUTH_SESSION_REVOKED) == []

    def test_revokes_are_rate_limited(self, client, alice, monkeypatch):
        from app.core.config import settings as core_settings

        device = _sign_in(client)
        monkeypatch.setattr(core_settings, "RATE_LIMIT_AI_ACTION", 1)
        first = client.delete(f"/auth/sessions/{uuid.uuid4()}", headers=device.headers())
        second = client.delete(f"/auth/sessions/{uuid.uuid4()}", headers=device.headers())
        assert (first.status_code, second.status_code) == (404, 429)


# --------------------------------------------------------------------------
# N1 -- a sign-in that has ENDED cannot sign the live ones out
# --------------------------------------------------------------------------


class TestAnEndedSignInEndsNothing:
    """Requirement (security re-review, N1): ending a sign-in refuses its
    refresh, but the access token it already holds works until it expires. A
    caller whose own sign-in cannot be shown to be LIVE must not be able to
    end any other sign-in -- all at once or one by one."""

    def _ended_and_owner(self, client, *, web):
        """(a sign-in that was signed out but still holds its access token,
        the owner's live sign-in)."""
        ended = _sign_in(client, web=web)
        owner = _sign_in(client)
        client.cookies.clear()
        out = client.post("/auth/logout", json={"refresh_token": ended.refresh})
        assert out.status_code == 204
        assert _refresh(client, ended).status_code == 401
        return ended, owner

    def test_the_reviewers_attack_everywhere_else_with_a_dead_refresh_token(
            self, client, db_session, alice):
        ended, owner = self._ended_and_owner(client, web=False)
        resp = client.post("/auth/sessions/revoke-others",
                           json={"refresh_token": ended.refresh},
                           headers=ended.headers(cookie=False))
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["error"] == "current_session_unknown"
        assert ended.refresh not in resp.text
        assert len(_live_rows(db_session, owner.family)) == 1
        assert _events(db_session, security_audit.AUTH_OTHER_SESSIONS_REVOKED) == []
        assert _refresh(client, owner).status_code == 200

    def test_the_same_attack_with_the_dead_refresh_cookie(self, client, db_session, alice):
        ended, owner = self._ended_and_owner(client, web=True)
        resp = client.post("/auth/sessions/revoke-others", headers=ended.headers())
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["error"] == "current_session_unknown"
        assert _refresh(client, owner).status_code == 200

    def test_an_expired_sign_in_is_not_live_either(self, client, db_session, alice):
        old = _sign_in(client)
        owner = _sign_in(client)
        row = db_session.get(m.AuthSession, uuid.UUID(old.session_id))
        row.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
        db_session.commit()
        resp = client.post("/auth/sessions/revoke-others", headers=old.headers())
        assert resp.status_code == 409, resp.text
        assert _refresh(client, owner).status_code == 200

    def test_a_refreshed_live_sign_in_can_still_sign_out_everywhere_else(
            self, client, db_session, alice):
        """Rotation revokes the old ROW, not the sign-in: the family is live."""
        other = _sign_in(client)
        here = _sign_in(client)
        renewed = _refresh(client, here)
        assert renewed.status_code == 200
        here = SignIn(renewed, True)
        resp = client.post("/auth/sessions/revoke-others", headers=here.headers())
        assert resp.status_code == 200 and resp.json()["signed_out"] == 1
        assert _refresh(client, other).status_code == 401
        assert _refresh(client, here).status_code == 200

    def test_an_ended_sign_in_is_not_marked_this_device(self, client, alice):
        ended, owner = self._ended_and_owner(client, web=True)
        body = client.get("/auth/sessions", params={"limit": 50},
                          headers=ended.headers()).json()
        assert body["current_known"] is False
        assert [item["current"] for item in body["items"]] == [False, False]
        # The live one is still told which it is.
        mine = client.get("/auth/sessions", params={"limit": 50},
                          headers=owner.headers()).json()
        assert mine["current_known"] is True
        assert {i["id"]: i["current"] for i in mine["items"]} == {
            owner.family: True, ended.family: False}

    def test_an_ended_sign_in_cannot_end_the_others_one_by_one(
            self, client, db_session, alice):
        for web in (True, False):
            ended, owner = self._ended_and_owner(client, web=web)
            for kwargs in ({"headers": ended.headers(cookie=web)},
                           {"headers": ended.headers(cookie=web),
                            "json": {"refresh_token": ended.refresh}}):
                resp = client.request("DELETE", f"/auth/sessions/{owner.family}", **kwargs)
                assert resp.status_code == 409, resp.text
                assert resp.json()["detail"]["error"] == "current_session_unknown"
                assert ended.refresh not in resp.text
            assert len(_live_rows(db_session, owner.family)) == 1
            assert _refresh(client, owner).status_code == 200
        assert _events(db_session, security_audit.AUTH_SESSION_REVOKED) == []

    def test_a_caller_that_names_no_sign_in_ends_nothing(self, client, db_session, alice):
        other = _sign_in(client)
        here = _sign_in(client, web=False)
        resp = client.delete(f"/auth/sessions/{other.family}",
                             headers=here.headers(cookie=False))
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["error"] == "current_session_unknown"
        assert len(_live_rows(db_session, other.family)) == 1

    def test_a_live_body_transport_sign_in_names_itself_and_ends_another(
            self, client, db_session, alice):
        """The native app, SDK and CLI hold no cookie: they name their sign-in
        in the body, as they do for revoke-others and /auth/logout."""
        other = _sign_in(client)
        here = _sign_in(client, web=False)
        resp = client.request("DELETE", f"/auth/sessions/{other.family}",
                              json={"refresh_token": here.refresh},
                              headers=here.headers(cookie=False))
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "revoked" and resp.json()["current"] is False
        assert here.refresh not in resp.text
        assert _live_rows(db_session, other.family) == []
        # ... and itself, which behaves like signing out.
        own = client.request("DELETE", f"/auth/sessions/{here.family}",
                             json={"refresh_token": here.refresh},
                             headers=here.headers(cookie=False))
        assert own.status_code == 200 and own.json()["current"] is True
        assert _live_rows(db_session, here.family) == []

    def test_another_accounts_live_sign_in_proves_nothing(self, client, db_session,
                                                          alice, bob):
        mine_ended, owner = self._ended_and_owner(client, web=False)
        theirs = _sign_in(client, BOB, web=False)
        resp = client.request("DELETE", f"/auth/sessions/{owner.family}",
                              json={"refresh_token": theirs.refresh},
                              headers=mine_ended.headers(cookie=False))
        assert resp.status_code == 409, resp.text
        others = client.post("/auth/sessions/revoke-others",
                             json={"refresh_token": theirs.refresh},
                             headers=mine_ended.headers(cookie=False))
        assert others.status_code == 409, others.text
        assert len(_live_rows(db_session, owner.family)) == 1
        assert len(_live_rows(db_session, theirs.family)) == 1

    def test_the_rule_is_in_the_service_not_only_the_route(self, client, db_session, alice):
        """A later caller of the service (a connector tool, say) gets it too."""
        from app.services import account_security

        ended, owner = self._ended_and_owner(client, web=False)
        gone, live = uuid.UUID(ended.family), uuid.UUID(owner.family)
        assert account_security.live_sign_in(db_session, alice.id, live) is True
        assert account_security.live_sign_in(db_session, alice.id, gone) is False
        assert account_security.live_sign_in(db_session, alice.id, None) is False
        with pytest.raises(ValueError):
            account_security.end_other_sign_ins(db_session, alice, gone)
        for acting in (gone, None):
            result = account_security.end_sign_in(db_session, alice, live,
                                                  acting_family_id=acting)
            assert result["status"] == account_security.CALLER_UNKNOWN
        assert len(_live_rows(db_session, owner.family)) == 1
        assert _events(db_session, security_audit.AUTH_OTHER_SESSIONS_REVOKED) == []
        assert _events(db_session, security_audit.AUTH_SESSION_REVOKED) == []

    def test_the_answers_that_change_nothing_are_unchanged(self, client, db_session,
                                                          alice, bob):
        """Not found is still 404 and already-ended is still idempotent, for
        a caller that could not have ended anything."""
        ended, owner = self._ended_and_owner(client, web=True)
        theirs = _sign_in(client, BOB)
        assert client.delete(f"/auth/sessions/{theirs.family}",
                             headers=ended.headers()).status_code == 404
        again = client.delete(f"/auth/sessions/{ended.family}", headers=ended.headers())
        assert again.status_code == 200 and again.json()["status"] == "already_ended"
        assert len(_live_rows(db_session, theirs.family)) == 1


# --------------------------------------------------------------------------
# Workspace member vs owner
# --------------------------------------------------------------------------


@pytest.fixture()
def team(db_session, alice, bob):
    """alice owns a workspace; bob is a manager in it; carol is an SDR."""
    ws = workspaces.personal_workspace(db_session, alice)
    carol = m.User(email="carol.security@example.com", email_verified=True)
    db_session.add(carol)
    db_session.commit()
    db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=bob.id, role="manager"))
    db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=carol.id, role="sdr"))
    db_session.commit()
    return ws, carol


class TestWorkspaceMember:
    def test_a_member_sees_their_own_sign_ins_not_the_owners(self, client, alice, bob, team):
        ws, _carol = team
        owner = _sign_in(client, ALICE)
        member = _sign_in(client, BOB)
        headers = {**member.headers(), "X-Workspace-Id": str(ws.id)}
        body = client.get("/auth/sessions", params={"limit": 50}, headers=headers).json()
        assert [item["id"] for item in body["items"]] == [member.family]
        # ...and cannot end the owner's sign-in from inside the workspace.
        resp = client.delete(f"/auth/sessions/{owner.family}", headers=headers)
        assert resp.status_code == 404

    def test_activity_is_the_persons_own(self, client, db_session, alice, bob, team):
        ws, carol = team
        own = _event(db_session, action=security_audit.AUTH_PASSWORD_CHANGED, user_id=bob.id,
                     at=NOW)
        on_owner = _event(db_session, action=security_audit.STRATEGY_DELETED, user_id=bob.id,
                          owner_user_id=alice.id, ip="203.0.113.20", at=NOW + timedelta(minutes=1))
        owners = _event(db_session, action=security_audit.AUTH_LOGOUT, user_id=alice.id,
                        ip="203.0.113.30", at=NOW + timedelta(minutes=2))
        colleague = _event(db_session, action=security_audit.STRATEGY_DELETED, user_id=carol.id,
                           owner_user_id=alice.id, ip="203.0.113.40",
                           at=NOW + timedelta(minutes=3))

        member_headers = {**auth_headers(bob), "X-Workspace-Id": str(ws.id)}
        seen = client.get("/auth/activity", params={"limit": 50}, headers=member_headers).json()
        assert {item["id"] for item in seen["items"]} == {str(own.id), str(on_owner.id)}
        assert all(item["by_you"] for item in seen["items"])
        text = json.dumps(seen)
        assert "203.0.113.30" not in text and "203.0.113.40" not in text

        owner_view = client.get("/auth/activity", params={"limit": 50},
                                headers=auth_headers(alice)).json()
        by_id = {item["id"]: item for item in owner_view["items"]}
        assert set(by_id) == {str(on_owner.id), str(owners.id), str(colleague.id)}
        assert by_id[str(owners.id)]["by_you"] is True
        assert by_id[str(owners.id)]["ip"] == "203.0.113.30"
        # A member's action on the owner's data is shown to the owner, without
        # the member's address or device.
        for other in (on_owner, colleague):
            assert by_id[str(other.id)]["by_you"] is False
            assert by_id[str(other.id)]["ip"] is None
            assert by_id[str(other.id)]["device"] is None
        assert "203.0.113.20" not in json.dumps(owner_view)

    def test_a_stranger_sees_nothing(self, client, db_session, alice, bob):
        _event(db_session, action=security_audit.AUTH_LOGOUT, user_id=alice.id)
        body = client.get("/auth/activity", params={"limit": 50},
                          headers=auth_headers(bob)).json()
        assert body["items"] == [] and body["total"] == 0


# --------------------------------------------------------------------------
# GET /auth/activity
# --------------------------------------------------------------------------


class TestActivity:
    def test_newest_first_with_label_time_address_and_device(self, client, db_session, alice):
        old = _event(db_session, action=security_audit.AUTH_LOGOUT, user_id=alice.id, at=NOW)
        new = _event(db_session, action=security_audit.AUTH_PASSWORD_CHANGED, user_id=alice.id,
                     agent=SAFARI_IPHONE, at=NOW + timedelta(hours=1),
                     details={"sessions_revoked": 3, "api_keys_revoked": 1})
        body = client.get("/auth/activity", params={"limit": 50},
                          headers=auth_headers(alice)).json()
        assert [item["id"] for item in body["items"]] == [str(new.id), str(old.id)]
        first = body["items"][0]
        assert first["action"] == "auth.password_changed"
        assert first["label"] == security_audit.ACTION_LABELS[security_audit.AUTH_PASSWORD_CHANGED]
        assert first["device"] == "Safari on iPhone"
        assert first["ip"] == "203.0.113.7"
        assert first["at"].startswith("2026-12-01T13:00")
        assert first["details"] == {"sessions_revoked": 3, "api_keys_revoked": 1}
        assert body["total"] == 2 and body["limit"] == 50 and body["offset"] == 0

    def test_only_allow_listed_details_are_returned(self, client, db_session, alice):
        _event(db_session, action=security_audit.AUTH_PASSWORD_RESET_REFUSED, user_id=alice.id,
               details={"reason": "expired", "note": "Dana Example said call back"})
        _event(db_session, action="mcp.set_lead_status", user_id=alice.id,
               details={"actor_channel": "mcp", "oauth_client_id": "client-abc",
                        "reason": "Dana Example asked to be removed"},
               at=NOW + timedelta(minutes=1))
        _event(db_session, action=security_audit.AUTH_PASSWORD_CHANGED, user_id=alice.id,
               details={"sessions_revoked": {"nested": "Dana Example"}},
               at=NOW + timedelta(minutes=2))
        resp = client.get("/auth/activity", params={"limit": 50}, headers=auth_headers(alice))
        assert "Dana Example" not in resp.text
        assert "client-abc" not in resp.text
        items = resp.json()["items"]
        assert items[2]["details"] == {"reason": "expired"}
        assert items[1]["details"] == {}
        assert items[0]["details"] == {}

    def test_an_unknown_action_shows_its_raw_name(self, client, db_session, alice):
        _event(db_session, action="something.new", user_id=alice.id)
        _event(db_session, action="mcp.delete_sequence", user_id=alice.id,
               at=NOW + timedelta(minutes=1))
        items = client.get("/auth/activity", params={"limit": 50},
                           headers=auth_headers(alice)).json()["items"]
        assert items[1]["label"] == "something.new"
        assert "delete_sequence" in items[0]["label"]
        assert items[0]["label"] != "mcp.delete_sequence"

    def test_pagination_is_explicit(self, client, db_session, alice):
        for minute in range(5):
            _event(db_session, action=security_audit.AUTH_LOGOUT, user_id=alice.id,
                   at=NOW + timedelta(minutes=minute))
        head = auth_headers(alice)
        page = client.get("/auth/activity", params={"limit": 2, "offset": 2}, headers=head).json()
        assert len(page["items"]) == 2 and page["total"] == 5
        assert page["limit"] == 2 and page["offset"] == 2
        assert client.get("/auth/activity", params={"limit": 0}, headers=head).status_code == 422
        assert client.get("/auth/activity", params={"limit": 101}, headers=head).status_code == 422

    def test_no_token_material_in_the_response(self, client, db_session, alice):
        device = _sign_in(client)
        client.delete(f"/auth/sessions/{device.family}", headers=device.headers())
        resp = client.get("/auth/activity", params={"limit": 50}, headers=auth_headers(alice))
        assert resp.status_code == 200 and resp.json()["total"] >= 2
        for secret in (device.refresh, device.access, device.session_id):
            assert secret not in resp.text

    def test_every_action_constant_has_a_label(self):
        """A new action added to security_audit.py without a sentence fails
        here, by name."""
        constants = {
            name: value for name, value in vars(security_audit).items()
            if name.isupper() and isinstance(value, str) and not name.endswith("_PREFIX")
        }
        assert len(constants) > 40
        missing = sorted(name for name, value in constants.items()
                         if value not in security_audit.ACTION_LABELS)
        assert missing == [], f"no plain-English label for: {missing}"
        assert set(security_audit.action_constants()) == set(constants.values())
        for action, label in security_audit.ACTION_LABELS.items():
            assert label.strip() and label != action
        unknown = set(security_audit.SAFE_DETAIL_KEYS) - set(constants.values())
        assert unknown == set()

    def test_the_action_column_can_hold_every_action(self):
        # String(60); SQLite does not enforce it and PostgreSQL does (M-100).
        for action in security_audit.action_constants():
            assert len(action) <= 60, action


# --------------------------------------------------------------------------
# What is recorded
# --------------------------------------------------------------------------


class TestSignInRecords:
    def test_a_successful_sign_in_is_recorded(self, client, db_session, alice):
        device = _sign_in(client, agent=SAFARI_IPHONE)
        events = _events(db_session, security_audit.AUTH_SIGNED_IN, alice)
        assert len(events) == 1
        assert events[0].target_type == "auth_session_family"
        assert events[0].target_id == device.family
        assert events[0].ip == "testclient" and events[0].user_agent == SAFARI_IPHONE
        assert device.refresh not in json.dumps(events[0].details_json or {})

    def test_a_failed_sign_in_is_recorded_against_the_account(self, client, db_session, alice):
        resp = _login(client, password="WrongHorse!1")
        assert resp.status_code == 401
        events = _events(db_session, security_audit.AUTH_SIGN_IN_FAILED, alice)
        assert len(events) == 1 and events[0].details_json["attempts"] == 1
        assert "WrongHorse" not in json.dumps(events[0].details_json)
        assert _events(db_session, security_audit.AUTH_SIGNED_IN) == []

    def test_the_refusal_is_identical_whether_or_not_the_account_exists(
            self, client, db_session, alice):
        known = _login(client, ALICE, password="WrongHorse!1")
        unknown = _login(client, "nobody.security@example.com", password="WrongHorse!1")
        assert known.status_code == unknown.status_code == 401
        assert known.content == unknown.content

        def stable(resp):
            return {k: v for k, v in resp.headers.items()
                    if k.lower() not in {"x-request-id", "date", "x-process-time"}}

        assert stable(known) == stable(unknown)
        # Security review M3 (2026-12-04) changed what this pinned. It used to
        # be "nothing is written for an address with no account", which put a
        # database write on the existing-account side only -- a timing
        # difference that tells an attacker which addresses have accounts.
        # Now both sides do the same work: the account gets its row, and the
        # unknown address gets a row that names NO account and keeps NOTHING
        # about the caller or the address typed.
        mine = _events(db_session, security_audit.AUTH_SIGN_IN_FAILED, alice)
        every = _events(db_session, security_audit.AUTH_SIGN_IN_FAILED)
        assert len(mine) == 1 and len(every) == 2
        nameless = next(e for e in every if e.user_id is None)
        assert nameless.owner_user_id is None and nameless.target_id is None
        assert nameless.ip is None and nameless.user_agent is None
        assert nameless.details_json == {"attempts": 1}
        assert "nobody.security" not in json.dumps(nameless.details_json)

    def test_repeated_failures_from_one_address_are_one_row(self, client, db_session, alice):
        for _ in range(4):
            assert _login(client, password="WrongHorse!1").status_code == 401
        events = _events(db_session, security_audit.AUTH_SIGN_IN_FAILED, alice)
        assert len(events) == 1
        assert events[0].details_json["attempts"] == 4

    def test_a_flood_from_many_addresses_is_capped(self, db_session, alice):
        from app.services import account_security

        def request(ip):
            return SimpleNamespace(client=SimpleNamespace(host=ip),
                                   headers={"user-agent": CHROME_WINDOWS})

        for n in range(40):
            account_security.note_failed_sign_in(
                db_session, alice, request(f"203.0.113.{n}"), now=NOW + timedelta(seconds=n))
        events = _events(db_session, security_audit.AUTH_SIGN_IN_FAILED, alice)
        assert len(events) == account_security.FAILED_SIGN_IN_ROWS_PER_WINDOW
        assert sum(e.details_json["attempts"] for e in events) == 40
        # A later window starts a new row rather than rewriting history.
        later = NOW + timedelta(seconds=account_security.FAILED_SIGN_IN_WINDOW_SECONDS + 120)
        account_security.note_failed_sign_in(db_session, alice, request("203.0.113.1"), now=later)
        events = _events(db_session, security_audit.AUTH_SIGN_IN_FAILED, alice)
        assert len(events) == account_security.FAILED_SIGN_IN_ROWS_PER_WINDOW + 1

    def test_an_audit_failure_never_fails_a_sign_in(self, client, db_session, alice,
                                                     monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("audit table unavailable")

        monkeypatch.setattr(security_audit, "record", boom)
        ok = _login(client)
        assert ok.status_code == 200, ok.text
        assert ok.json()["access_token"]
        device = SignIn(ok, True)
        assert _refresh(client, device).status_code == 200
        bad = _login(client, password="WrongHorse!1")
        assert bad.status_code == 401
        assert bad.json() == {"detail": "invalid email or password"}
        assert _events(db_session, security_audit.AUTH_SIGNED_IN) == []


class TestApiKeyRecords:
    def test_creating_and_revoking_a_key_is_recorded(self, client, db_session, test_user):
        created = client.post("/me/api-keys", json={"name": "Zapier"})
        assert created.status_code == 201, created.text
        key = created.json()
        made = _events(db_session, security_audit.API_KEY_CREATED, test_user)
        assert len(made) == 1 and made[0].target_id == key["id"]
        assert made[0].details_json == {"name": "Zapier"}
        assert client.delete(f"/me/api-keys/{key['id']}").status_code == 204
        assert client.delete(f"/me/api-keys/{key['id']}").status_code == 204
        gone = _events(db_session, security_audit.API_KEY_REVOKED, test_user)
        assert len(gone) == 1 and gone[0].target_id == key["id"]
        stored = json.dumps([e.details_json for e in made + gone]) + made[0].target_id
        assert key["key"] not in stored and key["prefix"] not in stored
        row = db_session.get(m.ApiKey, uuid.UUID(key["id"]))
        assert row.key_hash not in stored

    def test_another_accounts_key_is_a_404_and_not_recorded(self, client, db_session, alice):
        row, _key = api_keys_svc.create(db_session, alice.id, "Theirs")
        assert client.delete(f"/me/api-keys/{row.id}").status_code == 404
        assert _events(db_session, security_audit.API_KEY_REVOKED) == []

    def test_an_audit_failure_still_returns_the_key(self, client, monkeypatch):
        """The key is shown once; losing it to an audit error would strand it."""
        def boom(*args, **kwargs):
            raise RuntimeError("audit table unavailable")

        monkeypatch.setattr(security_audit, "record", boom)
        created = client.post("/me/api-keys", json={"name": "Zapier"})
        assert created.status_code == 201 and created.json()["key"].startswith("lpk_")
        assert client.delete(f"/me/api-keys/{created.json()['id']}").status_code == 204
