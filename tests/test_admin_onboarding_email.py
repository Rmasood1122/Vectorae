"""Admin > Users: send the onboarding email, or a new verification email, to
one named account (docs/features/onboarding-email.md).

Neither action may do what the automatic path refuses to do: a second copy, a
copy to an unverified address, or a "sent" mark for mail that did not go out.
Every success is read back from the mailbox and from its one audit row (M-91).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import api_keys
from app.services import onboarding_email as ob
from app.services.email_sender import EmailSendError
from tests.conftest import auth_headers


@pytest.fixture()
def admin(db_session):
    user = m.User(email="admin@example.com", is_admin=True, email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user


def _customer(db, email="customer@example.com", **fields):
    values = {"email": email, "password_hash": "x", "email_verified": True,
              "email_verified_at": datetime(2026, 11, 1, tzinfo=timezone.utc)}
    values.update(fields)
    user = m.User(**values)
    db.add(user)
    db.commit()
    return user


def _audit(db, action):
    return db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == action)).scalars().all()


def _send(client, admin, user_id, kind="onboarding-email"):
    return client.post(f"/admin/users/{user_id}/{kind}", headers=auth_headers(admin))


class TestSendOnboardingEmail:
    def test_success_sends_one_email_and_writes_one_audit_row(
            self, client, db_session, mailbox, admin):
        customer = _customer(db_session)
        bystander = _customer(db_session, "bystander@example.com")

        r = _send(client, admin, customer.id)

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "sent" and body["user_id"] == str(customer.id)
        assert body["sent_at"] and "sent" in body["message"].lower()
        assert [msg["to"] for msg in mailbox] == ["customer@example.com"]
        assert "what to do next" in mailbox[0]["subject"]
        db_session.refresh(customer)
        db_session.refresh(bystander)
        assert customer.onboarding_email_sent_at is not None
        assert bystander.onboarding_email_sent_at is None  # the other account is untouched
        (row,) = _audit(db_session, ob.AUDIT_ADMIN_SEND)
        assert row.user_id == admin.id and row.owner_user_id == customer.id
        assert (row.target_type, row.target_id) == ("user", str(customer.id))
        assert row.details_json == {"result": "sent"}

    def test_a_second_press_sends_nothing_and_says_when_it_was_sent(
            self, client, db_session, mailbox, admin):
        customer = _customer(db_session, onboarding_email_sent_at=datetime(
            2026, 12, 1, 9, 30, tzinfo=timezone.utc))

        r = _send(client, admin, customer.id)

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "already_sent"
        assert body["sent_at"].startswith("2026-12-01T09:30")
        assert "2026-12-01 09:30 UTC" in body["message"]
        assert mailbox == []
        (row,) = _audit(db_session, ob.AUDIT_ADMIN_SEND)
        assert row.details_json == {"result": "already_sent"}

    def test_an_unverified_account_is_refused_and_told_why(
            self, client, db_session, mailbox, admin):
        customer = _customer(db_session, email_verified=False, email_verified_at=None)

        r = _send(client, admin, customer.id)

        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "onboarding_email_not_eligible"
        assert detail["reasons"] == ["email_not_verified"]
        assert "verification link" in detail["message"]
        assert "Resend verification email" in detail["message"]
        assert mailbox == []
        db_session.refresh(customer)
        assert customer.onboarding_email_sent_at is None

    @pytest.mark.parametrize("fields,reason,words", [
        ({"is_suspended": True}, "suspended", "suspended"),
        ({"password_hash": None}, "no_password", "password"),
    ], ids=["suspended", "no-password"])
    def test_the_other_refusals_name_their_reason(
            self, client, db_session, mailbox, admin, fields, reason, words):
        customer = _customer(db_session, **fields)

        r = _send(client, admin, customer.id)

        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["reasons"] == [reason] and words in detail["message"]
        assert mailbox == []

    def test_a_transport_failure_is_reported_and_leaves_the_account_unmarked(
            self, client, db_session, mailbox, admin, monkeypatch):
        customer = _customer(db_session)

        def down(**_kw):
            raise EmailSendError("550 customer@example.com rejected by relay")

        monkeypatch.setattr(ob, "send_email", down)
        r = _send(client, admin, customer.id)

        assert r.status_code == 502, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "onboarding_email_send_failed"
        assert "example.com" not in r.text and "relay" not in r.text  # no provider text
        db_session.refresh(customer)
        assert customer.onboarding_email_sent_at is None
        (row,) = _audit(db_session, ob.AUDIT_ADMIN_SEND)
        assert row.details_json == {"result": "failed"}

    # A FIXED id, never uuid4(): pytest-xdist compares the test ids each
    # worker collected, and a parametrize argument generated at import time
    # differs per worker, so every worker disagrees and the WHOLE run is
    # abandoned with "Different tests were collected between gw1 and gw0" --
    # at exit code 0, which evals/run_evals.py reads as a valid measurement
    # of an empty suite. The id only has to be absent from the database;
    # being constant tests exactly the same refusal (R-G6).
    @pytest.mark.parametrize(
        "user_id", ["00000000-0000-4000-8000-00000000dead", "not-a-uuid"]
    )
    def test_an_unknown_account_is_404(self, client, admin, mailbox, user_id):
        assert _send(client, admin, user_id).status_code == 404
        assert mailbox == []

    def test_no_email_address_in_the_log(self, client, db_session, mailbox, admin, caplog):
        customer = _customer(db_session)
        with caplog.at_level(logging.DEBUG):
            assert _send(client, admin, customer.id).status_code == 200
        ours = [r.getMessage() for r in caplog.records
                if r.name != "app.services.email_sender"]
        assert any(str(customer.id) in line for line in ours)
        assert not [line for line in ours if "example.com" in line]


@pytest.mark.parametrize("kind", ["onboarding-email", "verification-email"])
class TestWhoMayCall:
    def test_a_signed_in_non_admin_is_refused(self, client, db_session, mailbox, kind):
        customer = _customer(db_session, email_verified=(kind == "onboarding-email"))

        r = client.post(f"/admin/users/{customer.id}/{kind}")  # test_user's token

        assert r.status_code == 403, r.text
        assert mailbox == []

    def test_an_admins_api_key_is_refused(self, client, db_session, mailbox, admin, kind):
        customer = _customer(db_session, email_verified=(kind == "onboarding-email"))
        _row, key = api_keys.create(db_session, admin.id, "zapier")
        db_session.commit()

        r = client.post(f"/admin/users/{customer.id}/{kind}",
                        headers={"Authorization": "", "X-API-Key": key})

        assert r.status_code == 403, r.text
        assert mailbox == []
        db_session.refresh(customer)
        assert customer.onboarding_email_sent_at is None

    def test_no_session_is_refused(self, anon_client, db_session, mailbox, kind):
        customer = _customer(db_session)
        assert anon_client.post(f"/admin/users/{customer.id}/{kind}").status_code == 401
        assert mailbox == []


class TestResendVerificationEmail:
    def test_success_sends_a_working_link_and_writes_one_audit_row(
            self, client, db_session, mailbox, admin):
        from tests.conftest import verification_link

        customer = _customer(db_session, email_verified=False, email_verified_at=None)
        _customer(db_session, "bystander@example.com", email_verified=False,
                  email_verified_at=None)

        r = _send(client, admin, customer.id, "verification-email")

        assert r.status_code == 200, r.text
        assert r.json()["status"] == "sent"
        assert [msg["to"] for msg in mailbox] == ["customer@example.com"]
        assert "/auth/verify?token=" in verification_link(mailbox)
        (row,) = _audit(db_session, ob.AUDIT_ADMIN_VERIFICATION)
        assert row.user_id == admin.id and row.owner_user_id == customer.id
        assert row.details_json == {"result": "sent"}
        db_session.refresh(customer)
        assert customer.email_verified is False  # only the customer's click verifies

    @pytest.mark.parametrize("fields,reason", [
        ({}, "already_verified"),
        ({"email_verified": False, "email_verified_at": None, "password_hash": None},
         "no_password"),
    ], ids=["already-verified", "no-password"])
    def test_an_account_with_nothing_to_verify_is_refused(
            self, client, db_session, mailbox, admin, fields, reason):
        customer = _customer(db_session, **fields)

        r = _send(client, admin, customer.id, "verification-email")

        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "verification_email_not_applicable"
        assert detail["reasons"] == [reason]
        assert mailbox == []

    def test_a_transport_failure_is_reported(self, client, db_session, admin, monkeypatch):
        from app.services import email_verification

        customer = _customer(db_session, email_verified=False, email_verified_at=None)

        def down(**_kw):
            raise EmailSendError("relay refused connection")

        monkeypatch.setattr(email_verification, "send_email", down)
        r = _send(client, admin, customer.id, "verification-email")

        assert r.status_code == 502, r.text
        assert r.json()["detail"]["error"] == "verification_email_send_failed"

    def test_it_is_rate_limited_per_customer(self, client, db_session, mailbox, admin,
                                             monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "RATE_LIMIT_AUTH", 2)
        customer = _customer(db_session, email_verified=False, email_verified_at=None)
        other = _customer(db_session, "other@example.com", email_verified=False,
                          email_verified_at=None)

        codes = [_send(client, admin, customer.id, "verification-email").status_code
                 for _ in range(3)]

        assert codes == [200, 200, 429]
        assert len(mailbox) == 2
        assert _send(client, admin, other.id, "verification-email").status_code == 200


class TestTheUsersListShowsIt:
    def test_each_row_says_whether_the_address_is_verified_and_when_it_was_sent(
            self, client, db_session, admin):
        sent = _customer(db_session, "sent@example.com", onboarding_email_sent_at=datetime(
            2026, 12, 1, 9, 30, tzinfo=timezone.utc))
        waiting = _customer(db_session, "waiting@example.com", email_verified=False,
                            email_verified_at=None)

        rows = {u["email"]: u for u in
                client.get("/admin/users", headers=auth_headers(admin)).json()}

        assert rows["sent@example.com"]["email_verified"] is True
        assert rows["sent@example.com"]["onboarding_email_sent_at"].startswith("2026-12-01T09:30")
        assert rows["waiting@example.com"]["email_verified"] is False
        assert rows["waiting@example.com"]["onboarding_email_sent_at"] is None
        detail = client.get(f"/admin/users/{waiting.id}", headers=auth_headers(admin)).json()
        assert detail["email_verified"] is False
        assert client.get(f"/admin/users/{sent.id}",
                          headers=auth_headers(admin)).json()["email_verified"] is True
