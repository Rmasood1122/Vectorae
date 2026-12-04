"""2-step verification (docs/features/two-step-verification.md).

Founder requirement: "Add 2-step verification" with "all options -- the user
can use any": authenticator app, email code and SMS code.

What must hold:
  * RFC 6238 one-time codes (SHA-1 vectors), current step +/-1, no replay;
  * with 2-step on, POST /auth/login returns a challenge and NO tokens, and
    writes no auth_sessions row; POST /auth/login/2fa issues the session;
  * the challenge authenticates nothing else;
  * a wrong password answers exactly as before, with or without 2-step;
  * five wrong codes kill a challenge; repeated failures lock the account for
    a bounded time IN THE DATABASE (the Redis limiter is switched off here);
  * email and SMS codes are single use and expire; SMS is refused where no
    transport delivers; recovery codes are single use;
  * the bypasses are closed: legacy refresh tokens, sessions that never passed
    the second step, password reset, API key creation, connector consent;
  * no code, secret or recovery code reaches a log line, or any response other
    than the one that has to show it.

Every clock is pinned (two_step._now); addresses are synthetic (R-S5).
"""

from __future__ import annotations

import base64
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy import select, text

from app.config import settings
from app.core.config import settings as core_settings
from app.db import models as m
from app.services import api_keys as api_keys_svc
from app.services import auth as auth_svc
from app.services import security_audit

from .conftest import auth_headers

PASSWORD = "CorrectHorse!1"
ALICE = "alice.twostep@example.com"
BOB = "bob.twostep@example.com"
PHONE = "+14155550123"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.fixture(scope="module")
def password_hash():
    # 600k PBKDF2 iterations: hash once for the module, not once per test.
    return auth_svc.hash_password(PASSWORD)


@pytest.fixture()
def two_step():
    from app.services import two_step as module  # noqa: PLC0415

    return module


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at

    def advance(self, **kw):
        self.at = self.at + timedelta(**kw)


@pytest.fixture()
def clock(two_step, monkeypatch):
    pinned = Clock(NOW)
    monkeypatch.setattr(two_step, "_now", pinned)
    return pinned


@pytest.fixture()
def structured_logs():
    """What app.core.logging.get_logger loggers emit (event + key=value).
    caplog alone does not see their fields."""
    import structlog  # noqa: PLC0415

    with structlog.testing.capture_logs() as events:
        yield events


@pytest.fixture(autouse=True)
def no_redis_limits(monkeypatch):
    """The Redis limiter fails open (M-22), so every limit asserted in this
    file must hold with it switched off."""
    for name in ("RATE_LIMIT_AUTH", "RATE_LIMIT_OTP_SEND", "RATE_LIMIT_OTP_VERIFY",
                 "RATE_LIMIT_AI_ACTION"):
        monkeypatch.setattr(core_settings, name, 0)


# The sign-in each test account acts from. Switching 2-step on ends every
# OTHER sign-in (M1), so the enrolment routes must be told which one is
# asking: _as() sends this session's refresh token the way the web app does.
_SIGN_IN: dict = {}


def _account(db, email, password_hash, **extra):
    from app.services import auth_sessions  # noqa: PLC0415

    user = m.User(email=email, password_hash=password_hash, email_verified=True, **extra)
    db.add(user)
    db.commit()
    tokens = auth_sessions.issue_session_tokens(db, user)
    _SIGN_IN[user.id] = (tokens.refresh_token, tokens.family_id)
    return user


@pytest.fixture()
def alice(db_session, password_hash):
    return _account(db_session, ALICE, password_hash, phone_number=PHONE,
                    phone_verified=True)


@pytest.fixture()
def bob(db_session, password_hash):
    return _account(db_session, BOB, password_hash)


@pytest.fixture()
def api(anon_client):
    return anon_client


def _as(user):
    refresh, _family = _SIGN_IN[user.id]
    return {**auth_headers(user), "X-Auth-Transport": "cookie",
            "Cookie": f"{settings.auth_refresh_cookie_name}={refresh}"}


def _login(api, email=ALICE, password=PASSWORD, **extra):
    return api.post("/auth/login", json={"email": email, "password": password, **extra})


def _code(two_step, secret, clock, offset=0):
    return two_step.totp_code(secret, clock.at + timedelta(seconds=30 * offset))


def _enable_totp(api, two_step, user, clock):
    """Enrol the authenticator app. Returns (secret, recovery codes)."""
    start = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                     headers=_as(user))
    assert start.status_code == 200, start.text
    secret = start.json()["secret"]
    done = api.post("/auth/two-step/totp/confirm",
                    json={"code": _code(two_step, secret, clock)}, headers=_as(user))
    assert done.status_code == 200, done.text
    # The enrolment used the current step; move on so a sign-in can use the next.
    clock.advance(seconds=30)
    return secret, done.json().get("recovery_codes")


def _last_code(messages, key="text"):
    assert messages, "nothing was sent"
    found = re.findall(r"\b(\d{6})\b", messages[-1][key])
    assert found, messages[-1][key]
    return found[0]


def _sessions(db, user):
    """Every session row of the account EXCEPT the sign-in the test itself
    acts from (_SIGN_IN): what a flow under test created."""
    db.expire_all()
    own = _SIGN_IN[user.id][1]
    return db.execute(select(m.AuthSession).where(
        m.AuthSession.user_id == user.id, m.AuthSession.family_id != own)).scalars().all()


def _events(db, action, user=None):
    db.expire_all()
    query = select(m.SecurityAuditEvent).where(m.SecurityAuditEvent.action == action)
    if user is not None:
        query = query.where(m.SecurityAuditEvent.user_id == user.id)
    return db.execute(query).scalars().all()


def _error(resp):
    detail = resp.json()["detail"]
    return detail["error"] if isinstance(detail, dict) else detail


# --------------------------------------------------------------------------
# RFC 6238
# --------------------------------------------------------------------------

class TestTotp:
    # RFC 6238 Appendix B, SHA-1 rows (8 digits there; the last 6 are what a
    # 6-digit authenticator shows for the same counter).
    @pytest.mark.parametrize("seconds,eight", [
        (59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
        (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130"),
    ])
    def test_rfc_6238_appendix_b_sha1_vectors(self, two_step, seconds, eight):
        at = datetime.fromtimestamp(seconds, tz=timezone.utc)
        assert two_step.totp_code(RFC_SECRET, at, digits=8) == eight
        assert two_step.totp_code(RFC_SECRET, at) == eight[-6:]

    def test_a_new_secret_is_160_random_bits_in_base32(self, two_step):
        first, second = two_step.new_secret(), two_step.new_secret()
        assert first != second
        assert len(base64.b32decode(first)) == 20

    def test_the_otpauth_uri_names_the_issuer_and_the_account(self, two_step):
        uri = two_step.otpauth_uri(RFC_SECRET, "someone+tag@example.com")
        assert uri.startswith("otpauth://totp/Vectorae:someone%2Btag%40example.com?")
        assert f"secret={RFC_SECRET}" in uri and "issuer=Vectorae" in uri
        assert "digits=6" in uri and "period=30" in uri


# --------------------------------------------------------------------------
# Enrolment
# --------------------------------------------------------------------------

class TestEnrolTotp:
    def test_start_needs_the_password(self, api, alice, clock):
        resp = api.post("/auth/two-step/totp/start", json={"password": "WrongHorse!1"},
                        headers=_as(alice))
        assert resp.status_code == 400 and _error(resp) == "two_step_password_incorrect"

    def test_start_returns_the_secret_and_uri_and_switches_nothing_on(
            self, api, db_session, alice, clock):
        resp = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                        headers=_as(alice))
        body = resp.json()
        assert resp.status_code == 200, resp.text
        assert body["otpauth_uri"].startswith("otpauth://totp/Vectorae:")
        assert body["secret"] in body["otpauth_uri"]
        status = api.get("/auth/two-step", headers=_as(alice)).json()
        assert status["enabled"] is False and status["methods"]["totp"]["enabled"] is False
        # A mis-scanned secret can never lock the account: sign-in is unchanged.
        assert "access_token" in _login(api).json()

    def test_a_wrong_code_does_not_enable(self, api, alice, clock):
        api.post("/auth/two-step/totp/start", json={"password": PASSWORD}, headers=_as(alice))
        resp = api.post("/auth/two-step/totp/confirm", json={"code": "000000"},
                        headers=_as(alice))
        assert resp.status_code == 400 and _error(resp) == "two_step_code_invalid"
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is False

    def test_confirm_enables_and_shows_ten_recovery_codes_once(
            self, api, db_session, two_step, alice, clock, mailbox):
        secret, codes = _enable_totp(api, two_step, alice, clock)
        assert len(codes) == 10 and len(set(codes)) == 10
        status = api.get("/auth/two-step", headers=_as(alice)).json()
        assert status["enabled"] is True and status["methods"]["totp"]["enabled"] is True
        assert status["preferred"] == "totp" and status["recovery_codes_remaining"] == 10
        assert "recovery_codes" not in status and secret not in str(status)
        # Stored as hashes only.
        stored = db_session.execute(select(m.TwoStepRecoveryCode.code_hash)).scalars().all()
        assert len(stored) == 10 and not set(stored) & set(codes)
        assert [e.details_json for e in _events(
            db_session, security_audit.AUTH_TWO_STEP_METHOD_ENABLED, alice)] == [
                {"method": "totp", "sign_ins_ended": 0}]
        # The account is told, with no code or secret in the mail.
        assert mailbox and mailbox[-1]["to"] == ALICE
        sent = mailbox[-1]["text"] + mailbox[-1]["html"] + mailbox[-1]["subject"]
        assert secret not in sent and not any(code in sent for code in codes)

    def test_the_secret_is_encrypted_in_the_row_and_can_be_rotated(
            self, db_session, api, two_step, alice, clock, monkeypatch):
        from cryptography.fernet import Fernet  # noqa: PLC0415

        from app.core import crypto  # noqa: PLC0415

        secret, _ = _enable_totp(api, two_step, alice, clock)
        raw = db_session.execute(text(
            "SELECT secret_encrypted FROM two_step_settings")).scalar_one()
        assert secret not in raw and crypto.decrypt(raw) == secret
        old_key = __import__("os").environ["ENCRYPTION_KEY"]
        monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
        monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", old_key)
        try:
            crypto.rotate_all_secrets(db_session)
            monkeypatch.delenv("ENCRYPTION_KEY_PREVIOUS")
            crypto._get_fernet.cache_clear()
            db_session.expire_all()
            rotated = db_session.execute(text(
                "SELECT secret_encrypted FROM two_step_settings")).scalar_one()
            assert rotated != raw and crypto.decrypt(rotated) == secret
        finally:
            monkeypatch.undo()
            crypto._get_fernet.cache_clear()

    def test_enabling_ends_every_other_sign_in_and_keeps_this_one(
            self, api, db_session, two_step, alice, clock, mailbox):
        """Security review M1 (replaces "existing sign-ins are not ended by
        enabling"): a sign-in that existed before 2-step was switched on never
        met the second step, so it is ended; only the one that switched it on
        is kept."""
        from app.services import auth_sessions  # noqa: PLC0415

        other = _login(api).json()
        connector = auth_sessions.start_connector_session(
            db_session, alice, client_id="client-1", scope="leadpilot:read offline_access")
        db_session.commit()
        start = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                         headers=_as(alice))
        done = api.post("/auth/two-step/totp/confirm", headers=_as(alice), json={
            "code": _code(two_step, start.json()["secret"], clock)})
        assert done.status_code == 200, done.text
        assert done.json()["other_sign_ins_ended"] == 2
        # The other browser cannot renew itself...
        refused = api.post("/auth/refresh", json={"refresh_token": other["refresh_token"]})
        assert refused.status_code == 401, refused.text
        # ...the connected app is disconnected, access token included...
        assert auth_sessions.connector_session_live(
            db_session, session_id=connector.session.id,
            family_id=connector.session.family_id, user_id=alice.id) is False
        with pytest.raises(auth_sessions.OAuthGrantError):
            auth_sessions.rotate_connector(db_session, connector.refresh_token,
                                           client_id="client-1")
        # ...and the sign-in that switched it on still refreshes.
        mine = api.post("/auth/refresh", json={"refresh_token": _SIGN_IN[alice.id][0]})
        assert mine.status_code == 200, mine.text
        db_session.expire_all()
        reasons = {row.revoked_reason for row in db_session.execute(
            select(m.AuthSession).where(m.AuthSession.user_id == alice.id,
                                        m.AuthSession.revoked_at.is_not(None))).scalars()}
        assert "two_step_enabled" in reasons
        grants = db_session.execute(select(m.TwoStepSessionGrant.reason)).scalars().all()
        assert grants == ["enrolled_here"]
        # The account is told in plain words, API keys included.
        told = mailbox[-1]["text"]
        assert "signed out" in told and "API keys were not changed" in told
        assert len(_events(db_session, security_audit.AUTH_TWO_STEP_OTHERS_SIGNED_OUT,
                           alice)) == 1

    def test_an_api_key_cannot_enrol_or_read(self, api, db_session, alice, clock):
        _row, key = api_keys_svc.create(db_session, alice.id, "Zap")
        for method, path in (("get", "/auth/two-step"), ("post", "/auth/two-step/totp/start")):
            resp = getattr(api, method)(path, headers={"X-API-Key": key},
                                        **({} if method == "get" else {"json": {"password": PASSWORD}}))
            assert resp.status_code == 403 and _error(resp) == "two_step_api_key_refused"

    def test_unauthenticated_is_refused(self, api):
        assert api.get("/auth/two-step").status_code == 401
        assert api.post("/auth/two-step/totp/start", json={"password": PASSWORD}).status_code == 401


class TestEnrolEmailAndSms:
    def test_email_is_confirmed_by_a_code_sent_to_the_account_address(
            self, api, two_step, alice, clock, mailbox):
        start = api.post("/auth/two-step/email/start", json={"password": PASSWORD},
                         headers=_as(alice))
        assert start.status_code == 200, start.text
        assert mailbox[-1]["to"] == ALICE
        code = _last_code(mailbox)
        assert code not in mailbox[-1]["subject"]      # the subject line is logged
        assert code not in start.text
        done = api.post("/auth/two-step/email/confirm", json={"code": code}, headers=_as(alice))
        assert done.status_code == 200 and len(done.json()["recovery_codes"]) == 10
        assert api.get("/auth/two-step", headers=_as(alice)).json()["methods"]["email"]["enabled"]

    def test_email_is_refused_where_the_transport_only_logs(
            self, api, alice, clock, monkeypatch, mailbox):
        monkeypatch.setattr(settings, "email_provider", "console")
        resp = api.post("/auth/two-step/email/start", json={"password": PASSWORD},
                        headers=_as(alice))
        assert resp.status_code == 409 and _error(resp) == "two_step_email_unavailable"

    def test_sms_is_confirmed_by_a_code_sent_to_the_verified_number(
            self, api, two_step, alice, clock, sms_outbox):
        start = api.post("/auth/two-step/sms/start", json={"password": PASSWORD},
                         headers=_as(alice))
        assert start.status_code == 200, start.text
        assert sms_outbox[-1]["to"] == PHONE and PHONE not in start.text
        done = api.post("/auth/two-step/sms/confirm",
                        json={"code": _last_code(sms_outbox, "body")}, headers=_as(alice))
        assert done.status_code == 200, done.text
        assert api.get("/auth/two-step", headers=_as(alice)).json()["methods"]["sms"]["enabled"]

    def test_sms_needs_a_verified_phone(self, api, bob, clock, sms_outbox):
        resp = api.post("/auth/two-step/sms/start", json={"password": PASSWORD},
                        headers=_as(bob))
        assert resp.status_code == 409 and _error(resp) == "two_step_phone_not_verified"
        assert sms_outbox == []

    @pytest.mark.parametrize("provider", ["console", ""])
    def test_sms_is_refused_when_no_transport_delivers(
            self, api, alice, clock, monkeypatch, sms_outbox, provider):
        monkeypatch.setattr(settings, "sms_provider", provider)
        resp = api.post("/auth/two-step/sms/start", json={"password": PASSWORD},
                        headers=_as(alice))
        assert resp.status_code == 409 and _error(resp) == "two_step_sms_not_configured"
        assert "not set up" in resp.json()["detail"]["message"]
        status = api.get("/auth/two-step", headers=_as(alice)).json()
        assert status["methods"]["sms"]["available"] is False

    def test_an_enrolment_code_is_single_use_and_expires(
            self, api, alice, clock, mailbox):
        api.post("/auth/two-step/email/start", json={"password": PASSWORD}, headers=_as(alice))
        code = _last_code(mailbox)
        clock.advance(minutes=10, seconds=1)
        late = api.post("/auth/two-step/email/confirm", json={"code": code}, headers=_as(alice))
        assert late.status_code == 400 and _error(late) == "two_step_code_expired"

    def test_a_second_code_inside_the_cool_down_is_refused(self, api, alice, clock, mailbox):
        api.post("/auth/two-step/email/start", json={"password": PASSWORD}, headers=_as(alice))
        again = api.post("/auth/two-step/email/start", json={"password": PASSWORD},
                         headers=_as(alice))
        assert again.status_code == 429 and _error(again) == "two_step_resend_cooldown"
        assert again.json()["detail"]["retry_after"] > 0 and len(mailbox) == 1


# --------------------------------------------------------------------------
# Sign-in
# --------------------------------------------------------------------------

class TestSignIn:
    def test_without_two_step_the_login_response_is_unchanged(self, api, alice):
        body = _login(api).json()
        assert set(body) == {"user", "access_token", "token_type", "expires_in",
                             "session_persistent", "refresh_token", "refresh_expires_in"}

    def test_the_password_alone_gives_a_challenge_and_no_session(
            self, api, db_session, two_step, alice, clock):
        _enable_totp(api, two_step, alice, clock)
        before = len(_sessions(db_session, alice))
        resp = _login(api)
        body = resp.json()
        assert resp.status_code == 200
        assert set(body) == {"two_factor_required", "challenge", "methods", "preferred"}
        assert body["two_factor_required"] is True and body["methods"] == ["totp"]
        assert "set-cookie" not in {k.lower() for k in resp.headers}
        assert len(_sessions(db_session, alice)) == before        # the database, not the body
        assert _events(db_session, security_audit.AUTH_SIGNED_IN, alice) == []

    def test_the_second_step_issues_the_session_and_records_the_factor(
            self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        challenge = _login(api, remember_me=False).json()["challenge"]
        before = len(_sessions(db_session, alice))
        resp = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        body = resp.json()
        assert resp.status_code == 200, resp.text
        assert body["user"]["email"] == ALICE and body["access_token"] and body["refresh_token"]
        assert body["session_persistent"] is False        # "keep me signed in" was carried
        assert len(_sessions(db_session, alice)) == before + 1
        assert len(_events(db_session, security_audit.AUTH_SIGNED_IN, alice)) == 1
        passed = _events(db_session, security_audit.AUTH_TWO_STEP_PASSED, alice)
        assert [e.details_json for e in passed] == [{"method": "totp"}]
        assert api.get("/auth/me", headers={
            "Authorization": f"Bearer {body['access_token']}"}).status_code == 200
        assert api.post("/auth/refresh",
                        json={"refresh_token": body["refresh_token"]}).status_code == 200

    def test_a_wrong_password_answers_the_same_with_and_without_two_step(
            self, api, two_step, alice, bob, clock):
        _enable_totp(api, two_step, alice, clock)
        with_it = _login(api, ALICE, "WrongHorse!1")
        without = _login(api, BOB, "WrongHorse!1")
        unknown = _login(api, "nobody.twostep@example.com", "WrongHorse!1")
        assert with_it.status_code == without.status_code == unknown.status_code == 401
        assert with_it.content == without.content == unknown.content

    def test_the_previous_and_next_step_are_accepted_and_no_further(
            self, api, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        clock.advance(minutes=5)
        for offset, expected in ((-2, 400), (2, 400), (-1, 200), (1, 200)):
            challenge = _login(api).json()["challenge"]
            resp = api.post("/auth/login/2fa", json={
                "challenge": challenge, "method": "totp",
                "code": _code(two_step, secret, clock, offset)})
            assert resp.status_code == expected, (offset, resp.text)

    def test_a_code_cannot_be_used_twice(self, api, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        code = _code(two_step, secret, clock)
        first = api.post("/auth/login/2fa", json={
            "challenge": _login(api).json()["challenge"], "method": "totp", "code": code})
        again = api.post("/auth/login/2fa", json={
            "challenge": _login(api).json()["challenge"], "method": "totp", "code": code})
        assert first.status_code == 200
        assert again.status_code == 400 and _error(again) == "two_step_code_invalid"

    def test_a_challenge_is_single_use(self, api, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        challenge = _login(api).json()["challenge"]
        api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        clock.advance(seconds=30)
        again = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert again.status_code == 400 and _error(again) == "two_step_challenge_invalid"

    def test_an_expired_challenge_is_refused(self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        challenge = _login(api).json()["challenge"]
        clock.advance(minutes=5, seconds=1)
        resp = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert resp.status_code == 400 and _error(resp) == "two_step_challenge_invalid"
        assert _sessions(db_session, alice) == []

    def test_a_challenge_is_not_a_credential_anywhere_else(
            self, api, db_session, two_step, alice, clock):
        _enable_totp(api, two_step, alice, clock)
        challenge = _login(api).json()["challenge"]
        assert jwt.decode(challenge, options={"verify_signature": False})["typ"] \
            == two_step.CHALLENGE_TYP
        bearer = {"Authorization": f"Bearer {challenge}"}
        for path in ("/auth/me", "/auth/sessions", "/auth/two-step", "/me/api-keys"):
            assert api.get(path, headers=bearer).status_code == 401, path
        assert api.post("/auth/refresh", json={"refresh_token": challenge}).status_code == 401
        assert _sessions(db_session, alice) == []
        # ...and an access or refresh token is not a challenge.
        other = auth_svc.issue_tokens(alice.id)
        for token in (other["access_token"], other["refresh_token"]):
            resp = api.post("/auth/login/2fa", json={
                "challenge": token, "method": "totp", "code": "123456"})
            assert resp.status_code == 400 and _error(resp) == "two_step_challenge_invalid"

    def test_another_accounts_challenge_cannot_be_completed_with_my_code(
            self, api, db_session, two_step, alice, bob, clock):
        _enable_totp(api, two_step, alice, clock)
        bob_secret, _ = _enable_totp(api, two_step, bob, clock)
        challenge = _login(api, ALICE).json()["challenge"]
        resp = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp",
            "code": _code(two_step, bob_secret, clock)})
        assert resp.status_code == 400 and _sessions(db_session, alice) == []


class TestAttemptsAndLockout:
    def test_five_wrong_codes_kill_the_challenge(self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        challenge = _login(api).json()["challenge"]
        for attempt in range(1, 6):
            resp = api.post("/auth/login/2fa", json={
                "challenge": challenge, "method": "totp", "code": "000000"})
            assert resp.status_code == 400, resp.text
            assert _error(resp) == ("two_step_code_invalid" if attempt < 5
                                    else "two_step_challenge_invalid")
        right = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert right.status_code == 400 and _error(right) == "two_step_challenge_invalid"
        assert _sessions(db_session, alice) == []
        failed = _events(db_session, security_audit.AUTH_TWO_STEP_FAILED, alice)
        assert failed and all("000000" not in str(e.details_json) for e in failed)

    def test_repeated_failures_lock_the_account_in_the_database_for_a_bounded_time(
            self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        seen = []
        for _ in range(two_step.LOCK_THRESHOLD + 2):
            challenge = _login(api).json()["challenge"]
            resp = api.post("/auth/login/2fa", json={
                "challenge": challenge, "method": "totp", "code": "000000"})
            seen.append((resp.status_code, _error(resp)))
        assert seen[two_step.LOCK_THRESHOLD - 1] == (400, "two_step_code_invalid")
        assert seen[-1] == (429, "two_step_locked")
        # The right code is refused too while the lock holds...
        challenge = _login(api).json()["challenge"]
        locked = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert locked.status_code == 429 and locked.json()["detail"]["retry_after"] > 0
        assert _sessions(db_session, alice) == []
        # ...and works again once it has run out: nobody is locked out for ever.
        clock.advance(seconds=two_step.LOCK_SECONDS + 30)
        challenge = _login(api).json()["challenge"]
        after = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert after.status_code == 200, after.text


class TestEmailAndSmsAtSignIn:
    def _enable(self, api, alice, method, outbox, key):
        api.post(f"/auth/two-step/{method}/start", json={"password": PASSWORD},
                 headers=_as(alice))
        done = api.post(f"/auth/two-step/{method}/confirm",
                        json={"code": _last_code(outbox, key)}, headers=_as(alice))
        assert done.status_code == 200, done.text
        return done.json()["recovery_codes"]

    @pytest.mark.parametrize("method,key", [("email", "text"), ("sms", "body")])
    def test_a_sent_code_signs_in_once_and_only_once(
            self, api, db_session, alice, clock, mailbox, sms_outbox, method, key):
        outbox = mailbox if method == "email" else sms_outbox
        self._enable(api, alice, method, outbox, key)
        clock.advance(minutes=2)
        login = _login(api).json()
        assert login["methods"] == [method]
        sent_before = len(outbox)
        send = api.post("/auth/login/2fa/send",
                        json={"challenge": login["challenge"], "method": method})
        assert send.status_code == 200, send.text
        assert len(outbox) == sent_before + 1
        code = _last_code(outbox, key)
        assert code not in send.text and PHONE not in send.text
        done = api.post("/auth/login/2fa", json={
            "challenge": login["challenge"], "method": method, "code": code})
        assert done.status_code == 200, done.text
        # The same code on a fresh challenge is dead.
        clock.advance(minutes=2)
        second = _login(api).json()["challenge"]
        replay = api.post("/auth/login/2fa", json={
            "challenge": second, "method": method, "code": code})
        assert replay.status_code == 400 and _error(replay) == "two_step_code_invalid"

    def test_a_sent_code_expires_after_ten_minutes(self, api, db_session, two_step, alice,
                                                   clock, mailbox):
        self._enable(api, alice, "email", mailbox, "text")
        clock.advance(minutes=2)
        row_challenge = _login(api).json()["challenge"]
        api.post("/auth/login/2fa/send", json={"challenge": row_challenge, "method": "email"})
        code = _last_code(mailbox)
        stored = db_session.execute(select(m.TwoStepCode).order_by(
            m.TwoStepCode.created_at.desc())).scalars().first()
        assert stored.code_hash != code and code not in stored.code_hash
        assert stored.expires_at.replace(tzinfo=timezone.utc) - clock.at == timedelta(minutes=10)
        # Past the code's life (the challenge is dead by then as well).
        assert two_step.code_state(db_session, stored, clock.at + timedelta(minutes=10)) \
            == "expired"

    def test_resend_cool_down_per_challenge(self, api, alice, clock, mailbox):
        self._enable(api, alice, "email", mailbox, "text")
        clock.advance(minutes=2)
        challenge = _login(api).json()["challenge"]
        first = api.post("/auth/login/2fa/send", json={"challenge": challenge, "method": "email"})
        again = api.post("/auth/login/2fa/send", json={"challenge": challenge, "method": "email"})
        assert first.status_code == 200
        assert again.status_code == 429 and _error(again) == "two_step_resend_cooldown"
        clock.advance(seconds=61)
        assert api.post("/auth/login/2fa/send", json={
            "challenge": challenge, "method": "email"}).status_code == 200

    def test_the_hourly_send_cap_is_enforced_in_the_database(
            self, api, two_step, alice, clock, mailbox):
        self._enable(api, alice, "email", mailbox, "text")
        statuses = []
        for _ in range(two_step.SENDS_PER_HOUR + 1):
            clock.advance(minutes=2)
            challenge = _login(api).json()["challenge"]
            statuses.append(_error_or_ok(api.post(
                "/auth/login/2fa/send", json={"challenge": challenge, "method": "email"})))
        assert statuses[-1] == "two_step_send_limit" and "ok" in statuses

    def test_sending_needs_a_live_challenge_and_an_enabled_method(
            self, api, alice, clock, mailbox, sms_outbox):
        self._enable(api, alice, "email", mailbox, "text")
        clock.advance(minutes=2)
        bad = api.post("/auth/login/2fa/send", json={"challenge": "nope", "method": "email"})
        assert bad.status_code == 400 and _error(bad) == "two_step_challenge_invalid"
        challenge = _login(api).json()["challenge"]
        off = api.post("/auth/login/2fa/send", json={"challenge": challenge, "method": "sms"})
        assert off.status_code == 400 and _error(off) == "two_step_method_not_enabled"
        assert sms_outbox == []

    def test_sms_at_sign_in_is_refused_when_the_transport_is_gone(
            self, api, alice, clock, sms_outbox, monkeypatch):
        self._enable(api, alice, "sms", sms_outbox, "body")
        clock.advance(minutes=2)
        monkeypatch.setattr(settings, "sms_provider", "console")
        challenge = _login(api).json()["challenge"]
        resp = api.post("/auth/login/2fa/send", json={"challenge": challenge, "method": "sms"})
        assert resp.status_code == 409 and _error(resp) == "two_step_sms_not_configured"


def _error_or_ok(resp):
    return "ok" if resp.status_code == 200 else _error(resp)


# --------------------------------------------------------------------------
# Recovery codes, regenerate, disable
# --------------------------------------------------------------------------

class TestRecoveryAndDisable:
    def test_a_recovery_code_signs_in_once(self, api, db_session, two_step, alice, clock):
        _secret, codes = _enable_totp(api, two_step, alice, clock)
        first = api.post("/auth/login/2fa", json={
            "challenge": _login(api).json()["challenge"], "method": "recovery",
            "code": codes[0]})
        assert first.status_code == 200, first.text
        again = api.post("/auth/login/2fa", json={
            "challenge": _login(api).json()["challenge"], "method": "recovery",
            "code": codes[0]})
        assert again.status_code == 400 and _error(again) == "two_step_code_invalid"
        assert len(_events(db_session, security_audit.AUTH_TWO_STEP_RECOVERY_USED, alice)) == 1
        assert api.get("/auth/two-step", headers=_as(alice)).json()[
            "recovery_codes_remaining"] == 9

    def test_regenerating_needs_password_and_factor_and_kills_the_old_set(
            self, api, two_step, alice, clock):
        secret, old = _enable_totp(api, two_step, alice, clock)
        no_factor = api.post("/auth/two-step/recovery-codes/regenerate",
                             json={"password": PASSWORD}, headers=_as(alice))
        assert no_factor.status_code == 403 and _error(no_factor) == "two_step_required"
        bad_password = api.post("/auth/two-step/recovery-codes/regenerate", json={
            "password": "WrongHorse!1", "method": "totp",
            "code": _code(two_step, secret, clock)}, headers=_as(alice))
        assert bad_password.status_code == 400
        clock.advance(seconds=30)
        resp = api.post("/auth/two-step/recovery-codes/regenerate", json={
            "password": PASSWORD, "method": "totp", "code": _code(two_step, secret, clock)},
            headers=_as(alice))
        new = resp.json()["recovery_codes"]
        assert resp.status_code == 200 and len(new) == 10 and not set(new) & set(old)
        clock.advance(seconds=30)
        stale = api.post("/auth/login/2fa", json={
            "challenge": _login(api).json()["challenge"], "method": "recovery", "code": old[1]})
        assert stale.status_code == 400

    def test_turning_it_off_needs_password_and_factor_and_deletes_everything(
            self, api, db_session, two_step, alice, clock, mailbox):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        for body in ({"password": PASSWORD},
                     {"password": PASSWORD, "method": "totp", "code": "000000"},
                     {"password": "WrongHorse!1", "method": "totp",
                      "code": _code(two_step, secret, clock)}):
            refused = api.post("/auth/two-step/disable", json=body, headers=_as(alice))
            assert refused.status_code in (400, 403), refused.text
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is True
        clock.advance(seconds=30)
        done = api.post("/auth/two-step/disable", json={
            "password": PASSWORD, "method": "totp", "code": _code(two_step, secret, clock)},
            headers=_as(alice))
        assert done.status_code == 200, done.text
        for model in (m.TwoStepSettings, m.TwoStepRecoveryCode, m.TwoStepCode,
                      m.TwoStepChallenge, m.TwoStepSessionGrant):
            assert db_session.execute(select(model)).scalars().all() == [], model.__name__
        assert "access_token" in _login(api).json()
        assert len(_events(db_session, security_audit.AUTH_TWO_STEP_DISABLED, alice)) == 1
        assert "turned off" in mailbox[-1]["text"]

    def test_a_recovery_code_can_turn_it_off(self, api, two_step, alice, clock):
        _secret, codes = _enable_totp(api, two_step, alice, clock)
        done = api.post("/auth/two-step/disable", json={
            "password": PASSWORD, "method": "recovery", "code": codes[3]}, headers=_as(alice))
        assert done.status_code == 200, done.text

    def test_removing_one_of_two_methods_keeps_two_step_on(
            self, api, db_session, two_step, alice, clock, mailbox):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        # H1: adding a method to an account that has 2-step on needs a factor.
        api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": PASSWORD, "two_step_code": _code(two_step, secret, clock)})
        clock.advance(seconds=30)
        second = api.post("/auth/two-step/email/confirm", json={"code": _last_code(mailbox)},
                          headers=_as(alice))
        assert second.status_code == 200 and "recovery_codes" not in second.json()
        assert "other_sign_ins_ended" not in second.json()
        removed = api.post("/auth/two-step/methods/totp/disable", json={
            "password": PASSWORD, "method": "totp", "code": _code(two_step, secret, clock)},
            headers=_as(alice))
        assert removed.status_code == 200, removed.text
        status = api.get("/auth/two-step", headers=_as(alice)).json()
        assert status["enabled"] is True and status["preferred"] == "email"
        assert status["methods"]["totp"]["enabled"] is False
        assert db_session.execute(text(
            "SELECT secret_encrypted FROM two_step_settings")).scalar_one() is None
        assert _login(api).json()["methods"] == ["email"]


# --------------------------------------------------------------------------
# Bypass closure
# --------------------------------------------------------------------------

class TestBypasses:
    def test_a_legacy_refresh_token_is_refused_once_two_step_is_on(
            self, api, db_session, two_step, alice, bob, clock):
        legacy_alice = auth_svc.issue_tokens(alice.id)["refresh_token"]
        legacy_bob = auth_svc.issue_tokens(bob.id)["refresh_token"]
        _enable_totp(api, two_step, alice, clock)
        refused = api.post("/auth/refresh", json={"refresh_token": legacy_alice})
        assert refused.status_code == 401 and _sessions(db_session, alice) == []
        # Unchanged for an account without it.
        assert api.post("/auth/refresh", json={"refresh_token": legacy_bob}).status_code == 200

    def test_a_session_that_never_passed_the_second_step_cannot_refresh(
            self, api, db_session, two_step, alice, clock):
        from app.services import auth_sessions  # noqa: PLC0415

        _enable_totp(api, two_step, alice, clock)
        # A session minted behind the login flow's back (a future code path, a
        # bug): it has no second-step grant.
        tokens = auth_sessions.issue_session_tokens(db_session, alice)
        resp = api.post("/auth/refresh", json={"refresh_token": tokens.refresh_token})
        assert resp.status_code == 401

    def test_signup_still_issues_tokens(self, api, clock):
        resp = api.post("/auth/signup", json={"email": "new.twostep@example.com",
                                             "password": PASSWORD})
        assert resp.status_code == 201 and resp.json()["access_token"]

    def test_a_password_reset_leaves_two_step_on(self, api, db_session, two_step, alice, clock,
                                                 mailbox):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        api.post("/auth/password-reset/request", json={"email": ALICE})
        link = re.search(r"token=([A-Za-z0-9_\-]+)", mailbox[-1]["text"]).group(1)
        new_password = "BrandNewHorse!2"
        confirm = api.post("/auth/password-reset/confirm",
                           json={"token": link, "new_password": new_password})
        assert confirm.status_code == 200 and "access_token" not in confirm.json()
        # The reset stamps the real clock; pin ours after it (M-69).
        clock.at = datetime(2099, 1, 1, tzinfo=timezone.utc)
        login = _login(api, ALICE, new_password)
        assert login.status_code == 200 and login.json().get("two_factor_required") is True
        assert "access_token" not in login.json()
        done = api.post("/auth/login/2fa", json={
            "challenge": login.json()["challenge"], "method": "totp",
            "code": _code(two_step, secret, clock)})
        assert done.status_code == 200, done.text

    def test_a_challenge_from_before_a_password_change_is_dead(
            self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        challenge = _login(api).json()["challenge"]
        alice.password_changed_at = clock.at + timedelta(seconds=5)
        db_session.commit()
        resp = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert resp.status_code == 400 and _error(resp) == "two_step_challenge_invalid"

    def test_creating_an_api_key_needs_a_fresh_code(self, api, db_session, two_step, alice,
                                                   clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        bare = api.post("/me/api-keys", json={"name": "Zap"}, headers=_as(alice))
        assert bare.status_code == 403 and _error(bare) == "two_step_required"
        wrong = api.post("/me/api-keys", json={"name": "Zap", "two_step_code": "000000"},
                         headers=_as(alice))
        assert wrong.status_code == 400
        assert db_session.execute(select(m.ApiKey)).scalars().all() == []
        ok = api.post("/me/api-keys", json={
            "name": "Zap", "two_step_code": _code(two_step, secret, clock)}, headers=_as(alice))
        assert ok.status_code == 201 and ok.json()["key"]
        assert len(_events(db_session, security_audit.AUTH_TWO_STEP_STEP_UP_PASSED, alice)) == 1
        assert len(_events(db_session, security_audit.AUTH_TWO_STEP_STEP_UP_FAILED, alice)) == 1

    def test_an_existing_api_key_keeps_working_and_cannot_mint_another(
            self, api, db_session, two_step, alice, clock):
        _row, key = api_keys_svc.create(db_session, alice.id, "Before")
        _enable_totp(api, two_step, alice, clock)
        assert api.get("/me/api-keys", headers={"X-API-Key": key}).status_code == 200
        minted = api.post("/me/api-keys", json={"name": "Second"}, headers={"X-API-Key": key})
        assert minted.status_code == 403

    def test_api_key_creation_is_unchanged_without_two_step(self, api, bob):
        assert api.post("/me/api-keys", json={"name": "Zap"},
                        headers=_as(bob)).status_code == 201

    def test_approving_a_connector_needs_a_fresh_code_and_refusing_does_not(
            self, api, db_session, two_step, alice, clock, monkeypatch):
        from app.api import oauth as oauth_api  # noqa: PLC0415

        monkeypatch.setattr(settings, "mcp_enabled", True)
        calls = []
        monkeypatch.setattr(oauth_api.oauth_server, "decide",
                            lambda db, rid, person, approve, request=None:
                            calls.append(approve) or "https://client.example/cb")
        secret, _ = _enable_totp(api, two_step, alice, clock)
        url = "/oauth/requests/abc/decision"
        bare = api.post(url, json={"approve": True}, headers=_as(alice))
        assert bare.status_code == 403 and bare.json()["detail"]["error"] == "two_step_required"
        assert calls == []
        ok = api.post(url, json={"approve": True, "two_step_code": _code(two_step, secret, clock)},
                      headers=_as(alice))
        assert ok.status_code == 200 and calls == [True]
        deny = api.post(url, json={"approve": False}, headers=_as(alice))
        assert deny.status_code == 200 and calls == [True, False]

    def test_an_action_code_by_email_works_for_step_up(self, api, alice, clock, mailbox):
        api.post("/auth/two-step/email/start", json={"password": PASSWORD}, headers=_as(alice))
        api.post("/auth/two-step/email/confirm", json={"code": _last_code(mailbox)},
                 headers=_as(alice))
        clock.advance(minutes=2)
        sent = api.post("/auth/two-step/code/send", json={"method": "email"}, headers=_as(alice))
        assert sent.status_code == 200, sent.text
        ok = api.post("/me/api-keys", json={
            "name": "Zap", "two_step_method": "email", "two_step_code": _last_code(mailbox)},
            headers=_as(alice))
        assert ok.status_code == 201, ok.text


# --------------------------------------------------------------------------
# Admin reset
# --------------------------------------------------------------------------

class TestAdminReset:
    @pytest.fixture()
    def admin(self, db_session, password_hash):
        return _account(db_session, "admin.twostep@example.com", password_hash, is_admin=True)

    def test_an_admin_turns_it_off_signs_the_user_out_and_is_named(
            self, api, db_session, two_step, alice, admin, clock, mailbox):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        signed_in = api.post("/auth/login/2fa", json={
            "challenge": _login(api).json()["challenge"], "method": "totp",
            "code": _code(two_step, secret, clock)}).json()
        resp = api.post(f"/admin/users/{alice.id}/two-step/reset", headers=_as(admin))
        body = resp.json()
        assert resp.status_code == 200, resp.text
        assert body["status"] == "reset" and body["sessions_revoked"] >= 1
        assert body["methods_removed"] == ["totp"]
        assert api.post("/auth/refresh", json={
            "refresh_token": signed_in["refresh_token"]}).status_code == 401
        assert "access_token" in _login(api).json()
        rows = _events(db_session, security_audit.AUTH_TWO_STEP_ADMIN_RESET)
        assert len(rows) == 1
        assert rows[0].user_id == admin.id and rows[0].owner_user_id == alice.id
        assert rows[0].target_id == str(alice.id)
        assert mailbox[-1]["to"] == ALICE and "administrator" in mailbox[-1]["text"]

    def test_non_admins_api_keys_and_unknown_users_are_refused(
            self, api, db_session, two_step, alice, bob, admin, clock):
        _enable_totp(api, two_step, alice, clock)
        url = f"/admin/users/{alice.id}/two-step/reset"
        assert api.post(url, headers=_as(bob)).status_code == 403
        assert api.post(url).status_code == 401
        _row, key = api_keys_svc.create(db_session, admin.id, "Admin Zap")
        assert api.post(url, headers={"X-API-Key": key}).status_code == 403
        assert api.post(f"/admin/users/{uuid.uuid4()}/two-step/reset",
                        headers=_as(admin)).status_code == 404
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is True

    def test_resetting_an_account_without_two_step_says_so(self, api, bob, admin, clock):
        resp = api.post(f"/admin/users/{bob.id}/two-step/reset", headers=_as(admin))
        assert resp.status_code == 409 and _error(resp) == "two_step_not_enabled"


# --------------------------------------------------------------------------
# Nothing secret in logs or stray responses; registration
# --------------------------------------------------------------------------

class TestSecretsStaySecret:
    def test_no_code_secret_or_recovery_code_reaches_a_log_line(
            self, api, db_session, two_step, alice, clock, mailbox, sms_outbox, caplog,
            structured_logs):
        caplog.set_level(logging.DEBUG)
        secrets_seen: list[str] = []
        secret, recovery = _enable_totp(api, two_step, alice, clock)
        secrets_seen += [secret, *recovery]
        for method, outbox, key in (("email", mailbox, "text"), ("sms", sms_outbox, "body")):
            step_up = _code(two_step, secret, clock)
            secrets_seen.append(step_up)
            started = api.post(f"/auth/two-step/{method}/start", headers=_as(alice), json={
                "password": PASSWORD, "two_step_code": step_up})
            assert started.status_code == 200, started.text
            clock.advance(seconds=30)
            secrets_seen.append(_last_code(outbox, key))
            api.post(f"/auth/two-step/{method}/confirm", json={"code": secrets_seen[-1]},
                     headers=_as(alice))
        clock.advance(minutes=2)
        login = _login(api).json()
        secrets_seen.append(login["challenge"])
        for method, outbox, key in (("email", mailbox, "text"), ("sms", sms_outbox, "body")):
            api.post("/auth/login/2fa/send", json={"challenge": login["challenge"],
                                                   "method": method})
            secrets_seen.append(_last_code(outbox, key))
        api.post("/auth/login/2fa", json={"challenge": login["challenge"], "method": "email",
                                          "code": "000000"})
        totp = _code(two_step, secret, clock)
        secrets_seen.append(totp)
        done = api.post("/auth/login/2fa", json={"challenge": login["challenge"],
                                                 "method": "totp", "code": totp})
        assert done.status_code == 200, done.text
        api.post("/auth/login/2fa", json={
            "challenge": _login(api).json()["challenge"], "method": "recovery",
            "code": recovery[0]})
        logged = "\n".join(record.getMessage() + " " + str(record.__dict__.get("event", ""))
                           + " " + str(getattr(record, "args", "")) for record in caplog.records)
        assert logged, "the flow logged nothing, so this test proves nothing"
        logged += "\n" + "\n".join(str(event) for event in structured_logs)
        for value in secrets_seen:
            assert value not in logged
        # ...and not in the audit rows either.
        details = " ".join(str(e.details_json) for e in db_session.execute(
            select(m.SecurityAuditEvent)).scalars())
        for value in secrets_seen:
            assert value not in details

    def test_the_status_and_activity_views_carry_no_secret(
            self, api, db_session, two_step, alice, clock):
        secret, recovery = _enable_totp(api, two_step, alice, clock)
        status = api.get("/auth/two-step", headers=_as(alice)).text
        activity = api.get("/auth/activity", headers=_as(alice))
        assert activity.status_code == 200
        for value in (secret, *recovery):
            assert value not in status and value not in activity.text
        labels = [item["label"] for item in activity.json()["items"]]
        assert any("2-step" in label for label in labels)

    def test_a_refused_request_does_not_echo_what_was_typed(self, api, two_step, alice, clock):
        """M-101: a pydantic constraint on a secret echoes it in the 422."""
        long_password = "p" * 5000
        resp = api.post("/auth/two-step/totp/start", json={"password": long_password},
                        headers=_as(alice))
        assert resp.status_code in (400, 422) and long_password not in resp.text
        resp = api.post("/auth/two-step/totp/confirm", json={"code": "9" * 400},
                        headers=_as(alice))
        assert "9" * 400 not in resp.text


class TestRegistration:
    TABLES = ("two_step_settings", "two_step_recovery_codes", "two_step_codes",
              "two_step_challenges", "two_step_session_grants")

    def test_every_table_is_exported_and_erased(self):
        from app.services import account_erasure as ae  # noqa: PLC0415
        from app.services import account_export as ax  # noqa: PLC0415

        for name in self.TABLES:
            assert ax.OWNERSHIP.get(name) == ["user_id"], name
            assert name in ae.DELETED, name

    def test_the_export_redacts_every_secret_column(self, api, db_session, two_step, alice,
                                                   clock, mailbox):
        from app.services import account_export as ax  # noqa: PLC0415

        secret, recovery = _enable_totp(api, two_step, alice, clock)
        # A secret shown but not yet confirmed is ciphertext too, and is redacted.
        row = db_session.execute(select(m.TwoStepSettings)).scalar_one()
        row.pending_secret_encrypted = row.secret_encrypted
        db_session.commit()
        out = ax.build(db_session, alice.id)["tables"]
        row = out["two_step_settings"][0]
        assert row["secret_encrypted"] == ax.REDACTED
        assert row["pending_secret_encrypted"] == ax.REDACTED
        assert row["totp_enabled_at"] is not None
        assert all(r["code_hash"] == ax.REDACTED for r in out["two_step_recovery_codes"])
        assert secret not in str(out) and not any(code in str(out) for code in recovery)

    def test_erasing_the_account_removes_every_row(self, api, db_session, two_step, alice,
                                                  clock):
        from app.services import account_erasure as ae  # noqa: PLC0415

        _enable_totp(api, two_step, alice, clock)
        _login(api)
        ae.erase_account(db_session, alice, now=NOW)
        db_session.commit()
        for model in (m.TwoStepSettings, m.TwoStepRecoveryCode, m.TwoStepCode,
                      m.TwoStepChallenge, m.TwoStepSessionGrant):
            assert db_session.execute(select(model)).scalars().all() == [], model.__name__

    def test_every_error_code_is_registered_in_errors_md(self, two_step):
        from pathlib import Path  # noqa: PLC0415

        registered = set(re.findall(r"^\| `([a-z0-9_]+)` \|",
                                    (Path(__file__).resolve().parents[1] / "ERRORS.md").read_text(encoding="utf-8"), re.M))
        assert set(two_step.ERROR_CODES) - registered == set()

    def test_the_routes_are_rate_limited_inside_the_handler(self, api, alice, clock,
                                                            monkeypatch):
        import app.api.two_step as routes  # noqa: PLC0415

        calls = []
        monkeypatch.setattr(routes, "enforce_rate_limit",
                            lambda identity, scope, setting, window=3600:
                            calls.append((identity, scope)))
        api.post("/auth/two-step/totp/start", json={"password": PASSWORD}, headers=_as(alice))
        api.post("/auth/login/2fa", json={"challenge": "x", "method": "totp", "code": "1"})
        api.post("/auth/login/2fa/send", json={"challenge": "x", "method": "email"})
        scopes = {scope for _identity, scope in calls}
        assert {"two_step_enrol", "two_step_login", "two_step_send"} <= scopes
