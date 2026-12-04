"""A customer's data export includes their SMTP mailboxes
(docs/features/inactive-mailboxes.md, "In the account export").

`custom_smtp_accounts` sat in account_export.EXCLUDED with the note "exported
via the gmail_accounts path as 'connected_email_accounts'" -- a name that
existed nowhere, so the mailboxes were in no export at all. The table is now
in the ownership map, with the password ciphertext redacted like every other
credential, and is still deleted with the account.

The rules themselves (every table in OWNERSHIP or EXCLUDED, every OWNERSHIP
table with an erasure decision) are pinned by the sealed
tests/test_account_export.py and tests/test_account_erasure.py; this file
covers only the mailbox rows. Synthetic addresses only (R-S5).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.core import crypto
from app.db import models as m
from app.services import account_erasure as ae
from app.services import account_export as ax
from app.services import custom_smtp_service

NOW = datetime(2026, 12, 2, 10, 17, tzinfo=timezone.utc)
PASSWORD = "not-a-real-mailbox-password"


def _user(db, email) -> m.User:
    user = m.User(email=email, email_verified=True, password_hash="x")
    db.add(user)
    db.commit()
    return user


def _mailbox(db, user, name, **fields) -> m.CustomSmtpAccount:
    address = f"{name}@mail.example.com"
    values = {"user_id": user.id, "email_address": address, "display_name": f"Desk {name}",
              "smtp_host": "smtp.example.com", "smtp_port": 587, "smtp_username": address,
              "smtp_password_ciphertext": crypto.encrypt(PASSWORD), "daily_limit": 40,
              "is_active": True}
    values.update(fields)
    row = m.CustomSmtpAccount(**values)
    db.add(row)
    db.commit()
    return row


@pytest.fixture()
def alice(db_session):
    return _user(db_session, "alice@a.example")


@pytest.fixture()
def bob(db_session):
    return _user(db_session, "bob@b.example")


def _exported(db, user) -> list[dict]:
    return ax.build(db, user.id)["tables"]["custom_smtp_accounts"]


class TestTheExport:
    def test_the_mailboxes_are_in_it_with_what_the_customer_entered(self, db_session, alice):
        _mailbox(db_session, alice, "sales")
        _mailbox(db_session, alice, "paused", is_active=False, daily_limit=10)

        rows = {row["email_address"]: row for row in _exported(db_session, alice)}

        assert set(rows) == {"sales@mail.example.com", "paused@mail.example.com"}
        sales = rows["sales@mail.example.com"]
        assert sales["smtp_host"] == "smtp.example.com" and sales["smtp_port"] == 587
        assert sales["smtp_username"] == "sales@mail.example.com"
        assert sales["display_name"] == "Desk sales" and sales["daily_limit"] == 40
        assert sales["is_active"] is True and sales["removed_at"] is None
        assert sales["created_at"] and sales["updated_at"]
        paused = rows["paused@mail.example.com"]
        assert paused["is_active"] is False and paused["daily_limit"] == 10

    def test_a_removed_mailbox_is_listed_with_when_it_was_removed(self, db_session, alice):
        gone = _mailbox(db_session, alice, "gone")
        custom_smtp_service.remove_account(db_session, gone.id, alice.id, now=NOW)
        db_session.commit()

        (row,) = _exported(db_session, alice)

        assert row["is_active"] is False
        assert row["removed_at"] == NOW.isoformat()
        assert row["removed_by_user_id"] == str(alice.id)
        assert row["smtp_password_ciphertext"] is None, "erased at removal: nothing to redact"

    def test_the_password_is_redacted_and_appears_nowhere(self, db_session, alice):
        row = _mailbox(db_session, alice, "sales")
        ciphertext = row.smtp_password_ciphertext

        out = ax.build(db_session, alice.id)

        assert out["tables"]["custom_smtp_accounts"][0]["smtp_password_ciphertext"] \
            == ax.REDACTED
        text = json.dumps(out)
        assert ciphertext not in text and PASSWORD not in text
        assert "smtp_password_ciphertext" in out["redacted"]

    def test_no_credential_column_of_the_table_is_exported(self):
        """Any column of this table that holds a secret must be redacted: a
        column added later with a credential-looking name fails here."""
        hidden = ax.REDACTED_COLUMNS | ax.REDACTED_BY_TABLE.get("custom_smtp_accounts",
                                                                frozenset())
        secret_like = ("password", "ciphertext", "encrypted", "secret", "token")
        for column in m.CustomSmtpAccount.__table__.columns:
            if any(word in column.name for word in secret_like):
                assert column.name in hidden, f"{column.name} would be exported"

    def test_another_accounts_mailboxes_never_appear(self, db_session, alice, bob):
        _mailbox(db_session, alice, "sales")
        _mailbox(db_session, bob, "theirs")

        text = json.dumps(ax.build(db_session, alice.id))

        assert "theirs@mail.example.com" not in text and str(bob.id) not in text
        assert [r["email_address"] for r in _exported(db_session, bob)] \
            == ["theirs@mail.example.com"]

    def test_the_table_is_exported_not_excluded(self):
        assert ax.OWNERSHIP["custom_smtp_accounts"] == ["user_id"]
        assert "custom_smtp_accounts" not in ax.EXCLUDED
        assert "connected_email_accounts" not in json.dumps(ax.EXCLUDED)


class TestErasureStillDeletesThem:
    def test_deleting_the_account_deletes_its_mailboxes_and_nobody_elses(
            self, db_session, alice, bob):
        _mailbox(db_session, alice, "sales")
        _mailbox(db_session, bob, "theirs")
        assert ae.ERASURE["custom_smtp_accounts"] == ae.DELETE

        ae.erase_account(db_session, alice, now=NOW)
        db_session.commit()

        left = [row.email_address for row in db_session.query(m.CustomSmtpAccount)]
        assert left == ["theirs@mail.example.com"]
