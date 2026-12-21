"""Removing a custom SMTP mailbox erases its stored password.

Founder decision 2026-12-03: "It removes the password from everywhere; only
admins can see [the removed mailbox]; and no analytics will be removed."

Before this, `DELETE /smtp-accounts/{id}` only set `is_active = false`: the
encrypted password stayed in the row, the mailbox was listed back to the user
under "Not sending" and `PATCH is_active=true` revived it (GAP-OUT-15). The
row itself has to stay, because history names a mailbox by the STRING
`messages.sender_ref = "smtp:<id>"`. Spec: docs/features/inactive-mailboxes.md.

Offline (R-G6): no test here opens a socket; where a connection would be a bug
the replacement raises. Every clock that is compared is pinned.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.core.crypto import encrypt
from app.db import models as m
from app.integrations.outreach_base import OutboundMessage
from app.services import api_keys, custom_smtp_service as svc, pending_items, security_audit
from app.services.smtp_channel import SmtpChannel
from tests.conftest import auth_headers

PASSWORD = "not-a-real-secret"
NOW = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)
CREDENTIAL_WORDS = ("password", "ciphertext", "secret", "token", "credential")
REMOVED_CODE = "smtp_account_removed"


def _mailbox(db, user, email="sender@example.com", **kwargs) -> m.CustomSmtpAccount:
    values = dict(
        user_id=user.id, email_address=email, smtp_host="smtp.example.com",
        smtp_port=587, smtp_username=email,
        smtp_password_ciphertext=encrypt(PASSWORD),
        use_tls=True, daily_limit=25, is_active=True,
    )
    values.update(kwargs)
    row = m.CustomSmtpAccount(**values)
    db.add(row)
    db.commit()
    return row


def _row(db, account_id) -> m.CustomSmtpAccount:
    db.expire_all()
    return db.get(m.CustomSmtpAccount, account_id)


def _events(db, action):
    db.expire_all()
    return db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == action)).scalars().all()


@pytest.fixture()
def other_user(db_session):
    user = m.User(email="someone-else@example.com", email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def admin(db_session):
    user = m.User(email="admin-mailboxes@example.com", email_verified=True, is_admin=True)
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def no_socket():
    """Any attempt to open an SMTP connection fails the test."""
    boom = AssertionError("a test must never open an SMTP connection")
    with patch("smtplib.SMTP", side_effect=boom), patch("smtplib.SMTP_SSL", side_effect=boom):
        yield


@pytest.fixture()
def removed(client, db_session, test_user):
    """A mailbox its owner removed through the real route."""
    box = _mailbox(db_session, test_user, "gone@example.com")
    assert client.delete(f"/smtp-accounts/{box.id}").status_code == 204
    return _row(db_session, box.id)


def _sent_message(db, strategy, account_id, sent_at) -> m.Message:
    """One sent email tagged with the mailbox, as the send path tags it."""
    seq = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                     name="History", status=m.SequenceStatus.ACTIVE)
    lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id="H1",
                  full_name="Sample Person", company="Sample Co",
                  email="person@example.com", status=m.LeadStatus.VERIFIED)
    db.add_all([seq, lead])
    db.flush()
    message = m.Message(sequence_id=seq.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                        step_no=1, template="brief", status=m.MessageStatus.SENT,
                        sent_at=sent_at, sender_ref=f"smtp:{account_id}")
    db.add(message)
    db.commit()
    return message


# ---------------------------------------------------------------------------
# What a removal does to the row
# ---------------------------------------------------------------------------


class TestRemovalErasesTheCredential:
    def test_every_credential_column_is_null_after_removal(self, client, db_session,
                                                           test_user):
        box = _mailbox(db_session, test_user)

        assert client.delete(f"/smtp-accounts/{box.id}").status_code == 204

        raw = db_session.execute(
            m.CustomSmtpAccount.__table__.select().where(
                m.CustomSmtpAccount.__table__.c.id == box.id)).mappings().one()
        credential_columns = [name for name in raw
                              if any(word in name for word in CREDENTIAL_WORDS)]
        assert credential_columns == ["smtp_password_ciphertext"], (
            "a new credential column must be erased by remove_account and listed here")
        assert raw["smtp_password_ciphertext"] is None
        assert raw["is_active"] in (False, 0)

    def test_the_row_keeps_what_history_needs_and_says_who_and_when(
            self, client, db_session, test_user):
        box = _mailbox(db_session, test_user, "kept@example.com")
        before = datetime.now(timezone.utc) - timedelta(seconds=5)

        client.delete(f"/smtp-accounts/{box.id}")

        row = _row(db_session, box.id)
        assert row is not None, "the row must stay: history names it by id"
        assert (row.email_address, row.smtp_host) == ("kept@example.com", "smtp.example.com")
        assert row.removed_by_user_id == test_user.id
        stamped = row.removed_at
        assert stamped is not None
        if stamped.tzinfo is None:
            stamped = stamped.replace(tzinfo=timezone.utc)
        assert before <= stamped <= datetime.now(timezone.utc) + timedelta(seconds=5)

    def test_the_service_stamps_the_time_it_is_given(self, db_session, test_user):
        box = _mailbox(db_session, test_user)
        svc.remove_account(db_session, box.id, test_user.id, now=NOW)
        db_session.commit()
        stamped = _row(db_session, box.id).removed_at
        assert stamped.replace(tzinfo=timezone.utc) == NOW

    def test_removing_twice_is_quiet_and_keeps_the_first_stamp(self, client, db_session,
                                                               removed):
        first = removed.removed_at
        assert client.delete(f"/smtp-accounts/{removed.id}").status_code == 204
        assert _row(db_session, removed.id).removed_at == first
        assert len(_events(db_session, security_audit.SMTP_ACCOUNT_REMOVED)) == 1

    def test_another_tenants_mailbox_is_404_and_keeps_its_password(
            self, client, db_session, other_user):
        theirs = _mailbox(db_session, other_user, "theirs@example.com")
        assert client.delete(f"/smtp-accounts/{theirs.id}").status_code == 404
        row = _row(db_session, theirs.id)
        assert row.smtp_password_ciphertext is not None
        assert row.is_active is True and row.removed_at is None
        assert _events(db_session, security_audit.SMTP_ACCOUNT_REMOVED) == []


# ---------------------------------------------------------------------------
# History ("no analytics will be removed")
# ---------------------------------------------------------------------------


class TestHistoryStillResolves:
    def test_sends_today_and_the_sender_ref_survive_removal(
            self, client, db_session, test_user, verified_strategy):
        box = _mailbox(db_session, test_user)
        message = _sent_message(db_session, verified_strategy, box.id,
                                NOW - timedelta(hours=1))
        assert svc.sends_today(db_session, box.id, NOW) == 1

        client.delete(f"/smtp-accounts/{box.id}")

        assert svc.sends_today(db_session, box.id, NOW) == 1
        db_session.expire_all()
        ref = db_session.get(m.Message, message.id).sender_ref
        assert ref == f"smtp:{box.id}"
        resolved = db_session.get(m.CustomSmtpAccount, uuid.UUID(ref.removeprefix("smtp:")))
        assert resolved is not None and resolved.email_address == "sender@example.com"


# ---------------------------------------------------------------------------
# A removed mailbox cannot come back
# ---------------------------------------------------------------------------


class TestARemovedMailboxCannotComeBack:
    def _refused(self, resp):
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["error"] == REMOVED_CODE
        assert "add it again" in detail["message"].lower()
        assert PASSWORD not in resp.text

    def test_it_cannot_be_switched_back_on(self, client, db_session, removed, no_socket):
        self._refused(client.patch(f"/smtp-accounts/{removed.id}", json={"is_active": True}))
        assert _row(db_session, removed.id).is_active is False

    def test_it_cannot_be_given_a_password(self, client, db_session, removed, no_socket):
        self._refused(client.patch(f"/smtp-accounts/{removed.id}",
                                   json={"smtp_password": PASSWORD}))
        assert _row(db_session, removed.id).smtp_password_ciphertext is None

    def test_no_other_field_can_be_patched_either(self, client, db_session, removed):
        # 40, not 99: the per-mailbox limit is bounded at 50 (2026-12-21), so 99
        # is now refused as a validation error before the removal check runs.
        # 40 is still a different value from the stored 25, which is what matters.
        self._refused(client.patch(f"/smtp-accounts/{removed.id}", json={"daily_limit": 40}))
        assert _row(db_session, removed.id).daily_limit == 25

    def test_it_cannot_be_tested_and_is_never_dialled(self, client, removed, no_socket):
        self._refused(client.post(f"/smtp-accounts/{removed.id}/test"))

    def test_the_service_refuses_a_password_for_it(self, db_session, removed):
        with pytest.raises(svc.SmtpAccountRemoved):
            svc.set_password(db_session, removed, PASSWORD)
        assert _row(db_session, removed.id).smtp_password_ciphertext is None

    def test_another_tenant_gets_404_not_the_removed_code(
            self, client, db_session, other_user, no_socket):
        theirs = _mailbox(db_session, other_user, "theirs@example.com")
        svc.remove_account(db_session, theirs.id, other_user.id, now=NOW)
        db_session.commit()
        for resp in (client.patch(f"/smtp-accounts/{theirs.id}", json={"is_active": True}),
                     client.post(f"/smtp-accounts/{theirs.id}/test"),
                     client.delete(f"/smtp-accounts/{theirs.id}")):
            assert resp.status_code == 404, resp.text
            assert REMOVED_CODE not in resp.text


# ---------------------------------------------------------------------------
# Invisible to the customer
# ---------------------------------------------------------------------------


class TestInvisibleToTheOwner:
    def test_rest_list_with_and_without_include_inactive(self, client, db_session,
                                                         test_user, removed):
        paused = _mailbox(db_session, test_user, "paused@example.com", is_active=False)
        live = _mailbox(db_session, test_user, "live@example.com")

        assert [a["id"] for a in client.get("/smtp-accounts").json()] == [str(live.id)]
        listed = client.get("/smtp-accounts", params={"include_inactive": "true"}).json()
        assert {a["id"] for a in listed} == {str(paused.id), str(live.id)}, (
            "a paused or login-rejected mailbox stays under Not sending; a removed one "
            "is gone")

    def test_the_service_listing_excludes_it_unless_asked(self, db_session, test_user,
                                                          removed):
        assert svc.list_accounts(db_session, test_user.id, include_inactive=True) == []
        everything = svc.list_accounts(db_session, test_user.id, include_inactive=True,
                                       include_removed=True)
        assert [a.id for a in everything] == [removed.id]

    def test_needs_approval_does_not_count_it(self, client, db_session, test_user, removed):
        """Only removed mailboxes: nothing is switched off, so no item."""
        payload = client.get("/pending").json()
        assert [i for i in payload["items"]
                if i["category"] == pending_items.MAILBOX_INACTIVE] == []

        _mailbox(db_session, test_user, "rejected@example.com", is_active=False)
        payload = client.get("/pending").json()
        (item,) = [i for i in payload["items"]
                   if i["category"] == pending_items.MAILBOX_INACTIVE]
        assert item["count"] == 1, "the removed mailbox must not be counted"
        assert "1 custom SMTP mailbox " in item["detail"]

    def test_pick_account_never_picks_it(self, db_session, test_user, removed):
        assert svc.pick_account(db_session, test_user.id, now=NOW) is None
        # Even a row forced active by hand (no route can do this) is not picked.
        removed.is_active = True
        db_session.commit()
        assert svc.pick_account(db_session, test_user.id, now=NOW) is None

    def test_it_does_not_count_toward_the_cap(self, db_session, test_user, monkeypatch):
        monkeypatch.setattr(svc, "MAX_ACCOUNTS", 2)
        first = _mailbox(db_session, test_user, "one@example.com")
        _mailbox(db_session, test_user, "two@example.com")
        with pytest.raises(svc.SmtpServiceError, match="maximum 2"):
            svc.add_account(db_session, test_user.id, "three@example.com",
                            "smtp.example.com", 587, "three@example.com", PASSWORD)
        svc.remove_account(db_session, first.id, test_user.id, now=NOW)
        db_session.commit()
        added = svc.add_account(db_session, test_user.id, "three@example.com",
                                "smtp.example.com", 587, "three@example.com", PASSWORD)
        assert added.is_active is True

    def test_the_same_address_can_be_added_again_as_a_new_mailbox(
            self, client, db_session, removed):
        resp = client.post("/smtp-accounts", json={
            "email_address": "gone@example.com", "smtp_host": "smtp.example.com",
            "smtp_username": "gone@example.com", "smtp_password": PASSWORD})
        assert resp.status_code == 201, resp.text
        assert resp.json()["id"] != str(removed.id)
        assert _row(db_session, removed.id).smtp_password_ciphertext is None


class TestMailboxesOffBeforeThisChangeAreNotRemoved:
    def test_an_inactive_row_with_no_removal_stamp_is_untouched_and_revivable(
            self, client, db_session, test_user, no_socket):
        """Rows already inactive at deploy: nobody can tell a removal from a
        pause or a rejected login, so none of them is treated as removed."""
        old = _mailbox(db_session, test_user, "old@example.com", is_active=False)

        listed = client.get("/smtp-accounts", params={"include_inactive": "true"}).json()
        assert [a["id"] for a in listed] == [str(old.id)]
        assert _row(db_session, old.id).smtp_password_ciphertext is not None

        resp = client.patch(f"/smtp-accounts/{old.id}", json={"is_active": True})
        assert resp.status_code == 200 and resp.json()["is_active"] is True


# ---------------------------------------------------------------------------
# The channel
# ---------------------------------------------------------------------------


class TestTheChannelTreatsNoPasswordAsUnusable:
    def test_send_reports_the_mailbox_unusable_without_raising_or_dialling(
            self, db_session, removed, no_socket):
        result = SmtpChannel(removed).send(OutboundMessage(
            to_address="person@example.com", subject="s", body="b", lead_id=str(uuid.uuid4()),
            message_id=str(uuid.uuid4())))
        assert result.ok is False
        assert (result.raw or {}).get("mailbox_unusable") is True
        assert not result.permanent_failure, "the MESSAGE stays scheduled"

    def test_health_check_is_false_without_dialling(self, removed, no_socket):
        assert SmtpChannel(removed).health_check() is False


# ---------------------------------------------------------------------------
# Admin view
# ---------------------------------------------------------------------------


class TestAdminView:
    def _url(self, user):
        return f"/admin/users/{user.id}/smtp-accounts"

    def test_admin_sees_removed_mailboxes_and_no_credential(
            self, client, db_session, test_user, admin, removed):
        live = _mailbox(db_session, test_user, "live@example.com")

        resp = client.get(self._url(test_user), headers=auth_headers(admin))

        assert resp.status_code == 200, resp.text
        by_id = {row["id"]: row for row in resp.json()}
        assert set(by_id) == {str(removed.id), str(live.id)}
        gone = by_id[str(removed.id)]
        assert gone["removed_at"] is not None
        assert gone["removed_by_user_id"] == str(test_user.id)
        assert gone["email_address"] == "gone@example.com"
        assert by_id[str(live.id)]["removed_at"] is None
        for row in resp.json():
            assert not [k for k in row if any(w in k for w in CREDENTIAL_WORDS)], row
        assert encrypt(PASSWORD)[:12] not in resp.text and PASSWORD not in resp.text
        assert str(live.smtp_password_ciphertext) not in resp.text

    def test_it_lists_only_the_named_users_mailboxes(self, client, db_session, test_user,
                                                     other_user, admin):
        _mailbox(db_session, test_user, "mine@example.com")
        theirs = _mailbox(db_session, other_user, "theirs@example.com")
        resp = client.get(self._url(other_user), headers=auth_headers(admin))
        assert [row["id"] for row in resp.json()] == [str(theirs.id)]

    def test_unknown_user_is_404(self, client, admin):
        resp = client.get(f"/admin/users/{uuid.uuid4()}/smtp-accounts",
                          headers=auth_headers(admin))
        assert resp.status_code == 404

    def test_a_non_admin_is_refused(self, client, test_user, removed):
        """`client` is signed in as the non-admin owner of the mailbox."""
        resp = client.get(self._url(test_user))
        assert resp.status_code == 403, resp.text
        assert "gone@example.com" not in resp.text

    def test_an_admins_api_key_is_refused(self, client, db_session, test_user, admin,
                                          removed):
        _row_, key = api_keys.create(db_session, admin.id, "script")
        db_session.commit()
        resp = client.get(self._url(test_user), headers={"Authorization": f"Bearer {key}"})
        assert resp.status_code == 403, resp.text
        assert "gone@example.com" not in resp.text

    def test_no_token_is_refused(self, client, test_user, removed):
        resp = client.get(self._url(test_user), headers={"Authorization": ""})
        assert resp.status_code == 401, resp.text


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


class TestAudit:
    def test_adding_a_mailbox_writes_one_audit_row_without_the_password(
            self, client, db_session, test_user):
        resp = client.post("/smtp-accounts", json={
            "email_address": "new@example.com", "smtp_host": "smtp.example.com",
            "smtp_username": "new@example.com", "smtp_password": PASSWORD})
        assert resp.status_code == 201, resp.text

        (event,) = _events(db_session, security_audit.SMTP_ACCOUNT_ADDED)
        assert event.user_id == test_user.id and event.owner_user_id == test_user.id
        assert (event.target_type, event.target_id) == ("smtp_account", resp.json()["id"])
        assert PASSWORD not in str(event.details_json)
        assert "ciphertext" not in str(event.details_json)

    def test_a_refused_add_writes_no_audit_row(self, client, db_session, test_user,
                                               monkeypatch):
        monkeypatch.setattr(svc, "MAX_ACCOUNTS", 0)
        resp = client.post("/smtp-accounts", json={
            "email_address": "new@example.com", "smtp_host": "smtp.example.com",
            "smtp_username": "new@example.com", "smtp_password": PASSWORD})
        assert resp.status_code == 400
        assert _events(db_session, security_audit.SMTP_ACCOUNT_ADDED) == []

    def test_removing_a_mailbox_writes_one_audit_row(self, db_session, test_user, removed):
        (event,) = _events(db_session, security_audit.SMTP_ACCOUNT_REMOVED)
        assert event.user_id == test_user.id and event.owner_user_id == test_user.id
        assert (event.target_type, event.target_id) == ("smtp_account", str(removed.id))
        assert (event.details_json or {}).get("credentials_erased") is True
