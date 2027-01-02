"""Inactive custom SMTP mailboxes are manageable from the REST API.

A live account had 36 custom SMTP mailboxes, every one inactive, and could
send nothing: the send path retires a mailbox after one rejected login
(MEMORY.md M-71), nothing re-enables it, and `GET /smtp-accounts` listed
ACTIVE rows only -- so a retired mailbox vanished from the one screen meant to
manage it. Spec: docs/features/inactive-mailboxes.md.

Offline (R-G6): no test here opens a socket. `smtplib.SMTP` is replaced, and
where a real connection would be a bug the replacement raises.
"""

from __future__ import annotations

import smtplib
import uuid
from unittest.mock import MagicMock, patch

import pytest

from app.core.crypto import decrypt, encrypt
from app.db import models as m

OLD_PASSWORD = "not-a-real-secret"
NEW_PASSWORD = "another-not-real-secret"


def _mailbox(db_session, user, email="sender@example.com", **kwargs) -> m.CustomSmtpAccount:
    values = dict(
        user_id=user.id, email_address=email, smtp_host="smtp.example.com",
        smtp_port=587, smtp_username=email,
        smtp_password_ciphertext=encrypt(OLD_PASSWORD),
        use_tls=True, daily_limit=25, is_active=True,
    )
    values.update(kwargs)
    row = m.CustomSmtpAccount(**values)
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture()
def other_user(db_session):
    user = m.User(email="someone-else@example.com", email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def no_socket():
    """Any attempt to open an SMTP connection fails the test."""
    boom = AssertionError("a test must never open an SMTP connection")
    with patch("smtplib.SMTP", side_effect=boom) as plain, \
            patch("smtplib.SMTP_SSL", side_effect=boom) as ssl_:
        yield plain, ssl_


# ---------------------------------------------------------------------------
# GET /smtp-accounts
# ---------------------------------------------------------------------------


class TestList:
    def test_default_lists_active_mailboxes_only(self, client, db_session, test_user):
        on = _mailbox(db_session, test_user, "on@example.com")
        _mailbox(db_session, test_user, "off@example.com", is_active=False)

        resp = client.get("/smtp-accounts")

        assert resp.status_code == 200
        assert [a["id"] for a in resp.json()] == [str(on.id)]

    def test_explicit_false_is_the_default(self, client, db_session, test_user):
        on = _mailbox(db_session, test_user, "on@example.com")
        _mailbox(db_session, test_user, "off@example.com", is_active=False)

        resp = client.get("/smtp-accounts", params={"include_inactive": "false"})

        assert [a["id"] for a in resp.json()] == [str(on.id)]

    def test_include_inactive_returns_both_with_is_active(self, client, db_session, test_user):
        on = _mailbox(db_session, test_user, "on@example.com")
        off = _mailbox(db_session, test_user, "off@example.com", is_active=False)

        resp = client.get("/smtp-accounts", params={"include_inactive": "true"})

        assert resp.status_code == 200
        by_id = {a["id"]: a for a in resp.json()}
        assert set(by_id) == {str(on.id), str(off.id)}
        assert by_id[str(on.id)]["is_active"] is True
        assert by_id[str(off.id)]["is_active"] is False
        assert by_id[str(off.id)]["email_address"] == "off@example.com"

    def test_include_inactive_never_returns_a_password(self, client, db_session, test_user):
        _mailbox(db_session, test_user, "off@example.com", is_active=False)

        resp = client.get("/smtp-accounts", params={"include_inactive": "true"})

        assert OLD_PASSWORD not in resp.text
        for row in resp.json():
            assert not any("password" in key for key in row)

    def test_include_inactive_is_owner_filtered(self, client, db_session, test_user,
                                                other_user):
        mine = _mailbox(db_session, test_user, "mine@example.com", is_active=False)
        _mailbox(db_session, other_user, "theirs@example.com")
        _mailbox(db_session, other_user, "theirs-off@example.com", is_active=False)

        resp = client.get("/smtp-accounts", params={"include_inactive": "true"})

        assert [a["id"] for a in resp.json()] == [str(mine.id)]


# ---------------------------------------------------------------------------
# POST /smtp-accounts/{id}/test
# ---------------------------------------------------------------------------


class TestTestLogin:
    def test_success_logs_in_with_the_stored_password(self, client, db_session, test_user):
        box = _mailbox(db_session, test_user, is_active=False)
        with patch("smtplib.SMTP") as smtp:
            conn = MagicMock()
            smtp.return_value.__enter__.return_value = conn
            resp = client.post(f"/smtp-accounts/{box.id}/test")

        assert resp.status_code == 200
        assert resp.json() == {"ok": True}
        smtp.assert_called_once_with("smtp.example.com", 587, timeout=10)
        conn.login.assert_called_once_with("sender@example.com", OLD_PASSWORD)

    def test_success_changes_nothing_on_the_mailbox(self, client, db_session, test_user):
        box = _mailbox(db_session, test_user, is_active=False)
        with patch("smtplib.SMTP"):
            client.post(f"/smtp-accounts/{box.id}/test")

        db_session.refresh(box)
        assert box.is_active is False

    def test_rejected_login_is_422_without_provider_text(self, client, db_session, test_user):
        box = _mailbox(db_session, test_user, is_active=False)
        provider_text = b"5.7.8 Username and Password not accepted mx7.internal.example.com"
        with patch("smtplib.SMTP") as smtp:
            conn = MagicMock()
            conn.login.side_effect = smtplib.SMTPAuthenticationError(535, provider_text)
            smtp.return_value.__enter__.return_value = conn
            resp = client.post(f"/smtp-accounts/{box.id}/test")

        assert resp.status_code == 422
        # Requirement changed: the text says WHY the login failed, in our words
        # (docs/features/mailbox-login-diagnosis.md). What must not leak is below.
        assert "username or password is wrong" in resp.json()["detail"]
        assert "mx7.internal" not in resp.text
        assert "5.7.8" not in resp.text
        assert OLD_PASSWORD not in resp.text
        db_session.refresh(box)
        assert box.is_active is False

    def test_another_users_mailbox_is_404_and_never_dialled(self, client, db_session,
                                                           other_user, no_socket):
        theirs = _mailbox(db_session, other_user, "theirs@example.com")

        resp = client.post(f"/smtp-accounts/{theirs.id}/test")

        assert resp.status_code == 404
        plain, ssl_ = no_socket
        assert plain.call_count == 0 and ssl_.call_count == 0

    def test_unknown_id_is_404(self, client, no_socket):
        assert client.post(f"/smtp-accounts/{uuid.uuid4()}/test").status_code == 404

    def test_is_rate_limited(self, client, db_session, test_user, monkeypatch, fake_redis):
        from app.core.config import settings
        from app.api.smtp_accounts import TEST_LIMIT_SETTING

        monkeypatch.setattr("app.core.redis_client.get_sync_redis", lambda: fake_redis)
        monkeypatch.setattr(settings, TEST_LIMIT_SETTING, 2)
        box = _mailbox(db_session, test_user, is_active=False)

        with patch("smtplib.SMTP") as smtp:
            codes = [client.post(f"/smtp-accounts/{box.id}/test").status_code
                     for _ in range(3)]
            last = client.post(f"/smtp-accounts/{box.id}/test")

        assert codes == [200, 200, 429]
        assert last.json()["detail"]["error"] == "rate_limit_exceeded"
        assert smtp.call_count == 2  # a refused request opens no connection


# ---------------------------------------------------------------------------
# PATCH /smtp-accounts/{id}
# ---------------------------------------------------------------------------


class TestPatch:
    def test_switches_an_inactive_mailbox_back_on(self, client, db_session, test_user,
                                                  no_socket):
        box = _mailbox(db_session, test_user, is_active=False)

        resp = client.patch(f"/smtp-accounts/{box.id}", json={"is_active": True})

        assert resp.status_code == 200
        assert resp.json()["is_active"] is True
        db_session.refresh(box)
        assert box.is_active is True

    def test_password_is_re_encrypted_and_never_returned(self, client, db_session,
                                                         test_user, no_socket):
        box = _mailbox(db_session, test_user, is_active=False)
        before = box.smtp_password_ciphertext

        resp = client.patch(f"/smtp-accounts/{box.id}",
                            json={"smtp_password": NEW_PASSWORD})

        assert resp.status_code == 200
        assert NEW_PASSWORD not in resp.text
        assert not any("password" in key for key in resp.json())
        db_session.refresh(box)
        assert box.smtp_password_ciphertext != before
        assert NEW_PASSWORD not in box.smtp_password_ciphertext
        assert decrypt(box.smtp_password_ciphertext) == NEW_PASSWORD

    def test_password_only_patch_leaves_every_other_field_alone(self, client, db_session,
                                                                test_user):
        # M-75: a partial update must not reset what the caller never sent --
        # in particular a new password must NOT switch the mailbox back on.
        box = _mailbox(db_session, test_user, is_active=False, daily_limit=7,
                       display_name="Sender")

        resp = client.patch(f"/smtp-accounts/{box.id}",
                            json={"smtp_password": NEW_PASSWORD})

        body = resp.json()
        assert body["is_active"] is False
        assert body["daily_limit"] == 7
        assert body["display_name"] == "Sender"
        assert body["smtp_username"] == "sender@example.com"

    def test_patch_without_a_password_keeps_the_stored_one(self, client, db_session,
                                                           test_user):
        box = _mailbox(db_session, test_user)
        before = box.smtp_password_ciphertext

        resp = client.patch(f"/smtp-accounts/{box.id}", json={"daily_limit": 10})

        assert resp.status_code == 200
        db_session.refresh(box)
        assert box.smtp_password_ciphertext == before

    @pytest.mark.parametrize("value", ["", None])
    def test_an_empty_password_never_overwrites_the_stored_one(self, client, db_session,
                                                               test_user, value):
        box = _mailbox(db_session, test_user)
        before = box.smtp_password_ciphertext

        resp = client.patch(f"/smtp-accounts/{box.id}", json={"smtp_password": value})

        assert resp.status_code == (422 if value == "" else 200)
        db_session.refresh(box)
        assert box.smtp_password_ciphertext == before

    def test_a_rejected_password_is_not_echoed_in_the_validation_error(self, client,
                                                                      db_session, test_user):
        box = _mailbox(db_session, test_user)
        too_long = "x9-not-a-real-secret-" * 100

        resp = client.patch(f"/smtp-accounts/{box.id}", json={"smtp_password": too_long})

        assert resp.status_code == 422
        assert too_long not in resp.text

    def test_the_new_password_is_what_the_next_test_logs_in_with(self, client, db_session,
                                                                 test_user):
        box = _mailbox(db_session, test_user, is_active=False)
        client.patch(f"/smtp-accounts/{box.id}", json={"smtp_password": NEW_PASSWORD})

        with patch("smtplib.SMTP") as smtp:
            conn = MagicMock()
            smtp.return_value.__enter__.return_value = conn
            resp = client.post(f"/smtp-accounts/{box.id}/test")

        assert resp.json() == {"ok": True}
        conn.login.assert_called_once_with("sender@example.com", NEW_PASSWORD)

    def test_another_users_mailbox_is_404_and_unchanged(self, client, db_session,
                                                        other_user):
        theirs = _mailbox(db_session, other_user, "theirs@example.com", is_active=False)
        before = theirs.smtp_password_ciphertext

        resp = client.patch(f"/smtp-accounts/{theirs.id}",
                            json={"is_active": True, "smtp_password": NEW_PASSWORD})

        assert resp.status_code == 404
        db_session.refresh(theirs)
        assert theirs.is_active is False
        assert theirs.smtp_password_ciphertext == before
