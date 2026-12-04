"""2-step verification: the findings of the 2026-12-04 security review.

The review FAILED the feature (docs/features/two-step-verification.md,
"Security review"). Each class below is one finding, reproduced the way the
reviewer's proof did it, then asserted closed; the last class kills the ten
mutants the review left alive (it removed a protection and every existing
test still passed).

  H1  password + any live session could ENROL a factor on an account that
      already had 2-step on, then sign in with it and turn 2-step off;
  M1  sessions that existed before 2-step was switched on renewed for ever;
  M2  a suspended account was given tokens, challenges and emailed codes;
  M3  an unknown address answered ~40x faster than a wrong password;
  M4  no second factor on invitations, role changes or a password change;
  M5  an API key (or a stolen session) could lock the owner out of sign-in;
  L1  attempt limits were read-then-increment;
  L2  nobody was told about repeated wrong codes;
  L3  a password holder could expire the owner's code and spend the hourly
      allowance;
  L5  the admin reset had no limit and no second factor of its own;
  S1  admin actions showed as "a member of your workspace";
  S2  the rotation grace window outlived a sign-out;
  S3  a pre-session refresh token survived "sign out everywhere else".

Every clock is pinned (two_step._now); addresses are synthetic (R-S5).
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace

import jwt
import pytest
from sqlalchemy import func, select, update

from app.config import settings
from app.db import models as m
from app.services import api_keys as api_keys_svc
from app.services import auth as auth_svc
from app.services import auth_sessions, security_audit, workspaces

from .conftest import auth_headers
from .test_two_step import (  # noqa: F401 -- fixtures are used by name
    ALICE,
    BOB,
    NOW,
    PASSWORD,
    PHONE,
    _account,
    _as,
    _code,
    _enable_totp,
    _error,
    _events,
    _last_code,
    _login,
    _sessions,
    _SIGN_IN,
    alice,
    api,
    bob,
    clock,
    no_redis_limits,
    password_hash,
    two_step,
)


def _bearer(access_token: str) -> dict:
    return {"Authorization": f"Bearer {access_token}"}


def _enable_email(api, user, mailbox):
    start = api.post("/auth/two-step/email/start", json={"password": PASSWORD},
                     headers=_as(user))
    assert start.status_code == 200, start.text
    done = api.post("/auth/two-step/email/confirm", json={"code": _last_code(mailbox)},
                    headers=_as(user))
    assert done.status_code == 200, done.text
    return done.json()["recovery_codes"]


def _sign_in_with(api, two_step, secret, clock, email=ALICE):
    challenge = _login(api, email).json()["challenge"]
    return api.post("/auth/login/2fa", json={
        "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})


def _signed_in_from(db, two_step, user, ip, *, second_step=True):
    """A sign-in of this account made from `ip`. With second_step it is what
    POST /auth/login/2fa leaves behind (the session row carrying the caller's
    address, and its grant); without, a password-only sign-in."""
    request = SimpleNamespace(client=SimpleNamespace(host=ip), headers={})
    tokens = auth_sessions.issue_session_tokens(db, user, request=request)
    if second_step:
        two_step.grant_family(db, user.id, tokens.family_id, two_step.GRANT_SECOND_STEP)
        db.commit()
    return tokens


def _settings_row(db, user):
    db.expire_all()
    return db.execute(select(m.TwoStepSettings).where(
        m.TwoStepSettings.user_id == user.id)).scalar_one_or_none()


# --------------------------------------------------------------------------
# H1 -- adding a factor needs a factor
# --------------------------------------------------------------------------

class TestH1AddingAFactorNeedsAFactor:
    def test_attack_a_an_authenticator_cannot_be_added_with_the_password_alone(
            self, api, db_session, two_step, alice, clock, mailbox):
        """The reviewer's attack A: signed in before the owner enabled 2-step,
        knows the password, has no second factor."""
        attacker = _bearer(_login(api).json()["access_token"])
        _enable_email(api, alice, mailbox)
        clock.advance(seconds=120)
        start = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                         headers=attacker)
        assert start.status_code == 403, start.text
        assert _error(start) == "two_step_required"
        assert "secret" not in start.text and "otpauth" not in start.text
        row = _settings_row(db_session, alice)
        assert row.pending_secret_encrypted is None and row.totp_enabled_at is None
        assert api.get("/auth/two-step", headers=_as(alice)).json()["methods"][
            "totp"]["enabled"] is False

    def test_attack_a_an_email_code_cannot_be_added_with_the_password_alone(
            self, api, db_session, two_step, alice, clock, mailbox):
        attacker = _bearer(_login(api).json()["access_token"])
        _enable_totp(api, two_step, alice, clock)
        sent_before = len(mailbox)
        start = api.post("/auth/two-step/email/start", json={"password": PASSWORD},
                         headers=attacker)
        assert start.status_code == 403 and _error(start) == "two_step_required"
        assert len(mailbox) == sent_before          # no code left the building
        assert db_session.execute(select(m.TwoStepCode)).scalars().all() == []

    def test_attack_a_a_phone_verified_afterwards_is_not_a_factor(
            self, api, db_session, two_step, bob, clock, sms_outbox):
        """/onboarding/phone/send|verify need only a session. A number
        verified AFTER 2-step was on must not become a way in."""
        _enable_totp(api, two_step, bob, clock)
        attacker = _bearer(auth_svc.issue_tokens(bob.id)["access_token"])
        bob.phone_number, bob.phone_verified = PHONE, True     # the attacker's phone
        db_session.commit()
        start = api.post("/auth/two-step/sms/start", json={"password": PASSWORD},
                         headers=attacker)
        assert start.status_code == 403 and _error(start) == "two_step_required"
        assert sms_outbox == []
        assert _login(api, BOB).json()["methods"] == ["totp"]

    def test_a_wrong_factor_does_not_add_one_and_the_right_one_does(
            self, api, db_session, two_step, alice, clock, mailbox):
        secret, recovery = _enable_totp(api, two_step, alice, clock)
        wrong = api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": PASSWORD, "two_step_code": "000000"})
        assert wrong.status_code == 400 and _error(wrong) == "two_step_code_invalid"
        bad_password = api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": "WrongHorse!1", "two_step_code": _code(two_step, secret, clock)})
        assert bad_password.status_code == 400
        assert _error(bad_password) == "two_step_password_incorrect"
        clock.advance(seconds=30)
        right = api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": PASSWORD, "two_step_code": _code(two_step, secret, clock)})
        assert right.status_code == 200, right.text
        done = api.post("/auth/two-step/email/confirm", headers=_as(alice),
                        json={"code": _last_code(mailbox)})
        assert done.status_code == 200 and "recovery_codes" not in done.json()
        passed = _events(db_session, security_audit.AUTH_TWO_STEP_STEP_UP_PASSED, alice)
        assert [e.details_json["action"] for e in passed] == ["method_add"]

    def test_a_recovery_code_can_stand_in_for_the_factor(
            self, api, two_step, alice, clock, mailbox):
        _secret, recovery = _enable_totp(api, two_step, alice, clock)
        start = api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": PASSWORD, "two_step_method": "recovery",
            "two_step_code": recovery[0]})
        assert start.status_code == 200, start.text

    def test_the_first_enrolment_is_still_password_only(
            self, api, two_step, alice, clock):
        secret, recovery = _enable_totp(api, two_step, alice, clock)
        assert len(recovery) == 10
        assert _sign_in_with(api, two_step, secret, clock).status_code == 200

    def test_an_enrolment_started_before_two_step_was_on_cannot_be_finished_after(
            self, api, db_session, two_step, alice, clock, mailbox):
        """Otherwise the attack only needs to be started a few minutes
        earlier: start (password only), wait for the owner to enable, confirm."""
        theirs = _login(api).json()
        early = api.post("/auth/two-step/totp/start", headers=_bearer(theirs["access_token"]),
                         json={"password": PASSWORD, "refresh_token": theirs["refresh_token"]})
        assert early.status_code == 200, early.text
        _enable_email(api, alice, mailbox)
        late = api.post("/auth/two-step/totp/confirm", headers=_bearer(theirs["access_token"]),
                        json={"code": _code(two_step, early.json()["secret"], clock),
                              "refresh_token": theirs["refresh_token"]})
        assert late.status_code == 409 and _error(late) == "two_step_not_started"
        assert _login(api).json()["methods"] == ["email"]

    def test_a_pending_emailed_enrolment_code_dies_when_another_method_goes_on(
            self, api, db_session, two_step, alice, clock, mailbox):
        api.post("/auth/two-step/email/start", json={"password": PASSWORD}, headers=_as(alice))
        pending = _last_code(mailbox)
        _enable_totp(api, two_step, alice, clock)
        late = api.post("/auth/two-step/email/confirm", json={"code": pending},
                        headers=_as(alice))
        assert late.status_code == 400, late.text
        assert _login(api).json()["methods"] == ["totp"]

    def test_changing_the_preferred_method_needs_password_and_factor(
            self, api, two_step, alice, clock, mailbox):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": PASSWORD, "two_step_code": _code(two_step, secret, clock)})
        api.post("/auth/two-step/email/confirm", headers=_as(alice),
                 json={"code": _last_code(mailbox)})
        clock.advance(seconds=30)
        for body, status, error in (
                ({"method": "email"}, 422, None),
                ({"method": "email", "password": PASSWORD}, 403, "two_step_required"),
                ({"method": "email", "password": "WrongHorse!1",
                  "two_step_code": _code(two_step, secret, clock)}, 400,
                 "two_step_password_incorrect")):
            resp = api.put("/auth/two-step/preferred", json=body, headers=_as(alice))
            assert resp.status_code == status, resp.text
            if error:
                assert _error(resp) == error
        assert api.get("/auth/two-step", headers=_as(alice)).json()["preferred"] == "totp"
        clock.advance(seconds=30)
        ok = api.put("/auth/two-step/preferred", headers=_as(alice), json={
            "method": "email", "password": PASSWORD,
            "two_step_code": _code(two_step, secret, clock)})
        assert ok.status_code == 200 and ok.json() == {"preferred": "email"}


# --------------------------------------------------------------------------
# M1 -- switching it on ends every other sign-in
# --------------------------------------------------------------------------

class TestM1EnablingEndsOtherSignIns:
    def test_the_reviewers_attack_d_an_old_session_stops_renewing(
            self, api, db_session, two_step, alice, clock):
        old = _login(api).json()
        _enable_totp(api, two_step, alice, clock)
        resp = api.post("/auth/refresh", json={"refresh_token": old["refresh_token"]})
        assert resp.status_code == 401, resp.text
        assert db_session.execute(select(m.TwoStepSessionGrant.reason)).scalars().all() \
            == ["enrolled_here"]

    def test_it_is_refused_when_this_sign_in_cannot_be_identified(
            self, api, db_session, two_step, alice, clock):
        other = _login(api).json()
        bare = auth_headers(alice)                  # an access token, no refresh cookie
        start = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                         headers=bare)
        assert start.status_code == 409 and _error(start) == "two_step_session_unknown"
        assert "secret" not in start.text
        assert _settings_row(db_session, alice) is None
        # Started properly, confirmed blind: refused BEFORE the code is used,
        # nothing is switched on and nobody is signed out.
        started = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                           headers=_as(alice))
        code = _code(two_step, started.json()["secret"], clock)
        blind = api.post("/auth/two-step/totp/confirm", json={"code": code}, headers=bare)
        assert blind.status_code == 409 and _error(blind) == "two_step_session_unknown"
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is False
        assert api.post("/auth/refresh",
                        json={"refresh_token": other["refresh_token"]}).status_code == 200
        done = api.post("/auth/two-step/totp/confirm", json={"code": code},
                        headers=_as(alice))
        assert done.status_code == 200, done.text

    def test_another_accounts_or_a_connectors_session_does_not_count(
            self, api, db_session, two_step, alice, bob, clock):
        connector = auth_sessions.start_connector_session(
            db_session, alice, client_id="client-1", scope="leadpilot:read offline_access")
        db_session.commit()
        ended = auth_sessions.issue_session_tokens(db_session, alice)
        auth_sessions.revoke(db_session, ended.refresh_token)
        for token in (_SIGN_IN[bob.id][0], connector.refresh_token, ended.refresh_token,
                      "not-a-token"):
            resp = api.post("/auth/two-step/totp/start", headers=auth_headers(alice),
                            json={"password": PASSWORD, "refresh_token": token})
            assert resp.status_code == 409, resp.text
            assert _error(resp) == "two_step_session_unknown"

    def test_a_body_transport_client_names_its_session_in_the_body(
            self, api, db_session, two_step, alice, clock):
        """The native app and the SDK hold no cookie."""
        mine = _login(api).json()
        headers = _bearer(mine["access_token"])
        start = api.post("/auth/two-step/totp/start", headers=headers, json={
            "password": PASSWORD, "refresh_token": mine["refresh_token"]})
        assert start.status_code == 200, start.text
        done = api.post("/auth/two-step/totp/confirm", headers=headers, json={
            "code": _code(two_step, start.json()["secret"], clock),
            "refresh_token": mine["refresh_token"]})
        assert done.status_code == 200, done.text
        assert done.json()["other_sign_ins_ended"] == 1        # the fixture's sign-in
        assert api.post("/auth/refresh",
                        json={"refresh_token": mine["refresh_token"]}).status_code == 200
        assert api.post("/auth/refresh",
                        json={"refresh_token": _SIGN_IN[alice.id][0]}).status_code == 401

    def test_n1_the_sign_in_it_ended_cannot_sign_the_owner_out(
            self, api, db_session, two_step, alice, clock):
        """Security re-review N1. The sign-in that switching 2-step on ENDED
        still holds a working access token and its dead refresh token: it
        must not be able to name itself as "this device" and end the rest."""
        old = _login(api).json()        # someone with the password, before 2-step
        _enable_totp(api, two_step, alice, clock)
        assert api.post("/auth/refresh",
                        json={"refresh_token": old["refresh_token"]}).status_code == 401
        headers = _bearer(old["access_token"])
        resp = api.post("/auth/sessions/revoke-others", headers=headers,
                        json={"refresh_token": old["refresh_token"]})
        assert resp.status_code == 409, resp.text
        assert _error(resp) == "current_session_unknown"
        one = api.request("DELETE", f"/auth/sessions/{_SIGN_IN[alice.id][1]}",
                          headers=headers, json={"refresh_token": old["refresh_token"]})
        assert one.status_code == 409 and _error(one) == "current_session_unknown"
        assert _events(db_session, security_audit.AUTH_OTHER_SESSIONS_REVOKED) == []
        assert _events(db_session, security_audit.AUTH_SESSION_REVOKED) == []
        # The owner's sign-in -- the one that switched 2-step on -- still renews.
        assert api.post("/auth/refresh",
                        json={"refresh_token": _SIGN_IN[alice.id][0]}).status_code == 200

    def test_api_keys_are_not_revoked(self, api, db_session, two_step, alice, clock):
        _row, key = api_keys_svc.create(db_session, alice.id, "Zap")
        _enable_totp(api, two_step, alice, clock)
        assert api.get("/me/api-keys", headers={"X-API-Key": key}).status_code == 200

    def test_adding_a_second_method_signs_nobody_out(
            self, api, db_session, two_step, alice, clock, mailbox):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        signed_in = _sign_in_with(api, two_step, secret, clock).json()
        clock.advance(seconds=30)
        api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": PASSWORD, "two_step_code": _code(two_step, secret, clock)})
        done = api.post("/auth/two-step/email/confirm", headers=_as(alice),
                        json={"code": _last_code(mailbox)})
        assert done.status_code == 200 and "other_sign_ins_ended" not in done.json()
        assert api.post("/auth/refresh", json={
            "refresh_token": signed_in["refresh_token"]}).status_code == 200


# --------------------------------------------------------------------------
# M2 -- a suspended account gets nothing
# --------------------------------------------------------------------------

class TestM2SuspendedAccounts:
    def test_no_challenge_for_a_suspended_account(
            self, api, db_session, two_step, alice, clock):
        _enable_totp(api, two_step, alice, clock)
        alice.is_suspended = True
        db_session.commit()
        resp = _login(api)
        assert resp.status_code == 403 and resp.json() == {"detail": "account suspended"}
        assert db_session.execute(select(m.TwoStepChallenge)).scalars().all() == []
        # ...and only for someone who has the password.
        wrong = _login(api, ALICE, "WrongHorse!1")
        unknown = _login(api, "nobody.twostep@example.com", "WrongHorse!1")
        assert wrong.status_code == 401 and wrong.content == unknown.content

    def test_suspended_between_the_password_and_the_code(
            self, api, db_session, two_step, alice, clock, mailbox):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": PASSWORD, "two_step_code": _code(two_step, secret, clock)})
        api.post("/auth/two-step/email/confirm", headers=_as(alice),
                 json={"code": _last_code(mailbox)})
        clock.advance(seconds=120)
        challenge = _login(api).json()["challenge"]
        alice.is_suspended = True
        db_session.commit()
        sent_before = len(mailbox)
        send = api.post("/auth/login/2fa/send", json={"challenge": challenge,
                                                      "method": "email"})
        assert send.status_code == 403 and send.json() == {"detail": "account suspended"}
        assert len(mailbox) == sent_before
        done = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert done.status_code == 403 and done.json() == {"detail": "account suspended"}
        assert "access_token" not in done.text
        assert _sessions(db_session, alice) == []
        assert _events(db_session, security_audit.AUTH_SIGNED_IN, alice) == []
        assert _events(db_session, security_audit.AUTH_TWO_STEP_PASSED, alice) == []


# --------------------------------------------------------------------------
# M3 -- the same work whether or not the address has an account
# --------------------------------------------------------------------------

class TestM3NoEnumerationByTiming:
    @pytest.fixture()
    def counted(self, monkeypatch):
        """How many PBKDF2 runs and bookkeeping writes one request cost.
        Counts, not wall-clock time: a timing assertion is a flaky test."""
        from app.services import account_security  # noqa: PLC0415

        calls = {"pbkdf2": 0, "noted": 0}
        real_pbkdf2 = auth_svc.hashlib.pbkdf2_hmac
        real_note = account_security.note_failed_sign_in

        def pbkdf2(*args, **kwargs):
            calls["pbkdf2"] += 1
            return real_pbkdf2(*args, **kwargs)

        def note(*args, **kwargs):
            calls["noted"] += 1
            return real_note(*args, **kwargs)

        monkeypatch.setattr(auth_svc.hashlib, "pbkdf2_hmac", pbkdf2)
        monkeypatch.setattr(account_security, "note_failed_sign_in", note)
        return calls

    def _cost(self, api, counted, email):
        counted.update(pbkdf2=0, noted=0)
        resp = _login(api, email, "WrongHorse!1")
        assert resp.status_code == 401
        return dict(counted)

    def test_one_password_hash_and_one_write_on_every_refused_path(
            self, api, db_session, alice, counted):
        passwordless = m.User(email="preauth.twostep@example.com", email_verified=True)
        db_session.add(passwordless)
        db_session.commit()
        known = self._cost(api, counted, ALICE)
        unknown = self._cost(api, counted, "nobody.twostep@example.com")
        no_password = self._cost(api, counted, passwordless.email)
        assert known == unknown == no_password == {"pbkdf2": 1, "noted": 1}

    def test_the_dummy_hash_is_a_real_one_with_the_real_cost(self):
        algo, iterations, _salt, _digest = auth_svc._DUMMY_PASSWORD_HASH.split("$")
        assert algo == "pbkdf2_sha256" and int(iterations) == auth_svc._PBKDF2_ITERATIONS
        # ...and nobody can sign in with it.
        assert auth_svc.verify_login_password("", None) is False
        assert auth_svc.verify_login_password("anything-at-all", "") is False

    def test_the_row_for_an_unknown_address_is_bounded_and_names_nobody(
            self, api, db_session, alice):
        for n in range(12):
            _login(api, f"nobody{n}.twostep@example.com", "WrongHorse!1")
        rows = [e for e in _events(db_session, security_audit.AUTH_SIGN_IN_FAILED)
                if e.user_id is None]
        assert len(rows) == 1 and rows[0].details_json["attempts"] == 12
        assert rows[0].ip is None and rows[0].user_agent is None
        assert rows[0].owner_user_id is None
        assert "nobody" not in str(rows[0].details_json)
        # Nobody's activity shows it.
        seen = api.get("/auth/activity", headers=_as(alice)).json()
        assert all(item["action"] != security_audit.AUTH_SIGN_IN_FAILED
                   for item in seen["items"])


# --------------------------------------------------------------------------
# M4 -- standing access needs a second factor
# --------------------------------------------------------------------------

class TestM4StepUpOnStandingAccess:
    INVITE = {"email": "new.member@example.com", "role": "sdr"}

    def test_an_invitation_needs_a_fresh_code(self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        bare = api.post("/workspaces/current/invitations", json=self.INVITE,
                        headers=_as(alice))
        assert bare.status_code == 403 and _error(bare) == "two_step_required"
        assert bare.json()["detail"]["methods"] == ["totp"]
        wrong = api.post("/workspaces/current/invitations", headers=_as(alice),
                         json={**self.INVITE, "two_step_code": "000000"})
        assert wrong.status_code == 400 and _error(wrong) == "two_step_code_invalid"
        assert db_session.execute(select(m.WorkspaceInvitation)).scalars().all() == []
        ok = api.post("/workspaces/current/invitations", headers=_as(alice), json={
            **self.INVITE, "two_step_code": _code(two_step, secret, clock)})
        assert ok.status_code == 201, ok.text
        assert len(db_session.execute(select(m.WorkspaceInvitation)).scalars().all()) == 1
        passed = _events(db_session, security_audit.AUTH_TWO_STEP_STEP_UP_PASSED, alice)
        assert [e.details_json["action"] for e in passed] == ["workspace_invite"]

    def test_an_invitation_is_unchanged_without_two_step(self, api, bob):
        resp = api.post("/workspaces/current/invitations", json=self.INVITE, headers=_as(bob))
        assert resp.status_code == 201, resp.text

    def test_an_api_key_cannot_invite_once_two_step_is_on(
            self, api, db_session, two_step, alice, clock):
        _row, key = api_keys_svc.create(db_session, alice.id, "Zap")
        _enable_totp(api, two_step, alice, clock)
        resp = api.post("/workspaces/current/invitations", headers={"X-API-Key": key},
                        json={**self.INVITE, "two_step_code": "000000"})
        assert resp.status_code == 403 and _error(resp) == "two_step_api_key_refused"
        assert _settings_row(db_session, alice).step_up_failed_attempts == 0

    def test_a_role_change_needs_a_fresh_code(self, api, db_session, two_step, alice, bob,
                                              clock):
        ws = workspaces.personal_workspace(db_session, alice)
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=bob.id, role="viewer"))
        db_session.commit()
        secret, _ = _enable_totp(api, two_step, alice, clock)
        url = f"/workspaces/current/members/{bob.id}"
        bare = api.patch(url, json={"role": "manager"}, headers=_as(alice))
        assert bare.status_code == 403 and _error(bare) == "two_step_required"
        assert workspaces.role_in(db_session, ws.id, bob.id) == "viewer"
        ok = api.patch(url, headers=_as(alice), json={
            "role": "manager", "two_step_code": _code(two_step, secret, clock)})
        assert ok.status_code == 200, ok.text
        db_session.expire_all()
        assert workspaces.role_in(db_session, ws.id, bob.id) == "manager"

    def test_changing_the_password_needs_a_fresh_code(
            self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        body = {"current_password": PASSWORD, "new_password": "BrandNewHorse!2"}
        before = alice.password_hash
        bare = api.post("/auth/change-password", json=body, headers=_as(alice))
        assert bare.status_code == 403 and _error(bare) == "two_step_required"
        wrong = api.post("/auth/change-password", headers=_as(alice),
                         json={**body, "two_step_code": "000000"})
        assert wrong.status_code == 400
        db_session.expire_all()
        assert db_session.get(m.User, alice.id).password_hash == before
        ok = api.post("/auth/change-password", headers=_as(alice), json={
            **body, "two_step_code": _code(two_step, secret, clock)})
        assert ok.status_code == 200, ok.text
        db_session.expire_all()
        assert db_session.get(m.User, alice.id).password_hash != before

    def test_changing_the_password_is_unchanged_without_two_step(self, api, bob):
        resp = api.post("/auth/change-password", headers=_as(bob), json={
            "current_password": PASSWORD, "new_password": "BrandNewHorse!2"})
        assert resp.status_code == 200, resp.text


# --------------------------------------------------------------------------
# M5 -- nobody else can lock the owner out of signing in
# --------------------------------------------------------------------------

class TestM5TheSignInLockIsItsOwn:
    def test_attack_e_an_api_key_never_gets_to_guess(
            self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        _row, key = api_keys_svc.create(db_session, alice.id, "zap")
        seen = set()
        for _ in range(two_step.LOCK_THRESHOLD + 1):
            resp = api.post("/me/api-keys", headers={"X-API-Key": key},
                            json={"name": "x", "two_step_code": "000000"})
            seen.add((resp.status_code, _error(resp)))
        assert seen == {(403, "two_step_api_key_refused")}
        row = _settings_row(db_session, alice)
        assert row.failed_attempts == 0 and row.step_up_failed_attempts == 0
        assert _events(db_session, security_audit.AUTH_TWO_STEP_STEP_UP_FAILED, alice) == []
        assert _sign_in_with(api, two_step, secret, clock).status_code == 200

    def test_a_stolen_session_can_pause_step_ups_but_not_sign_in(
            self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        stolen = auth_headers(alice)
        seen = []
        for _ in range(two_step.LOCK_THRESHOLD + 1):
            resp = api.post("/me/api-keys", headers=stolen,
                            json={"name": "x", "two_step_code": "000000"})
            seen.append((resp.status_code, _error(resp)))
        assert seen[-1] == (429, "two_step_locked")
        row = _settings_row(db_session, alice)
        assert row.step_up_locked_until is not None and row.locked_until is None
        shown = api.get("/auth/two-step", headers=_as(alice)).json()
        assert shown["locked_until"] is not None and shown["sign_in_locked_until"] is None
        # The owner signs in with the right code regardless...
        assert _sign_in_with(api, two_step, secret, clock).status_code == 200
        # ...step-ups are paused for a bounded time, then work again.
        clock.advance(seconds=30)
        paused = api.post("/me/api-keys", headers=_as(alice), json={
            "name": "x", "two_step_code": _code(two_step, secret, clock)})
        assert paused.status_code == 429 and paused.json()["detail"]["retry_after"] > 0
        clock.advance(seconds=two_step.LOCK_SECONDS + 30)
        ok = api.post("/me/api-keys", headers=_as(alice), json={
            "name": "x", "two_step_code": _code(two_step, secret, clock)})
        assert ok.status_code == 201, ok.text

    def test_a_sign_in_lock_does_not_pause_step_ups(
            self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        for _ in range(two_step.LOCK_THRESHOLD + 1):
            api.post("/auth/login/2fa", json={
                "challenge": _login(api).json()["challenge"], "method": "totp",
                "code": "000000"})
        row = _settings_row(db_session, alice)
        assert row.locked_until is not None and row.step_up_locked_until is None
        shown = api.get("/auth/two-step", headers=_as(alice)).json()
        assert shown["locked_until"] is None and shown["sign_in_locked_until"] is not None
        ok = api.post("/me/api-keys", headers=_as(alice), json={
            "name": "x", "two_step_code": _code(two_step, secret, clock)})
        assert ok.status_code == 201, ok.text


class TestL3SendingCannotBeTurnedOnTheOwner:
    def _owner_and_attacker(self, api, alice, mailbox, clock):
        _enable_email(api, alice, mailbox)
        clock.advance(minutes=2)
        return _login(api).json()["challenge"], _login(api).json()["challenge"]

    def test_a_code_asked_for_on_another_challenge_does_not_expire_mine(
            self, api, two_step, alice, clock, mailbox):
        mine, theirs = self._owner_and_attacker(api, alice, mailbox, clock)
        assert api.post("/auth/login/2fa/send",
                        json={"challenge": mine, "method": "email"}).status_code == 200
        my_code = _last_code(mailbox)
        clock.advance(seconds=5)
        assert api.post("/auth/login/2fa/send",
                        json={"challenge": theirs, "method": "email"}).status_code == 200
        done = api.post("/auth/login/2fa", json={"challenge": mine, "method": "email",
                                                 "code": my_code})
        assert done.status_code == 200, done.text

    # N2 (security re-review). The reserve past SENDS_PER_HOUR used to go to
    # ANY address with fewer than two sign-in codes this hour -- and the
    # address is whatever the proxy chain reports, which a caller may choose.
    # The requirement changed: the reserve belongs only to an address this
    # account SIGNED IN from with its second step. The two tests that asserted
    # the old rule (a fresh address still gets a code; rotating addresses reach
    # the ceiling) are replaced by the ones below.

    def _spend_the_base_cap(self, db, two_step, user, clock, *, rotate=True):
        """Someone with the password asks for sign-in codes until well past
        every limit: from a different address on every request, or (rotate
        off) from one. Returns what each request got."""
        outcomes = []
        for n in range(two_step.SENDS_PER_HOUR_CEILING + 6):
            clock.advance(seconds=61)
            token = two_step.start_challenge(db, user, persistent=True)["challenge"]
            try:
                two_step.send_login_code(db, token, "email",
                                         ip=f"198.51.100.{n if rotate else 7}")
                outcomes.append("sent")
            except two_step.TwoStepError as exc:
                outcomes.append(exc.code)
        return outcomes

    def _send(self, db, two_step, user, clock, ip):
        clock.advance(seconds=61)
        token = two_step.start_challenge(db, user, persistent=True)["challenge"]
        two_step.send_login_code(db, token, "email", ip=ip)
        return token

    def test_n2_an_attacker_rotating_addresses_stops_at_the_base_cap(
            self, db_session, two_step, alice, clock, mailbox, api):
        _enable_email(api, alice, mailbox)                 # 1 code (the enrolment)
        before = len(mailbox)
        outcomes = self._spend_the_base_cap(db_session, two_step, alice, clock)
        assert outcomes.count("sent") == two_step.SENDS_PER_HOUR - 1
        assert set(outcomes[two_step.SENDS_PER_HOUR - 1:]) == {"two_step_send_limit"}
        assert len(mailbox) - before == two_step.SENDS_PER_HOUR - 1

    def test_n2_the_owner_on_an_address_they_signed_in_from_still_gets_a_code(
            self, api, db_session, two_step, alice, clock, mailbox):
        _enable_email(api, alice, mailbox)
        home = "203.0.113.20"
        _signed_in_from(db_session, two_step, alice, home)
        self._spend_the_base_cap(db_session, two_step, alice, clock)
        sent = len(mailbox)
        token = self._send(db_session, two_step, alice, clock, home)
        assert len(mailbox) == sent + 1
        done = api.post("/auth/login/2fa", json={"challenge": token, "method": "email",
                                                 "code": _last_code(mailbox)})
        assert done.status_code == 200, done.text
        # The reserve is small: two codes an hour for that address, no more.
        self._send(db_session, two_step, alice, clock, home)
        with pytest.raises(two_step.TwoStepError) as refused:
            self._send(db_session, two_step, alice, clock, home)
        assert refused.value.code == "two_step_send_limit"
        assert len(mailbox) == sent + two_step.SENDS_RESERVED_PER_ADDRESS

    def test_n2_one_address_cannot_spend_the_owners_share(
            self, api, db_session, two_step, alice, clock, mailbox):
        _enable_email(api, alice, mailbox)
        attacker, home = "198.51.100.7", "203.0.113.20"
        _signed_in_from(db_session, two_step, alice, home)
        refused = None
        for _ in range(two_step.SENDS_PER_HOUR + 2):
            try:
                self._send(db_session, two_step, alice, clock, attacker)
            except two_step.TwoStepError as exc:
                refused = exc.code
        assert refused == "two_step_send_limit"
        sent = len(mailbox)
        self._send(db_session, two_step, alice, clock, home)
        assert len(mailbox) == sent + 1

    def test_n2_the_owner_on_a_brand_new_address_is_refused_after_the_cap(
            self, api, db_session, two_step, alice, clock, mailbox):
        """The documented residual: past the cap a code goes only to an
        address the account has signed in from. The owner on a new network
        waits, or uses the authenticator app or a recovery code."""
        _enable_email(api, alice, mailbox)
        _signed_in_from(db_session, two_step, alice, "203.0.113.20")
        self._spend_the_base_cap(db_session, two_step, alice, clock, rotate=False)
        sent = len(mailbox)
        with pytest.raises(two_step.TwoStepError) as refused:
            self._send(db_session, two_step, alice, clock, "192.0.2.44")
        assert refused.value.code == "two_step_send_limit"
        assert refused.value.status_code == 429 and refused.value.retry_after >= 1
        assert len(mailbox) == sent

    def test_n2_below_the_cap_a_new_address_is_served_as_before(
            self, api, db_session, two_step, alice, clock, mailbox):
        _enable_email(api, alice, mailbox)
        sent = len(mailbox)
        self._send(db_session, two_step, alice, clock, "192.0.2.44")
        self._send(db_session, two_step, alice, clock, None)
        assert len(mailbox) == sent + 2

    def test_n2_a_sign_in_that_never_passed_the_second_step_earns_no_reserve(
            self, api, db_session, two_step, alice, clock, mailbox):
        """Someone with the password could sign in BEFORE 2-step was on, from
        as many addresses as they liked. Those sign-ins were ended when it was
        switched on and hold no grant: their addresses are not the owner's."""
        early = [f"198.51.100.{n}" for n in range(200, 206)]
        for ip in early:
            _signed_in_from(db_session, two_step, alice, ip, second_step=False)
        _enable_email(api, alice, mailbox)
        self._spend_the_base_cap(db_session, two_step, alice, clock, rotate=False)
        sent = len(mailbox)
        for ip in early:
            with pytest.raises(two_step.TwoStepError) as refused:
                self._send(db_session, two_step, alice, clock, ip)
            assert refused.value.code == "two_step_send_limit"
        assert len(mailbox) == sent

    def test_n2_the_account_ceiling_holds_whatever_the_addresses(
            self, api, db_session, two_step, alice, clock, mailbox):
        _enable_email(api, alice, mailbox)
        known = [f"203.0.113.{n}" for n in range(1, 13)]
        for ip in known:
            _signed_in_from(db_session, two_step, alice, ip)
        self._spend_the_base_cap(db_session, two_step, alice, clock)
        outcomes = []
        for ip in known:
            try:
                self._send(db_session, two_step, alice, clock, ip)
                outcomes.append("sent")
            except two_step.TwoStepError as exc:
                outcomes.append(exc.code)
        extra = two_step.SENDS_PER_HOUR_CEILING - two_step.SENDS_PER_HOUR
        assert outcomes == ["sent"] * extra + ["two_step_send_limit"] * (len(known) - extra)
        hour_ago = clock.at - timedelta(hours=1)
        assert db_session.execute(select(func.count()).select_from(m.TwoStepCode).where(
            m.TwoStepCode.user_id == alice.id,
            m.TwoStepCode.created_at > hour_ago)).scalar_one() \
            == two_step.SENDS_PER_HOUR_CEILING

    def test_n2_known_addresses_and_counts_are_per_account(
            self, api, db_session, two_step, alice, bob, clock, mailbox):
        _enable_email(api, alice, mailbox)
        _enable_email(api, bob, mailbox)
        shared = "203.0.113.20"
        _signed_in_from(db_session, two_step, bob, shared)      # bob's, not alice's
        self._spend_the_base_cap(db_session, two_step, alice, clock, rotate=False)
        sent = len(mailbox)
        with pytest.raises(two_step.TwoStepError) as refused:
            self._send(db_session, two_step, alice, clock, shared)
        assert refused.value.code == "two_step_send_limit"
        assert len(mailbox) == sent
        # Alice's spent allowance is not bob's: he is under his own cap.
        self._send(db_session, two_step, bob, clock, "192.0.2.44")
        assert len(mailbox) == sent + 1 and mailbox[-1]["to"] == BOB

    def test_n2_an_address_is_known_for_a_bounded_time(
            self, api, db_session, two_step, alice, clock, mailbox):
        _enable_email(api, alice, mailbox)
        stale, recent = "203.0.113.20", "203.0.113.21"
        days = two_step.KNOWN_ADDRESS_DAYS
        for ip, age in ((stale, timedelta(days=days, minutes=1)),
                        (recent, timedelta(days=days) - timedelta(hours=2))):
            tokens = _signed_in_from(db_session, two_step, alice, ip)
            db_session.execute(update(m.AuthSession)
                               .where(m.AuthSession.family_id == tokens.family_id)
                               .values(created_at=clock.at - age))
        db_session.commit()
        self._spend_the_base_cap(db_session, two_step, alice, clock)   # about 27 minutes
        sent = len(mailbox)
        with pytest.raises(two_step.TwoStepError):
            self._send(db_session, two_step, alice, clock, stale)
        self._send(db_session, two_step, alice, clock, recent)
        assert len(mailbox) == sent + 1

    def test_n2_no_address_and_the_unknown_bucket_earn_no_reserve(
            self, api, db_session, two_step, alice, clock, mailbox):
        """client_ip() answers "unknown" when it cannot tell: every such
        caller shares that word, so it is nobody's known address."""
        _enable_email(api, alice, mailbox)
        _signed_in_from(db_session, two_step, alice, "unknown")
        self._spend_the_base_cap(db_session, two_step, alice, clock, rotate=False)
        for ip in ("unknown", None, ""):
            with pytest.raises(two_step.TwoStepError) as refused:
                self._send(db_session, two_step, alice, clock, ip)
            assert refused.value.code == "two_step_send_limit"

    def test_n2_end_to_end_the_address_of_a_real_second_step_sign_in(
            self, api, db_session, two_step, alice, clock, mailbox):
        """Through the routes: POST /auth/login/2fa records the address and
        the grant; POST /auth/login/2fa/send past the cap then serves it."""
        secret, _ = _enable_totp(api, two_step, alice, clock)
        api.post("/auth/two-step/email/start", headers=_as(alice), json={
            "password": PASSWORD, "two_step_code": _code(two_step, secret, clock)})
        assert api.post("/auth/two-step/email/confirm", headers=_as(alice),
                        json={"code": _last_code(mailbox)}).status_code == 200
        clock.advance(seconds=30)
        self._spend_the_base_cap(db_session, two_step, alice, clock)

        def ask():
            clock.advance(seconds=61)
            return api.post("/auth/login/2fa/send", json={
                "challenge": _login(api).json()["challenge"], "method": "email"})

        # Nobody has signed in from this address with a second step yet.
        over = ask()
        assert over.status_code == 429 and _error(over) == "two_step_send_limit"
        assert _sign_in_with(api, two_step, secret, clock).status_code == 200
        sent = len(mailbox)
        assert ask().status_code == 200
        assert len(mailbox) == sent + 1

    def test_a_signed_in_code_cannot_use_the_reserve(
            self, api, db_session, two_step, alice, clock, mailbox):
        _enable_email(api, alice, mailbox)
        for _ in range(two_step.SENDS_PER_HOUR - 1):
            clock.advance(minutes=2)
            assert api.post("/auth/two-step/code/send", json={"method": "email"},
                            headers=_as(alice)).status_code == 200
        clock.advance(minutes=2)
        over = api.post("/auth/two-step/code/send", json={"method": "email"},
                        headers=_as(alice))
        assert over.status_code == 429 and _error(over) == "two_step_send_limit"


# --------------------------------------------------------------------------
# L1 -- the limits hold under a race
# --------------------------------------------------------------------------

class TestL1LimitsAreAtomic:
    """Two requests read the same row, then both act. The second is simulated
    by changing the row between the read and the write of the first."""

    def test_a_challenge_gets_no_guess_past_its_limit(
            self, api, db_session, two_step, alice, clock, monkeypatch):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        challenge = _login(api).json()["challenge"]
        real = two_step._load_challenge

        def raced(db, token, now):
            row, user = real(db, token, now)          # read: 0 wrong guesses so far
            db.execute(update(m.TwoStepChallenge).where(m.TwoStepChallenge.id == row.id)
                       .values(attempts=two_step.CHALLENGE_MAX_ATTEMPTS)
                       .execution_options(synchronize_session=False))  # the other request
            return row, user

        monkeypatch.setattr(two_step, "_load_challenge", raced)
        resp = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert resp.status_code == 400 and _error(resp) == "two_step_challenge_invalid"
        assert _sessions(db_session, alice) == []

    def test_the_account_lock_is_not_a_read_then_write(
            self, api, db_session, two_step, alice, clock, monkeypatch):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        challenge = _login(api).json()["challenge"]
        real = two_step._settings
        state = {"raced": False}

        def raced(db, user_id, **kw):
            row = real(db, user_id, **kw)
            if row is not None and not state["raced"]:
                state["raced"] = True      # the other request locks the account now
                db.execute(update(m.TwoStepSettings).where(m.TwoStepSettings.id == row.id)
                           .values(locked_until=clock.at + timedelta(minutes=10))
                           .execution_options(synchronize_session=False))
            return row

        monkeypatch.setattr(two_step, "_settings", raced)
        resp = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert resp.status_code == 429 and _error(resp) == "two_step_locked"
        assert _sessions(db_session, alice) == []

    def test_a_sent_code_gets_no_guess_past_its_limit(
            self, api, db_session, two_step, alice, clock, mailbox, monkeypatch):
        api.post("/auth/two-step/email/start", json={"password": PASSWORD}, headers=_as(alice))
        code = _last_code(mailbox)
        real = two_step._latest_code

        def raced(db, *args):
            row = real(db, *args)
            db.execute(update(m.TwoStepCode).where(m.TwoStepCode.id == row.id)
                       .values(attempts=two_step.CODE_MAX_ATTEMPTS)
                       .execution_options(synchronize_session=False))
            return row

        monkeypatch.setattr(two_step, "_latest_code", raced)
        resp = api.post("/auth/two-step/email/confirm", json={"code": code},
                        headers=_as(alice))
        assert resp.status_code == 400 and _error(resp) == "two_step_code_invalid"
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is False

    def test_the_threshold_is_exact(self, api, db_session, two_step, alice, clock):
        """LOCK_THRESHOLD wrong codes are looked at, never one more."""
        secret, _ = _enable_totp(api, two_step, alice, clock)
        looked_at = 0
        for _ in range(two_step.LOCK_THRESHOLD + 5):
            resp = api.post("/auth/login/2fa", json={
                "challenge": _login(api).json()["challenge"], "method": "totp",
                "code": "000000"})
            looked_at += _error(resp) == "two_step_code_invalid"
        assert looked_at == two_step.LOCK_THRESHOLD


# --------------------------------------------------------------------------
# L2 -- the owner is told
# --------------------------------------------------------------------------

class TestL2TheOwnerIsToldAboutWrongCodes:
    SUBJECT = "Wrong 2-step verification codes on your Vectorae account"

    def _notices(self, mailbox):
        return [mail for mail in mailbox if mail["subject"] == self.SUBJECT]

    def test_one_email_per_window_with_no_code_in_it(
            self, api, two_step, alice, clock, mailbox):
        _enable_totp(api, two_step, alice, clock)
        for attempt in range(1, two_step.LOCK_THRESHOLD + 3):
            api.post("/auth/login/2fa", json={
                "challenge": _login(api).json()["challenge"], "method": "totp",
                "code": "314159"})
            expected = 0 if attempt < two_step.FAILURE_NOTICE_THRESHOLD else 1
            assert len(self._notices(mailbox)) == expected, attempt
        notice = self._notices(mailbox)[0]
        assert notice["to"] == ALICE
        text = notice["text"] + notice["html"] + notice["subject"]
        assert "314159" not in text and "password" in text
        # A new window: told again.
        clock.advance(seconds=two_step.FAILURE_NOTICE_WINDOW_SECONDS + 60)
        for _ in range(two_step.FAILURE_NOTICE_THRESHOLD):
            api.post("/auth/login/2fa", json={
                "challenge": _login(api).json()["challenge"], "method": "totp",
                "code": "314159"})
        assert len(self._notices(mailbox)) == 2

    def test_two_wrong_codes_then_the_right_one_sends_nothing(
            self, api, two_step, alice, clock, mailbox):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        for _ in range(two_step.FAILURE_NOTICE_THRESHOLD - 1):
            api.post("/auth/login/2fa", json={
                "challenge": _login(api).json()["challenge"], "method": "totp",
                "code": "000000"})
        assert _sign_in_with(api, two_step, secret, clock).status_code == 200
        assert self._notices(mailbox) == []

    def test_a_failed_notice_never_changes_the_answer(
            self, api, two_step, alice, clock, monkeypatch):
        from app.services import email_sender  # noqa: PLC0415

        _enable_totp(api, two_step, alice, clock)

        def boom(**kwargs):
            raise email_sender.EmailSendError("provider down")

        monkeypatch.setattr(email_sender, "send_email", boom)
        for _ in range(two_step.FAILURE_NOTICE_THRESHOLD + 1):
            resp = api.post("/auth/login/2fa", json={
                "challenge": _login(api).json()["challenge"], "method": "totp",
                "code": "000000"})
            assert resp.status_code == 400 and _error(resp) == "two_step_code_invalid"


# --------------------------------------------------------------------------
# L5 -- the admin reset
# --------------------------------------------------------------------------

class TestL5AdminReset:
    @pytest.fixture()
    def admin(self, db_session, password_hash):
        return _account(db_session, "admin.hardening@example.com", password_hash,
                        is_admin=True)

    def test_an_admin_with_two_step_needs_their_own_code(
            self, api, db_session, two_step, alice, admin, clock):
        _enable_totp(api, two_step, alice, clock)
        admin_secret, _ = _enable_totp(api, two_step, admin, clock)
        url = f"/admin/users/{alice.id}/two-step/reset"
        bare = api.post(url, headers=_as(admin))
        assert bare.status_code == 403 and _error(bare) == "two_step_required"
        wrong = api.post(url, headers=_as(admin), json={"two_step_code": "000000"})
        assert wrong.status_code == 400
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is True
        assert _events(db_session, security_audit.AUTH_TWO_STEP_ADMIN_RESET) == []
        ok = api.post(url, headers=_as(admin),
                      json={"two_step_code": _code(two_step, admin_secret, clock)})
        assert ok.status_code == 200, ok.text
        # The target's own code is not the administrator's.
        assert _settings_row(db_session, alice) is None
        assert _settings_row(db_session, admin) is not None

    def test_it_is_rate_limited_per_administrator_inside_the_handler(
            self, api, two_step, alice, admin, clock, monkeypatch):
        import app.api.admin as routes  # noqa: PLC0415

        calls = []
        monkeypatch.setattr(routes, "enforce_rate_limit",
                            lambda identity, scope, setting, window=3600:
                            calls.append((identity, scope, setting)))
        _enable_totp(api, two_step, alice, clock)
        api.post(f"/admin/users/{alice.id}/two-step/reset", headers=_as(admin))
        assert (f"user:{admin.id}", "admin_two_step_reset", "RATE_LIMIT_AUTH") in calls


# --------------------------------------------------------------------------
# S1 -- who did it, as far as the customer may be told
# --------------------------------------------------------------------------

class TestS1ActivityActor:
    def _event(self, db, action, user_id, owner_user_id, ip="198.51.100.99"):
        row = m.SecurityAuditEvent(
            id=uuid.uuid4(), user_id=user_id, owner_user_id=owner_user_id, action=action,
            ip=ip, user_agent="Mozilla/5.0 (X11; Linux x86_64) AdminBrowser/1.0",
            details_json={"outcome": "sent"}, created_at=NOW)
        db.add(row)
        db.commit()
        return str(row.id)

    def test_the_actor_is_decided_from_what_the_actor_is(
            self, api, db_session, alice, bob, password_hash):
        admin = _account(db_session, "admin.hardening@example.com", password_hash,
                         is_admin=True)
        staff_member = _account(db_session, "staff.member@example.com", password_hash,
                                is_admin=True)
        ws = workspaces.personal_workspace(db_session, alice)
        for member in (bob, staff_member):
            db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=member.id,
                                             role="manager"))
        db_session.commit()
        expected = {
            self._event(db_session, security_audit.AUTH_LOGOUT, alice.id, alice.id): "you",
            self._event(db_session, security_audit.STRATEGY_DELETED, bob.id, alice.id): "member",
            self._event(db_session, "admin.onboarding_email", admin.id, alice.id): "admin",
            self._event(db_session, "admin.verification_email", admin.id, alice.id): "admin",
            self._event(db_session, security_audit.AUTH_TWO_STEP_ADMIN_RESET, admin.id,
                        alice.id): "admin",
            # An administrator who is ALSO a member of this workspace: a member
            # for ordinary work, an administrator for admin-panel actions.
            self._event(db_session, security_audit.STRATEGY_DELETED, staff_member.id,
                        alice.id): "member",
            self._event(db_session, "admin.onboarding_email", staff_member.id,
                        alice.id): "admin",
            self._event(db_session, security_audit.ACCOUNT_EXPORTED, None, alice.id): "system",
        }
        resp = api.get("/auth/activity", params={"limit": 50}, headers=_as(alice))
        assert resp.status_code == 200, resp.text
        seen = {item["id"]: item for item in resp.json()["items"]}
        assert {key: seen[key]["actor"] for key in expected} == expected
        for key, actor in expected.items():
            assert seen[key]["by_you"] is (actor == "you")
            if actor != "you":
                assert seen[key]["ip"] is None and seen[key]["device"] is None
        # Nothing identifies the administrator to the customer.
        for leak in ("admin.hardening", "staff.member", "AdminBrowser", str(admin.id)):
            assert leak not in resp.text

    def test_a_real_admin_reset_is_shown_as_an_administrator(
            self, api, db_session, two_step, alice, clock, password_hash):
        admin = _account(db_session, "admin.hardening@example.com", password_hash,
                         is_admin=True)
        _enable_totp(api, two_step, alice, clock)
        assert api.post(f"/admin/users/{alice.id}/two-step/reset",
                        headers=_as(admin)).status_code == 200
        items = api.get("/auth/activity", headers=_as(alice)).json()["items"]
        reset = next(i for i in items
                     if i["action"] == security_audit.AUTH_TWO_STEP_ADMIN_RESET)
        assert reset["actor"] == "admin" and reset["by_you"] is False
        assert reset["ip"] is None and reset["device"] is None


# --------------------------------------------------------------------------
# S2 / S3 -- ended means ended
# --------------------------------------------------------------------------

class TestS2TheGraceWindowDoesNotOutliveASignOut:
    def _rotated(self, api, email=ALICE):
        first = _login(api, email).json()
        second = api.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
        assert second.status_code == 200
        return first["refresh_token"], second.json()["refresh_token"]

    def test_a_legitimate_double_refresh_still_works(self, api, alice):
        old, _new = self._rotated(api)
        late = api.post("/auth/refresh", json={"refresh_token": old})
        assert late.status_code == 200 and late.json()["access_token"]
        assert "refresh_token" not in late.json()

    def test_after_a_logout_the_rotated_token_gets_nothing(self, api, alice):
        old, new = self._rotated(api)
        assert api.post("/auth/logout", json={"refresh_token": new}).status_code == 204
        late = api.post("/auth/refresh", json={"refresh_token": old})
        assert late.status_code == 401, late.text
        assert "access_token" not in late.text

    def test_after_sign_out_everywhere_else(self, api, db_session, alice):
        old, _new = self._rotated(api)
        mine = _login(api).json()
        resp = api.post("/auth/sessions/revoke-others", headers=_bearer(mine["access_token"]),
                        json={"refresh_token": mine["refresh_token"]})
        assert resp.status_code == 200 and resp.json()["signed_out"] >= 1
        assert api.post("/auth/refresh", json={"refresh_token": old}).status_code == 401

    def test_after_two_step_is_switched_on(self, api, two_step, alice, clock):
        old, _new = self._rotated(api)
        _enable_totp(api, two_step, alice, clock)
        assert api.post("/auth/refresh", json={"refresh_token": old}).status_code == 401


class TestS3PreSessionTokensAreEndedToo:
    def test_sign_out_everywhere_else_ends_a_pre_session_token(
            self, api, db_session, alice, bob):
        legacy = auth_svc.issue_tokens(alice.id)["refresh_token"]
        bobs = auth_svc.issue_tokens(bob.id)["refresh_token"]
        mine = _login(api).json()
        resp = api.post("/auth/sessions/revoke-others", headers=_bearer(mine["access_token"]),
                        json={"refresh_token": mine["refresh_token"]})
        assert resp.status_code == 200, resp.text
        refused = api.post("/auth/refresh", json={"refresh_token": legacy})
        assert refused.status_code == 401, refused.text
        # This sign-in is untouched, and so is another account's old token.
        assert api.post("/auth/refresh",
                        json={"refresh_token": mine["refresh_token"]}).status_code == 200
        assert api.post("/auth/refresh", json={"refresh_token": bobs}).status_code == 200

    def test_it_stays_ended_after_two_step_is_turned_off_again(
            self, api, db_session, two_step, alice, clock):
        legacy = auth_svc.issue_tokens(alice.id)["refresh_token"]
        secret, _ = _enable_totp(api, two_step, alice, clock)
        off = api.post("/auth/two-step/disable", headers=_as(alice), json={
            "password": PASSWORD, "method": "totp", "code": _code(two_step, secret, clock)})
        assert off.status_code == 200, off.text
        assert api.post("/auth/refresh", json={"refresh_token": legacy}).status_code == 401

    def test_it_is_ended_by_an_admin_reset(self, api, db_session, two_step, alice, clock,
                                           password_hash):
        admin = _account(db_session, "admin.hardening@example.com", password_hash,
                         is_admin=True)
        legacy = auth_svc.issue_tokens(alice.id)["refresh_token"]
        _enable_totp(api, two_step, alice, clock)
        assert api.post(f"/admin/users/{alice.id}/two-step/reset",
                        headers=_as(admin)).status_code == 200
        assert api.post("/auth/refresh", json={"refresh_token": legacy}).status_code == 401


# --------------------------------------------------------------------------
# The ten mutants the review left alive
# --------------------------------------------------------------------------

def _forged_challenge(two_step, *, sub, jti, typ=None, at=None):
    """A token with OUR signature and one claim changed -- what a bug in
    another part of the system could mint; the signature is not the test."""
    at = at or NOW
    return jwt.encode({"sub": str(sub), "typ": typ or two_step.CHALLENGE_TYP, "jti": str(jti),
                       "iat": at, "exp": at + timedelta(seconds=300)},
                      two_step._signing_secret(), algorithm="HS256")


class TestSurvivingMutants:
    def _challenge_row(self, db):
        return db.execute(select(m.TwoStepChallenge).order_by(
            m.TwoStepChallenge.created_at.desc())).scalars().first()

    def test_1_a_token_of_another_type_naming_a_live_challenge_is_refused(
            self, api, db_session, two_step, alice, clock):
        secret, _ = _enable_totp(api, two_step, alice, clock)
        _login(api)
        row = self._challenge_row(db_session)
        for typ in ("access", "refresh", "mcp_access"):
            forged = _forged_challenge(two_step, sub=alice.id, jti=row.id, typ=typ,
                                       at=clock.at)
            resp = api.post("/auth/login/2fa", json={
                "challenge": forged, "method": "totp", "code": _code(two_step, secret, clock)})
            assert resp.status_code == 400, typ
            assert _error(resp) == "two_step_challenge_invalid"
        assert _sessions(db_session, alice) == []

    def test_2_a_challenge_belongs_to_the_account_it_was_issued_for(
            self, api, db_session, two_step, alice, bob, clock):
        _enable_totp(api, two_step, alice, clock)
        bob_secret, _ = _enable_totp(api, two_step, bob, clock)
        _login(api, ALICE)
        row = self._challenge_row(db_session)           # alice's challenge row
        forged = _forged_challenge(two_step, sub=bob.id, jti=row.id, at=clock.at)
        resp = api.post("/auth/login/2fa", json={
            "challenge": forged, "method": "totp",
            "code": _code(two_step, bob_secret, clock)})
        assert resp.status_code == 400 and _error(resp) == "two_step_challenge_invalid"
        assert _sessions(db_session, bob) == [] and _sessions(db_session, alice) == []

    def test_3_the_code_that_confirmed_enrolment_cannot_also_sign_in(
            self, api, db_session, two_step, alice, clock):
        start = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                         headers=_as(alice))
        code = _code(two_step, start.json()["secret"], clock)
        assert api.post("/auth/two-step/totp/confirm", json={"code": code},
                        headers=_as(alice)).status_code == 200
        # Same 30-second step, same code: shoulder-surfed at enrolment.
        resp = api.post("/auth/login/2fa", json={
            "challenge": _login(api).json()["challenge"], "method": "totp", "code": code})
        assert resp.status_code == 400 and _error(resp) == "two_step_code_invalid"
        assert _sessions(db_session, alice) == []

    def test_4_a_sent_code_gets_five_guesses_then_even_the_right_one_fails(
            self, api, two_step, alice, clock, mailbox):
        assert two_step.CODE_MAX_ATTEMPTS < two_step.LOCK_THRESHOLD
        api.post("/auth/two-step/email/start", json={"password": PASSWORD}, headers=_as(alice))
        code = _last_code(mailbox)
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(two_step.CODE_MAX_ATTEMPTS):
            resp = api.post("/auth/two-step/email/confirm", json={"code": wrong},
                            headers=_as(alice))
            assert resp.status_code == 400 and _error(resp) == "two_step_code_invalid"
        right = api.post("/auth/two-step/email/confirm", json={"code": code},
                         headers=_as(alice))
        assert right.status_code == 400 and _error(right) == "two_step_code_invalid"
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is False

    def test_4_and_6_each_layer_of_the_two_double_protections_holds_alone(
            self, db_session, two_step, alice, clock):
        """The sent-code cap and the code<->challenge binding are each enforced
        twice (a read and a conditional UPDATE; the lookup and the HMAC). The
        outer layer hides the inner one from every request, so the inner one
        is pinned directly: removing it must not be a silent change."""
        row = m.TwoStepCode(id=uuid.uuid4(), user_id=alice.id, purpose="login", method="email",
                            binding="a", code_hash="x" * 64,
                            expires_at=clock.at + timedelta(minutes=10),
                            attempts=two_step.CODE_MAX_ATTEMPTS, created_at=clock.at)
        assert two_step.code_state(db_session, row, clock.at) == "locked"
        row.attempts = two_step.CODE_MAX_ATTEMPTS - 1
        assert two_step.code_state(db_session, row, clock.at) == "live"
        one = two_step._code_hash(alice.id, "login", "email", "challenge-one", "123456")
        other = two_step._code_hash(alice.id, "login", "email", "challenge-two", "123456")
        assert one != other and len(one) == 64

    def test_5_a_challenge_sends_a_bounded_number_of_codes(
            self, api, two_step, alice, clock, mailbox, monkeypatch):
        """At the shipped cool-down a challenge expires before its sixth send,
        so the cap is exercised with the cool-down out of the way."""
        _enable_email(api, alice, mailbox)
        monkeypatch.setattr(two_step, "RESEND_COOLDOWN_SECONDS", 0)
        monkeypatch.setattr(two_step, "SENDS_PER_HOUR", 100)
        monkeypatch.setattr(two_step, "SENDS_PER_HOUR_CEILING", 100, raising=False)
        clock.advance(minutes=2)
        challenge = _login(api).json()["challenge"]
        sent = len(mailbox)
        statuses = []
        for _ in range(two_step.CHALLENGE_MAX_SENDS + 2):
            clock.advance(seconds=1)
            resp = api.post("/auth/login/2fa/send",
                            json={"challenge": challenge, "method": "email"})
            statuses.append(resp.status_code if resp.status_code == 200 else _error(resp))
        assert statuses == [200] * two_step.CHALLENGE_MAX_SENDS + ["two_step_send_limit"] * 2
        assert len(mailbox) == sent + two_step.CHALLENGE_MAX_SENDS

    def test_6_a_sign_in_code_works_only_on_the_challenge_it_was_sent_for(
            self, api, db_session, two_step, alice, clock, mailbox):
        _enable_email(api, alice, mailbox)
        clock.advance(minutes=2)
        first = _login(api).json()["challenge"]
        second = _login(api).json()["challenge"]
        api.post("/auth/login/2fa/send", json={"challenge": first, "method": "email"})
        code = _last_code(mailbox)
        crossed = api.post("/auth/login/2fa", json={"challenge": second, "method": "email",
                                                    "code": code})
        assert crossed.status_code == 400 and _error(crossed) == "two_step_code_invalid"
        assert _sessions(db_session, alice) == []
        # ...and it was not burnt by being tried elsewhere.
        assert api.post("/auth/login/2fa", json={"challenge": first, "method": "email",
                                                 "code": code}).status_code == 200

    def test_7_an_authenticator_key_must_be_confirmed_within_ten_minutes(
            self, api, two_step, alice, clock):
        start = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                         headers=_as(alice))
        clock.advance(seconds=two_step.PENDING_SECRET_TTL_SECONDS + 1)
        late = api.post("/auth/two-step/totp/confirm", headers=_as(alice), json={
            "code": _code(two_step, start.json()["secret"], clock)})
        assert late.status_code == 409 and _error(late) == "two_step_not_started"
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is False

    def test_8_enrolment_confirm_is_behind_the_lock(self, api, two_step, alice, clock):
        start = api.post("/auth/two-step/totp/start", json={"password": PASSWORD},
                         headers=_as(alice))
        seen = []
        for _ in range(two_step.LOCK_THRESHOLD + 1):
            resp = api.post("/auth/two-step/totp/confirm", json={"code": "000000"},
                            headers=_as(alice))
            seen.append((resp.status_code, _error(resp)))
        assert seen[two_step.LOCK_THRESHOLD - 1] == (400, "two_step_code_invalid")
        assert seen[-1] == (429, "two_step_locked")
        right = api.post("/auth/two-step/totp/confirm", headers=_as(alice), json={
            "code": _code(two_step, start.json()["secret"], clock)})
        assert right.status_code == 429 and _error(right) == "two_step_locked"
        assert api.get("/auth/two-step", headers=_as(alice)).json()["enabled"] is False

    def test_9_a_grant_counts_only_for_the_account_it_was_given_to(
            self, api, db_session, two_step, alice, bob, clock):
        _enable_totp(api, two_step, alice, clock)
        # A session of alice's that never met the second step...
        tokens = auth_sessions.issue_session_tokens(db_session, alice)
        # ...and a grant row naming that family under ANOTHER account.
        db_session.add(m.TwoStepSessionGrant(id=uuid.uuid4(), user_id=bob.id,
                                             family_id=tokens.family_id,
                                             reason="second_step"))
        db_session.commit()
        assert two_step.session_allowed(db_session, alice.id, tokens.family_id) is False
        resp = api.post("/auth/refresh", json={"refresh_token": tokens.refresh_token})
        assert resp.status_code == 401, resp.text

    def test_10_an_erased_account_cannot_finish_a_sign_in(
            self, api, db_session, two_step, alice, clock):
        from app.services import account_erasure  # noqa: PLC0415

        secret, _ = _enable_totp(api, two_step, alice, clock)
        challenge = _login(api).json()["challenge"]
        # The tombstone marker alone, with the challenge and the secret still
        # there: the erasure's own deletes must not be the only protection.
        alice.suspended_reason = account_erasure.TOMBSTONE_REASON
        db_session.commit()
        assert account_erasure.is_tombstone(alice)
        resp = api.post("/auth/login/2fa", json={
            "challenge": challenge, "method": "totp", "code": _code(two_step, secret, clock)})
        assert resp.status_code == 400 and _error(resp) == "two_step_challenge_invalid"
        assert _sessions(db_session, alice) == []

    # A challenge that complete_login has consumed is dead for every purpose,
    # sending a code included. The consumed_at check in _load_challenge could
    # be removed with the whole suite green (2026-12-04 verifier), and the
    # send reservation was not conditional on it, so a send racing the
    # sign-in could still mail a code for a sign-in that had already finished.

    def _signed_in_challenge(self, api, db_session, two_step, alice, clock, mailbox):
        _enable_email(api, alice, mailbox)
        clock.advance(minutes=2)
        challenge = _login(api).json()["challenge"]
        assert api.post("/auth/login/2fa/send",
                        json={"challenge": challenge, "method": "email"}).status_code == 200
        done = api.post("/auth/login/2fa", json={"challenge": challenge, "method": "email",
                                                 "code": _last_code(mailbox)})
        assert done.status_code == 200, done.text
        clock.advance(seconds=two_step.RESEND_COOLDOWN_SECONDS + 1)
        return challenge

    def _code_rows(self, db):
        db.expire_all()
        return db.execute(select(func.count()).select_from(m.TwoStepCode)).scalar_one()

    def test_11_a_consumed_challenge_sends_no_code_through_the_route(
            self, api, db_session, two_step, alice, clock, mailbox):
        challenge = self._signed_in_challenge(api, db_session, two_step, alice, clock, mailbox)
        rows, sent = self._code_rows(db_session), len(mailbox)

        resp = api.post("/auth/login/2fa/send", json={"challenge": challenge, "method": "email"})

        assert resp.status_code == 400 and _error(resp) == "two_step_challenge_invalid", resp.text
        assert self._code_rows(db_session) == rows
        assert len(mailbox) == sent

    def test_11_a_consumed_challenge_sends_no_code_through_the_service(
            self, api, db_session, two_step, alice, clock, mailbox):
        challenge = self._signed_in_challenge(api, db_session, two_step, alice, clock, mailbox)
        rows, sent = self._code_rows(db_session), len(mailbox)

        with pytest.raises(two_step.TwoStepError) as refused:
            two_step.send_login_code(db_session, challenge, "email", ip="198.51.100.7")

        assert refused.value.code == two_step.CHALLENGE_INVALID
        assert self._code_rows(db_session) == rows
        assert len(mailbox) == sent

    def test_11_the_load_refuses_a_consumed_challenge_on_its_own(
            self, api, db_session, two_step, alice, clock, mailbox):
        """The inner layer, pinned directly: the send reservation below would
        otherwise hide its removal."""
        challenge = self._signed_in_challenge(api, db_session, two_step, alice, clock, mailbox)

        with pytest.raises(two_step.TwoStepError) as refused:
            two_step._load_challenge(db_session, challenge, clock.at)
        assert refused.value.code == two_step.CHALLENGE_INVALID

    def test_11_a_send_racing_the_sign_in_is_refused_by_the_reservation(
            self, api, db_session, two_step, alice, clock, mailbox, monkeypatch):
        """complete_login consumes the challenge between the send's read and
        its reservation: the reservation itself must refuse."""
        _enable_email(api, alice, mailbox)
        clock.advance(minutes=2)
        challenge = _login(api).json()["challenge"]
        real_load = two_step._load_challenge

        def load_then_lose_the_race(db, token, now):
            row, user = real_load(db, token, now)
            db.execute(update(m.TwoStepChallenge).where(m.TwoStepChallenge.id == row.id)
                       .values(consumed_at=now).execution_options(synchronize_session=False))
            return row, user

        monkeypatch.setattr(two_step, "_load_challenge", load_then_lose_the_race)
        rows, sent = self._code_rows(db_session), len(mailbox)

        with pytest.raises(two_step.TwoStepError) as refused:
            two_step.send_login_code(db_session, challenge, "email", ip="198.51.100.7")

        assert refused.value.code == two_step.CHALLENGE_INVALID
        assert self._code_rows(db_session) == rows
        assert len(mailbox) == sent
