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

Second half (founder instruction 2026-12-04, "fix it so the user can rotate
the encryption key"; docs/features/key-rotation.md): the rotation has a dry
run whose counts equal the real run's, names an unreadable row by table and
id and leaves it alone, refuses when there is no old key to rotate from, is
safe to repeat, and sits behind an admin-only, rate-limited, audited route
with a read-only pre-flight. What a rotation cannot reach -- links already
delivered -- is tests/test_link_token_keys.py.
"""

from __future__ import annotations

import json
import logging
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


def _two_step_secret(db, user):
    return m.TwoStepSettings(user_id=user.id, secret_encrypted=crypto.encrypt(SECRET))


def _two_step_pending(db, user):
    return m.TwoStepSettings(user_id=user.id,
                             pending_secret_encrypted=crypto.encrypt(SECRET))


#: (table, column) -> (row builder, how the plaintext reads back)
CASES = {
    ("gmail_accounts", "token_ciphertext"): (_gmail, "json"),
    ("microsoft365_accounts", "token_ciphertext"): (_m365, "json"),
    ("custom_smtp_accounts", "smtp_password_ciphertext"): (_smtp, "text"),
    ("webhook_targets", "secret_encrypted"): (_webhook, "text"),
    ("tool_integration_settings", "config_value"): (_tool_setting, "text"),
    ("integration_tokens", "encrypted_value"): (_integration_token, "text"),
    ("two_step_settings", "secret_encrypted"): (_two_step_secret, "text"),
    ("two_step_settings", "pending_secret_encrypted"): (_two_step_pending, "text"),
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


# --------------------------------------------------------------------------
# The run: dry run, unreadable rows, refusals, repeatability
# --------------------------------------------------------------------------

def _everything(db, user):
    """One row in every registered column (2-step: both in one row)."""
    rows = [_gmail(db, user), _m365(db, user), _smtp(db, user), _webhook(db, user),
            _tool_setting(db, user), _integration_token(db, user),
            m.TwoStepSettings(user_id=user.id, secret_encrypted=crypto.encrypt(SECRET),
                              pending_secret_encrypted=crypto.encrypt(SECRET))]
    db.add_all(rows)
    db.commit()
    return rows


def _snapshot(db) -> dict[str, list]:
    db.expire_all()
    out = {}
    for table_name, column, _flag in crypto.ENCRYPTED_COLUMNS:
        table = Base.metadata.tables[table_name]
        out[f"{table_name}.{column}"] = sorted(
            (str(row_id), value) for row_id, value in
            db.execute(select(table.c.id, table.c[column])).all())
    return out


class TestTheDryRun:
    def test_it_changes_nothing(self, db_session, owner, keys):
        _everything(db_session, owner)
        keys.swap()
        before = _snapshot(db_session)

        result = crypto.rotate_all_secrets(db_session, dry_run=True)

        assert result["dry_run"] is True and result["rotated"] == 8
        assert _snapshot(db_session) == before
        assert not db_session.dirty and not db_session.new

    def test_its_counts_equal_the_real_runs(self, db_session, owner, keys):
        _everything(db_session, owner)
        stranger = _webhook(db_session, owner)
        stranger.secret_encrypted = Fernet(Fernet.generate_key()).encrypt(b"lost").decode()
        db_session.add(stranger)
        db_session.commit()
        keys.swap()
        already = _integration_token(db_session, owner)       # written under the NEW key
        already.provider = "salesforce"
        db_session.add(already)
        db_session.commit()

        dry = crypto.rotate_all_secrets(db_session, dry_run=True)
        real = crypto.rotate_all_secrets(db_session)

        for key in ("rotated", "failed", "tables", "unreadable", "errors"):
            assert dry[key] == real[key], key
        assert (dry["dry_run"], real["dry_run"]) == (True, False)
        assert real["rotated"] == 8 and real["failed"] == 1
        assert real["tables"]["integration_tokens.encrypted_value"] == {
            "rotated": 1, "current": 1, "failed": 0}

    def test_a_dry_run_after_the_real_run_finds_nothing_left(self, db_session, owner, keys):
        _everything(db_session, owner)
        keys.swap()
        crypto.rotate_all_secrets(db_session)

        after = crypto.rotate_all_secrets(db_session, dry_run=True)

        assert after["rotated"] == 0 and after["failed"] == 0
        assert all(counts["rotated"] == 0 for counts in after["tables"].values())


class TestAnUnreadableValue:
    @pytest.fixture()
    def broken(self, db_session, owner, keys):
        """One webhook secret and one mailbox password no configured key reads."""
        lost = Fernet(Fernet.generate_key())
        webhook = _webhook(db_session, owner)
        webhook.secret_encrypted = lost.encrypt(b"lost-webhook-secret").decode()
        mailbox = _smtp(db_session, owner)
        mailbox.smtp_password_ciphertext = "this-is-not-ciphertext-at-all"
        db_session.add_all([webhook, mailbox, _gmail(db_session, owner)])
        db_session.commit()
        keys.swap()
        return webhook, mailbox

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_it_is_named_by_table_and_row_id_only(self, db_session, broken, dry_run):
        webhook, mailbox = broken
        webhook_value, mailbox_value = (webhook.secret_encrypted,
                                        mailbox.smtp_password_ciphertext)

        result = crypto.rotate_all_secrets(db_session, dry_run=dry_run)

        assert sorted((row["table"], row["column"], row["row_id"])
                      for row in result["unreadable"]) == sorted([
            ("webhook_targets", "secret_encrypted", str(webhook.id)),
            ("custom_smtp_accounts", "smtp_password_ciphertext", str(mailbox.id))])
        assert result["failed"] == 2 and result["unreadable_truncated"] is False
        report = json.dumps(result)
        for value in (webhook_value, mailbox_value, "lost-webhook-secret", SECRET):
            assert value not in report

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_it_is_left_exactly_as_it_was(self, db_session, broken, dry_run):
        webhook, mailbox = broken
        before = (webhook.secret_encrypted, mailbox.smtp_password_ciphertext)

        crypto.rotate_all_secrets(db_session, dry_run=dry_run)

        db_session.expire_all()
        assert (webhook.secret_encrypted, mailbox.smtp_password_ciphertext) == before

    def test_the_readable_rows_beside_it_are_still_rotated(self, db_session, broken, keys):
        result = crypto.rotate_all_secrets(db_session)

        keys.drop_old()
        db_session.expire_all()
        assert result["tables"]["gmail_accounts.token_ciphertext"]["rotated"] == 1
        account = db_session.query(m.GmailAccount).one()
        assert crypto.decrypt_json(account.token_ciphertext) == {"refresh_token": SECRET}

    def test_nothing_of_it_is_logged(self, db_session, broken, caplog):
        import structlog

        webhook, mailbox = broken
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            crypto.rotate_all_secrets(db_session)

        lines = [r.getMessage() for r in caplog.records] + [repr(e) for e in events]
        failed = [e for e in events if e.get("event") == "crypto.rotation_failed"]
        assert {e["row_id"] for e in failed} == {str(webhook.id), str(mailbox.id)}
        for line in lines:
            assert webhook.secret_encrypted not in line
            assert mailbox.smtp_password_ciphertext not in line
            assert SECRET not in line and "lost-webhook-secret" not in line

    def test_a_retired_link_key_is_not_tried_for_stored_secrets(
            self, db_session, owner, keys, monkeypatch):
        """Data at rest must end up under the CURRENT key or be reported: a
        value that only a retired link key reads is unreadable here."""
        from app.config import settings

        retired = Fernet.generate_key()
        row = _webhook(db_session, owner)
        row.secret_encrypted = Fernet(retired).encrypt(SECRET.encode()).decode()
        db_session.add(row)
        db_session.commit()
        keys.swap()
        monkeypatch.setattr(settings, "LINK_TOKEN_KEYS_RETIRED", retired.decode())

        result = crypto.rotate_all_secrets(db_session)

        assert result["failed"] == 1 and result["rotated"] == 0


class TestItRefusesWithNothingToRotateFrom:
    def test_no_previous_key(self, db_session, owner, keys):
        db_session.add(_gmail(db_session, owner))
        db_session.commit()
        before = _snapshot(db_session)

        for dry_run in (True, False):
            with pytest.raises(crypto.RotationRefused) as refused:
                crypto.rotate_all_secrets(db_session, dry_run=dry_run)
            assert refused.value.code == crypto.NO_PREVIOUS_KEY
        assert _snapshot(db_session) == before

    def test_previous_equals_current(self, db_session, owner, keys, monkeypatch):
        monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", os.environ["ENCRYPTION_KEY"])

        with pytest.raises(crypto.RotationRefused) as refused:
            crypto.rotate_all_secrets(db_session)
        assert refused.value.code == crypto.PREVIOUS_KEY_IS_CURRENT

    def test_previous_is_not_a_key(self, db_session, owner, keys, monkeypatch):
        monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", "pasted-wrong")

        with pytest.raises(crypto.RotationRefused) as refused:
            crypto.rotate_all_secrets(db_session)
        assert refused.value.code == crypto.PREVIOUS_KEY_INVALID
        assert "pasted-wrong" not in refused.value.message

    def test_the_messages_name_variables_never_values(self, keys, monkeypatch):
        old = os.environ["ENCRYPTION_KEY"]
        for previous in (None, old, "pasted-wrong"):
            if previous is None:
                monkeypatch.delenv("ENCRYPTION_KEY_PREVIOUS", raising=False)
            else:
                monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", previous)
            with pytest.raises(crypto.RotationRefused) as refused:
                crypto.require_previous_key()
            assert "ENCRYPTION_KEY_PREVIOUS" in refused.value.message
            assert old not in refused.value.message


class TestOneColumnOneTransaction:
    def test_a_column_that_fails_is_reported_and_the_others_still_rotate(
            self, db_session, owner, keys, monkeypatch):
        _everything(db_session, owner)
        keys.swap()
        real_scan = crypto.scan_column

        def scan(db, table, column, flag, *, write):
            if table == "webhook_targets":
                raise RuntimeError("connection lost")
            return real_scan(db, table, column, flag, write=write)

        monkeypatch.setattr(crypto, "scan_column", scan)

        first = crypto.rotate_all_secrets(db_session)

        assert first["errors"] == [{"table": "webhook_targets", "column": "secret_encrypted",
                                    "error": "RuntimeError"}]
        assert first["rotated"] == 7
        # Running it again finishes the job and repeats nothing.
        monkeypatch.setattr(crypto, "scan_column", real_scan)
        second = crypto.rotate_all_secrets(db_session)
        assert second["errors"] == [] and second["rotated"] == 1
        assert second["tables"]["webhook_targets.secret_encrypted"]["rotated"] == 1
        keys.drop_old()
        db_session.expire_all()
        assert crypto.decrypt(db_session.query(m.WebhookTarget).one().secret_encrypted) \
            == SECRET


# --------------------------------------------------------------------------
# The pre-flight (read-only)
# --------------------------------------------------------------------------

class TestThePreflight:
    @pytest.fixture()
    def preflight(self):
        from app.services import key_rotation

        return key_rotation.preflight

    def test_a_healthy_deployment_is_safe_to_rotate(self, db_session, owner, keys, preflight):
        _everything(db_session, owner)

        report = preflight(db_session)

        assert report["safe_to_rotate"] is True and report["problems"] == []
        assert report["rotation_in_progress"] is False and report["pending"] == 0
        assert report["columns"]["gmail_accounts.token_ciphertext"] == {
            "values": 1, "under_current_key": 1, "under_previous_key": 0, "unreadable": 0}
        assert set(report["columns"]) == {f"{t}.{c}" for t, c, _f in crypto.ENCRYPTED_COLUMNS}
        assert report["link_tokens"]["round_trip"] is True
        assert report["keys"]["ENCRYPTION_KEY"] == "valid"
        assert report["keys"]["ENCRYPTION_KEY_PREVIOUS"] == "not_set"

    def test_it_writes_nothing(self, db_session, owner, keys, preflight):
        _everything(db_session, owner)
        keys.swap()
        before = _snapshot(db_session)

        preflight(db_session)

        assert _snapshot(db_session) == before and not db_session.dirty

    def test_during_a_rotation_it_counts_what_is_still_pending(
            self, db_session, owner, keys, preflight):
        _everything(db_session, owner)
        keys.swap()

        report = preflight(db_session)
        assert report["rotation_in_progress"] is True and report["pending"] == 8
        assert report["safe_to_rotate"] is False and report["safe_to_rotate_again"] is False

        crypto.rotate_all_secrets(db_session)
        assert preflight(db_session)["pending"] == 0

    def test_an_unreadable_value_is_a_problem_named_by_row_id(
            self, db_session, owner, keys, preflight):
        row = _webhook(db_session, owner)
        row.secret_encrypted = Fernet(Fernet.generate_key()).encrypt(b"lost").decode()
        db_session.add(row)
        db_session.commit()

        report = preflight(db_session)

        assert report["safe_to_rotate"] is False
        assert report["unreadable"] == [{"table": "webhook_targets",
                                         "column": "secret_encrypted", "row_id": str(row.id)}]
        assert row.secret_encrypted not in json.dumps(report)

    def test_it_returns_no_key_value_or_token(self, db_session, owner, keys, preflight,
                                              monkeypatch):
        from app.config import settings

        retired = Fernet.generate_key().decode()
        monkeypatch.setattr(settings, "LINK_TOKEN_KEYS_RETIRED", f"{retired},pasted-wrong")
        _everything(db_session, owner)
        old = os.environ["ENCRYPTION_KEY"]
        keys.swap()

        text = json.dumps(preflight(db_session))

        for secret in (old, os.environ["ENCRYPTION_KEY"], retired, "pasted-wrong", SECRET):
            assert secret not in text
        report = json.loads(text)
        assert report["keys"]["LINK_TOKEN_KEYS_RETIRED"] == {"usable": 1, "invalid": 1}
        assert any("LINK_TOKEN_KEYS_RETIRED" in problem for problem in report["problems"])

    def _sent_email(self, db, sequence, lead, token):
        from datetime import datetime, timezone

        message = m.Message(
            sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
            step_no=1, template="Step 1 brief", status=m.MessageStatus.SENT,
            sent_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
            body="Hello.", unsubscribe_token=token)
        db.add(message)
        db.commit()
        return message

    def test_a_delivered_unsubscribe_link_no_key_can_read_is_reported(
            self, db_session, keys, preflight, monkeypatch, email_sequence, verified_leads):
        """The state the start-up check cannot see: the old key was DELETED
        instead of moved to LINK_TOKEN_KEYS_RETIRED. The mail already sent
        is the evidence."""
        from app.config import settings
        from app.services import sequence_engine as engine

        old = os.environ["ENCRYPTION_KEY"]
        lead = verified_leads[0]
        message = self._sent_email(db_session, email_sequence, lead,
                                   engine.make_unsubscribe_token(lead.id, lead.email))
        keys.swap()
        assert preflight(db_session)["delivered_links"] == {
            "checked": 1, "unverifiable": 0, "sample_per_end": 50}

        keys.drop_old()                                   # deleted, not moved
        broken = preflight(db_session)
        assert broken["delivered_links"]["unverifiable"] == 1
        assert broken["safe_to_rotate"] is False
        assert any("LINK_TOKEN_KEYS_RETIRED" in problem for problem in broken["problems"])
        assert str(message.id) not in json.dumps(broken), "counts only"

        monkeypatch.setattr(settings, "LINK_TOKEN_KEYS_RETIRED", old)   # put back, retired
        mended = preflight(db_session)
        assert mended["delivered_links"]["unverifiable"] == 0
        assert mended["safe_to_rotate"] is True and mended["safe_to_rotate_again"] is True


# --------------------------------------------------------------------------
# The routes
# --------------------------------------------------------------------------

ROTATE = "/admin/rotate-encryption-key"
PREFLIGHT = "/admin/encryption-key/preflight"


def _audit_rows(db):
    db.expire_all()
    return db.query(m.SecurityAuditEvent).filter(
        m.SecurityAuditEvent.action.like("admin.encryption_key%")).all()


class TestTheRoutes:
    @pytest.fixture()
    def admin(self, db_session):
        user = m.User(email="admin.rotation@example.com", email_verified=True,
                      password_hash="x", is_admin=True)
        db_session.add(user)
        db_session.commit()
        return user

    @pytest.fixture()
    def as_admin(self, admin):
        from tests.conftest import auth_headers

        return auth_headers(admin)

    def test_a_dry_run_then_the_real_run(self, client, db_session, owner, keys, admin,
                                         as_admin):
        _everything(db_session, owner)
        keys.swap()
        before = _snapshot(db_session)

        dry = client.post(ROTATE, json={"dry_run": True}, headers=as_admin)

        assert dry.status_code == 200, dry.text
        assert dry.json()["dry_run"] is True and dry.json()["rotated"] == 8
        assert dry.json()["status"] == "ok"
        assert _snapshot(db_session) == before

        real = client.post(ROTATE, json={"dry_run": False}, headers=as_admin)

        assert real.status_code == 200, real.text
        body = real.json()
        assert body["rotated"] == 8 and body["failed"] == 0 and body["status"] == "ok"
        assert body["tables"] == dry.json()["tables"]
        keys.drop_old()
        db_session.expire_all()
        assert crypto.decrypt(db_session.query(m.CustomSmtpAccount).one()
                              .smtp_password_ciphertext) == SECRET

        again = client.post(ROTATE, headers=as_admin)       # no body: a real run
        assert again.status_code == 409                     # previous key now gone

    def test_a_second_run_rotates_nothing(self, client, db_session, owner, keys, as_admin):
        _everything(db_session, owner)
        keys.swap()
        assert client.post(ROTATE, headers=as_admin).json()["rotated"] == 8
        once = _snapshot(db_session)

        second = client.post(ROTATE, headers=as_admin)

        assert second.status_code == 200 and second.json()["rotated"] == 0
        assert _snapshot(db_session) == once

    def test_the_answer_says_what_to_do_next_by_variable_name(
            self, client, db_session, owner, keys, as_admin):
        _everything(db_session, owner)
        old = os.environ["ENCRYPTION_KEY"]
        keys.swap()

        body = client.post(ROTATE, headers=as_admin).json()

        steps = " ".join(body["next_steps"])
        assert steps.index("LINK_TOKEN_KEYS_RETIRED") < steps.index("clear ENCRYPTION_KEY_PREVIOUS")
        assert "Never delete" in steps and "worker" in steps
        assert old not in json.dumps(body) and os.environ["ENCRYPTION_KEY"] not in json.dumps(body)

    def test_with_an_unreadable_row_it_says_do_not_clear_the_old_key(
            self, client, db_session, owner, keys, as_admin):
        row = _webhook(db_session, owner)
        row.secret_encrypted = Fernet(Fernet.generate_key()).encrypt(b"lost").decode()
        db_session.add(row)
        db_session.commit()
        keys.swap()

        body = client.post(ROTATE, headers=as_admin).json()

        assert body["status"] == "incomplete" and body["failed"] == 1
        assert body["unreadable"] == [{"table": "webhook_targets",
                                       "column": "secret_encrypted", "row_id": str(row.id)}]
        assert "Do NOT clear ENCRYPTION_KEY_PREVIOUS" in body["next_steps"][0]

    @pytest.mark.parametrize("setup,code", [
        ("none", "rotation_no_previous_key"),
        ("same", "rotation_previous_key_is_current"),
        ("junk", "rotation_previous_key_invalid"),
    ])
    def test_it_refuses_with_no_usable_previous_key(self, client, db_session, owner, keys,
                                                    as_admin, monkeypatch, setup, code):
        db_session.add(_gmail(db_session, owner))
        db_session.commit()
        if setup == "same":
            monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", os.environ["ENCRYPTION_KEY"])
        elif setup == "junk":
            monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", "pasted-wrong")
        before = _snapshot(db_session)

        for payload in ({"dry_run": True}, {"dry_run": False}):
            response = client.post(ROTATE, json=payload, headers=as_admin)
            assert response.status_code == 409, response.text
            assert response.json()["detail"]["error"] == code
            assert "pasted-wrong" not in response.text
        assert _snapshot(db_session) == before
        assert _audit_rows(db_session) == []

    @pytest.mark.parametrize("method,url", [("post", ROTATE), ("get", PREFLIGHT)])
    def test_admin_only(self, client, anon_client, db_session, keys, test_user, method, url):
        from tests.conftest import auth_headers

        keys.swap()
        assert getattr(anon_client, method)(url).status_code == 401
        ordinary = getattr(client, method)(url, headers=auth_headers(test_user))
        assert ordinary.status_code == 403
        assert _audit_rows(db_session) == []

    @pytest.mark.parametrize("method,url", [("post", ROTATE), ("get", PREFLIGHT)])
    def test_an_api_key_is_refused_even_for_an_admin(self, client, db_session, keys, admin,
                                                     method, url):
        from app.services import api_keys

        _row, key = api_keys.create(db_session, admin.id, "zapier")
        db_session.commit()
        keys.swap()

        response = getattr(client, method)(url, headers={"Authorization": "",
                                                         "X-API-Key": key})

        assert response.status_code == 403
        assert "API keys" in response.json()["detail"]

    def test_both_are_rate_limited_per_administrator_inside_the_handler(
            self, client, db_session, keys, admin, as_admin, monkeypatch):
        import app.api.admin as routes

        calls = []
        monkeypatch.setattr(routes, "enforce_rate_limit",
                            lambda identity, scope, setting, window=3600:
                            calls.append((identity, scope, setting)))
        keys.swap()

        client.post(ROTATE, json={"dry_run": True}, headers=as_admin)
        client.get(PREFLIGHT, headers=as_admin)

        assert calls == [
            (f"user:{admin.id}", "admin_rotate_encryption_key", "RATE_LIMIT_AUTH"),
            (f"user:{admin.id}", "admin_key_preflight", "RATE_LIMIT_AUTH")]

    def test_the_limit_refuses_before_anything_is_rotated(
            self, client, db_session, owner, keys, as_admin, monkeypatch):
        from fastapi import HTTPException

        import app.api.admin as routes

        def over(identity, scope, setting, window=3600):
            raise HTTPException(status_code=429, detail={"error": "rate_limit_exceeded"})

        monkeypatch.setattr(routes, "enforce_rate_limit", over)
        _everything(db_session, owner)
        keys.swap()
        before = _snapshot(db_session)

        assert client.post(ROTATE, headers=as_admin).status_code == 429
        assert _snapshot(db_session) == before

    def test_an_admin_with_two_step_on_needs_their_own_code(
            self, client, db_session, owner, keys, admin, as_admin, monkeypatch):
        from app.services import two_step

        seen = []

        def step_up(db, user, method, code, *, action, request=None, **_):
            seen.append((user.id, method, code, action))
            if code != "123456":
                raise two_step.TwoStepError(two_step.REQUIRED, "Enter a current 2-step "
                                            "verification code to do this.", 403)
            return "totp"

        monkeypatch.setattr(two_step, "step_up", step_up)
        _everything(db_session, owner)
        keys.swap()
        before = _snapshot(db_session)

        bare = client.post(ROTATE, headers=as_admin)

        assert bare.status_code == 403
        assert bare.json()["detail"]["error"] == "two_step_required"
        assert _snapshot(db_session) == before and _audit_rows(db_session) == []

        ok = client.post(ROTATE, json={"two_step_code": "123456", "two_step_method": "totp"},
                         headers=as_admin)

        assert ok.status_code == 200 and ok.json()["rotated"] == 8
        assert seen == [(admin.id, None, None, "admin_rotate_encryption_key"),
                        (admin.id, "totp", "123456", "admin_rotate_encryption_key")]

    def test_the_real_step_up_is_what_the_route_calls(self):
        """The test above replaces it; this pins that the route reaches the
        service's own function and not a copy."""
        import inspect

        import app.api.admin as routes

        source = inspect.getsource(routes.rotate_encryption_key)
        assert "two_step.step_up(" in source and "require_admin" in source

    def test_an_admin_without_two_step_is_not_asked_for_a_code(
            self, client, db_session, owner, keys, as_admin):
        _everything(db_session, owner)
        keys.swap()

        assert client.post(ROTATE, headers=as_admin).status_code == 200

    def test_the_audit_row_has_counts_and_no_values(self, client, db_session, owner, keys,
                                                    admin, as_admin):
        _everything(db_session, owner)
        row = _webhook(db_session, owner)
        row.secret_encrypted = Fernet(Fernet.generate_key()).encrypt(b"lost").decode()
        db_session.add(row)
        db_session.commit()
        keys.swap()

        client.post(ROTATE, json={"dry_run": True}, headers=as_admin)
        client.post(ROTATE, headers=as_admin)

        rows = sorted(_audit_rows(db_session), key=lambda event: event.action)
        assert [event.action for event in rows] == [
            "admin.encryption_key_rotated", "admin.encryption_key_rotation_dry_run"]
        for event, dry_run in zip(rows, (False, True)):
            assert event.user_id == admin.id and event.target_type == "encryption_key"
            assert event.details_json == {"dry_run": dry_run, "rotated": 8, "failed": 1,
                                          "column_errors": 0, "columns": 8}
            assert str(row.id) not in json.dumps(event.details_json)

    def test_the_log_lines_have_counts_an_admin_id_and_no_address(
            self, client, db_session, owner, keys, admin, as_admin, caplog):
        import structlog

        _everything(db_session, owner)
        keys.swap()
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            client.post(ROTATE, headers=as_admin)

        ours = [e for e in events if str(e.get("event", "")).startswith(
            "admin.encryption_key_rotation")]
        assert [e["event"] for e in ours] == ["admin.encryption_key_rotation_started",
                                              "admin.encryption_key_rotation_completed"]
        assert all(e["admin_id"] == str(admin.id) for e in ours)
        assert ours[1]["rotated"] == 8 and ours[1]["failed"] == 0
        everything = " ".join([repr(e) for e in events]
                              + [r.getMessage() for r in caplog.records])
        assert admin.email not in everything and SECRET not in everything
        assert os.environ["ENCRYPTION_KEY"] not in everything
        assert os.environ["ENCRYPTION_KEY_PREVIOUS"] not in everything

    def test_the_preflight_route_reports_and_changes_nothing(
            self, client, db_session, owner, keys, as_admin):
        _everything(db_session, owner)
        before = _snapshot(db_session)

        response = client.get(PREFLIGHT, headers=as_admin)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["safe_to_rotate"] is True and body["problems"] == []
        assert sum(column["values"] for column in body["columns"].values()) == 8
        assert _snapshot(db_session) == before
        assert SECRET not in response.text and os.environ["ENCRYPTION_KEY"] not in response.text


class TestTheStartUpCheck:
    """app/core/production_guard.py: a rotation key that is SET must be usable.
    (That file's own sealed test pins the rest of the guard, unchanged.)"""

    @pytest.fixture()
    def production(self, monkeypatch):
        good = Fernet.generate_key().decode()
        for name, value in {
                "SECRET_KEY": "k" * 48, "ENCRYPTION_KEY": good,
                "CORS_ORIGINS": "https://app.example.com",
                "PUBLIC_BASE_URL": "https://api.example.com",
                "REDIS_URL": "rediss://cache.example.com:6379/0",
                "SENDER_IDENTITY": "Example Ltd, 1 Synthetic Way, Springfield, US",
                "EMAIL_PROVIDER": "resend", "RESEND_API_KEY": "not-a-real-key",
                "EMAIL_FROM": "noreply@example.com"}.items():
            monkeypatch.setenv(name, value)
        for name in ("ENCRYPTION_KEY_PREVIOUS", "LINK_TOKEN_KEY", "LINK_TOKEN_KEYS_RETIRED"):
            monkeypatch.delenv(name, raising=False)
        return good

    def _problems(self) -> str:
        from app.core import production_guard

        try:
            production_guard.validate_production_config("production")
        except production_guard.ProductionConfigError as exc:
            return str(exc)
        return ""

    def test_a_clean_configuration_starts(self, production, monkeypatch):
        assert self._problems() == ""
        monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", Fernet.generate_key().decode())
        monkeypatch.setenv("LINK_TOKEN_KEY", Fernet.generate_key().decode())
        monkeypatch.setenv("LINK_TOKEN_KEYS_RETIRED",
                           f"{Fernet.generate_key().decode()}, {Fernet.generate_key().decode()}")
        assert self._problems() == ""

    @pytest.mark.parametrize("name", ["ENCRYPTION_KEY_PREVIOUS", "LINK_TOKEN_KEY",
                                      "LINK_TOKEN_KEYS_RETIRED"])
    def test_a_mistyped_key_refuses_to_start_and_is_not_echoed(self, production,
                                                               monkeypatch, name):
        monkeypatch.setenv(name, "pasted-wrong-value")

        problems = self._problems()

        assert name in problems and "pasted-wrong-value" not in problems

    def test_previous_equal_to_current_refuses_to_start(self, production, monkeypatch):
        monkeypatch.setenv("ENCRYPTION_KEY_PREVIOUS", production)

        problems = self._problems()

        assert "same key as ENCRYPTION_KEY" in problems and production not in problems

    def test_one_bad_entry_among_good_ones_is_counted(self, production, monkeypatch):
        monkeypatch.setenv("LINK_TOKEN_KEYS_RETIRED",
                           f"{Fernet.generate_key().decode()},oops")

        assert "1 entry(ies) of 2" in self._problems()

    def test_outside_production_nothing_is_checked(self, monkeypatch):
        from app.core import production_guard

        monkeypatch.setenv("LINK_TOKEN_KEYS_RETIRED", "oops")
        production_guard.validate_production_config("development")
