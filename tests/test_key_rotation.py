"""ENCRYPTION_KEY rotation reaches every stored secret (SECURITY.md,
"ENCRYPTION_KEY: Rotation Procedure").

`crypto.rotate_all_secrets` re-encrypted integration_tokens and the 2-step
secrets only. Gmail and Microsoft 365 token sets, SMTP mailbox passwords,
webhook signing secrets and encrypted tool settings stayed under the OLD
key, so removing ENCRYPTION_KEY_PREVIOUS (step 6 of the procedure) made every
one of them undecryptable: no mailbox could send.

Each test encrypts under an old key, swaps the keys the way the procedure
does, rotates, then REMOVES the old key and decrypts under the new key
alone. Nothing here touches a real key or a real database (R-S1, R-S2): the
keys are generated in the test and the session is SQLite in memory.
"""

from __future__ import annotations

import json
import os

import pytest
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select

from app.core import crypto
from app.db import models as m
from app.db.base import Base

SECRET = "not-a-real-secret-value"


@pytest.fixture()
def keys(monkeypatch):
    """Start under an OLD key; `swap()` installs a new primary with the old
    one as previous; `drop_old()` removes the previous key."""
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("ENCRYPTION_KEY", old)
    monkeypatch.delenv("ENCRYPTION_KEY_PREVIOUS", raising=False)
    crypto._get_fernet.cache_clear()

    class Keys:
        def swap(self):
            monkeypatch.setenv("ENCRYPTION_KEY", new)
            monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", old)
            crypto._get_fernet.cache_clear()

        def drop_old(self):
            monkeypatch.delenv("ENCRYPTION_KEY_PREVIOUS")
            crypto._get_fernet.cache_clear()

        def under_new_key_alone(self, ciphertext: str) -> str:
            return Fernet(new.encode()).decrypt(ciphertext.encode()).decode()

    yield Keys()
    monkeypatch.undo()
    crypto._get_fernet.cache_clear()


@pytest.fixture()
def owner(db_session):
    user = m.User(email="owner@example.com", email_verified=True, password_hash="x")
    db_session.add(user)
    db_session.commit()
    return user


def _gmail(db, user):
    return m.GmailAccount(user_id=user.id, email_address="sender@example.com",
                          token_ciphertext=crypto.encrypt_json({"refresh_token": SECRET}),
                          scopes="send")


def _m365(db, user):
    return m.Microsoft365Account(user_id=user.id, email_address="sender@example.com",
                                 token_ciphertext=crypto.encrypt_json(
                                     {"refresh_token": SECRET}))


def _smtp(db, user):
    return m.CustomSmtpAccount(user_id=user.id, email_address="desk@mail.example.com",
                               smtp_host="smtp.example.com", smtp_port=587,
                               smtp_username="desk@mail.example.com",
                               smtp_password_ciphertext=crypto.encrypt(SECRET))


def _webhook(db, user):
    return m.WebhookTarget(user_id=user.id, url="https://hooks.example.com/in",
                           secret_encrypted=crypto.encrypt(SECRET), event_types=[])


def _tool_setting(db, user):
    return m.ToolIntegrationSettings(user_id=user.id, tool_name="postiq",
                                    config_key="api_key",
                                    config_value=crypto.encrypt(SECRET), is_encrypted=True)


def _integration_token(db, user):
    return m.IntegrationToken(user_id=user.id, provider="hubspot",
                              encrypted_value=crypto.encrypt(SECRET))


#: (table, column) -> (row builder, how the plaintext reads back)
CASES = {
    ("gmail_accounts", "token_ciphertext"): (_gmail, "json"),
    ("microsoft365_accounts", "token_ciphertext"): (_m365, "json"),
    ("custom_smtp_accounts", "smtp_password_ciphertext"): (_smtp, "text"),
    ("webhook_targets", "secret_encrypted"): (_webhook, "text"),
    ("tool_integration_settings", "config_value"): (_tool_setting, "text"),
    ("integration_tokens", "encrypted_value"): (_integration_token, "text"),
}


def _stored(db, table_name, column):
    table = Base.metadata.tables[table_name]
    return db.execute(select(table.c[column])).scalar_one()


class TestEveryColumnIsRotated:
    def test_there_is_a_case_for_every_registered_column(self):
        assert set(CASES) == {(t, c) for t, c, _flag in crypto.ENCRYPTED_COLUMNS}

    @pytest.mark.parametrize("table_name,column", sorted(CASES))
    def test_a_value_under_the_old_key_decrypts_under_the_new_key_alone(
            self, db_session, owner, keys, table_name, column):
        build, kind = CASES[(table_name, column)]
        db_session.add(build(db_session, owner))
        db_session.commit()
        before = _stored(db_session, table_name, column)
        keys.swap()

        result = crypto.rotate_all_secrets(db_session)

        keys.drop_old()
        db_session.expire_all()
        after = _stored(db_session, table_name, column)
        assert after != before
        with pytest.raises(InvalidToken):
            Fernet(os.environ["ENCRYPTION_KEY"].encode()).decrypt(before.encode())
        plaintext = keys.under_new_key_alone(after)
        assert (json.loads(plaintext)["refresh_token"] if kind == "json" else plaintext) \
            == SECRET
        assert result["tables"][f"{table_name}.{column}"] == {
            "rotated": 1, "current": 0, "failed": 0}
        assert result["rotated"] == 1 and result["failed"] == 0

    def test_the_mailbox_can_still_be_read_by_the_send_path_afterwards(
            self, db_session, owner, keys):
        """The symptom: after step 6 no SMTP password could be decrypted."""
        db_session.add(_smtp(db_session, owner))
        db_session.commit()
        keys.swap()
        crypto.rotate_all_secrets(db_session)
        keys.drop_old()
        db_session.expire_all()

        account = db_session.query(m.CustomSmtpAccount).one()

        assert crypto.decrypt(account.smtp_password_ciphertext) == SECRET


class TestItIsSafeToRun:
    def test_null_and_plain_values_are_skipped(self, db_session, owner, keys):
        gone = _smtp(db_session, owner)
        gone.smtp_password_ciphertext = None          # a removed mailbox
        plain = m.ToolIntegrationSettings(user_id=owner.id, tool_name="postiq",
                                         config_key="workspace", config_value="acme",
                                         is_encrypted=False)
        db_session.add_all([gone, plain])
        db_session.commit()
        keys.swap()

        result = crypto.rotate_all_secrets(db_session)

        db_session.expire_all()
        assert result["rotated"] == 0 and result["failed"] == 0
        assert db_session.query(m.CustomSmtpAccount).one().smtp_password_ciphertext is None
        assert db_session.query(m.ToolIntegrationSettings).one().config_value == "acme"

    def test_a_second_run_changes_nothing(self, db_session, owner, keys):
        db_session.add_all([_gmail(db_session, owner), _webhook(db_session, owner)])
        db_session.commit()
        keys.swap()
        first = crypto.rotate_all_secrets(db_session)
        db_session.expire_all()
        once = (_stored(db_session, "gmail_accounts", "token_ciphertext"),
                _stored(db_session, "webhook_targets", "secret_encrypted"))

        second = crypto.rotate_all_secrets(db_session)

        db_session.expire_all()
        assert first["rotated"] == 2 and second["rotated"] == 0 and second["failed"] == 0
        assert second["tables"]["gmail_accounts.token_ciphertext"]["current"] == 1
        assert (_stored(db_session, "gmail_accounts", "token_ciphertext"),
                _stored(db_session, "webhook_targets", "secret_encrypted")) == once

    def test_a_value_no_key_can_read_is_counted_and_left_alone(self, db_session, owner,
                                                               keys):
        stranger = Fernet(Fernet.generate_key()).encrypt(b"lost").decode()
        broken = _webhook(db_session, owner)
        broken.secret_encrypted = stranger
        db_session.add_all([broken, _gmail(db_session, owner)])
        db_session.commit()
        keys.swap()

        result = crypto.rotate_all_secrets(db_session)

        db_session.expire_all()
        assert result["failed"] == 1 and result["rotated"] == 1
        assert result["tables"]["webhook_targets.secret_encrypted"]["failed"] == 1
        assert _stored(db_session, "webhook_targets", "secret_encrypted") == stranger

    def test_only_the_named_row_changes(self, db_session, owner, keys):
        other = m.User(email="other@example.com", email_verified=True, password_hash="x")
        db_session.add(other)
        db_session.commit()
        db_session.add_all([_gmail(db_session, owner), _gmail(db_session, other)])
        db_session.commit()
        keys.swap()

        assert crypto.rotate_all_secrets(db_session)["rotated"] == 2
        keys.drop_old()
        db_session.expire_all()
        for account in db_session.query(m.GmailAccount):
            assert crypto.decrypt_json(account.token_ciphertext) == {"refresh_token": SECRET}


class TestNoCiphertextColumnIsForgotten:
    """A column that LOOKS like ciphertext must be registered for rotation.
    Add it to crypto.ENCRYPTED_COLUMNS (or, when its own service rotates it,
    to crypto.ROTATED_ELSEWHERE) -- and give it a case above."""

    #: Looks like ciphertext by name, is not Fernet ciphertext under
    #: ENCRYPTION_KEY: (table, column) -> why.
    NOT_CIPHERTEXT: dict[tuple[str, str], str] = {
        ("integration_tokens", "value"): "legacy plaintext, backfilled to NULL",
    }

    @staticmethod
    def _looks_encrypted(name: str) -> bool:
        if name.startswith("is_"):
            return False                 # a boolean flag, not a value
        return (name.endswith("_ciphertext") or name.endswith("_encrypted")
                or name.startswith("encrypted_"))

    def test_every_ciphertext_looking_column_is_registered(self):
        registered = ({(t, c) for t, c, _flag in crypto.ENCRYPTED_COLUMNS}
                      | set(crypto.ROTATED_ELSEWHERE))
        missing = sorted(
            (table.name, column.name)
            for table in Base.metadata.sorted_tables for column in table.columns
            if self._looks_encrypted(column.name)
            and (table.name, column.name) not in registered
            and (table.name, column.name) not in self.NOT_CIPHERTEXT)
        assert missing == [], (
            f"ciphertext columns the key rotation would skip: {missing}. Register each "
            "in app/core/crypto.py ENCRYPTED_COLUMNS.")

    def test_every_table_with_an_is_encrypted_flag_is_registered(self):
        flagged = {table.name for table in Base.metadata.sorted_tables
                   if "is_encrypted" in table.c}
        registered = {t for t, _c, flag in crypto.ENCRYPTED_COLUMNS if flag == "is_encrypted"}
        assert flagged == registered

    def test_the_scan_would_catch_a_new_column(self):
        assert self._looks_encrypted("imap_password_ciphertext")
        assert self._looks_encrypted("api_secret_encrypted")
        assert self._looks_encrypted("encrypted_refresh_token")
        assert not self._looks_encrypted("is_encrypted")

    def test_every_registered_column_exists(self):
        for table_name, column, flag in crypto.ENCRYPTED_COLUMNS:
            table = Base.metadata.tables[table_name]
            assert column in table.c and "id" in table.c
            assert flag is None or flag in table.c
        for table_name, column in crypto.ROTATED_ELSEWHERE:
            assert column in Base.metadata.tables[table_name].c

    def test_every_write_of_ciphertext_in_app_goes_to_a_registered_column(self):
        """The other direction: an `encrypt(...)` assigned to an attribute or
        passed as a keyword names a column, and that column must be
        registered -- whatever it is called."""
        import ast
        import pathlib

        registered = ({c for _t, c, _f in crypto.ENCRYPTED_COLUMNS}
                      | {c for _t, c in crypto.ROTATED_ELSEWHERE})
        calls = {"encrypt", "encrypt_str", "encrypt_json"}

        def is_encrypt(node) -> bool:
            if not isinstance(node, ast.Call):
                return False
            func = node.func
            return (func.attr if isinstance(func, ast.Attribute)
                    else getattr(func, "id", None)) in calls

        root = pathlib.Path(__file__).resolve().parents[1] / "app"
        unknown = []
        for path in sorted(root.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Assign) and is_encrypt(node.value):
                    for target in node.targets:
                        if isinstance(target, ast.Attribute) and target.attr not in registered:
                            unknown.append(f"{path.relative_to(root.parent)}: {target.attr}")
                elif isinstance(node, ast.keyword) and node.arg and is_encrypt(node.value):
                    if node.arg not in registered:
                        unknown.append(f"{path.relative_to(root.parent)}: {node.arg}")
        assert unknown == [], f"ciphertext written to an unregistered column: {unknown}"
