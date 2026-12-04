"""Migration 0122 makes custom_smtp_accounts match the model: the password
ciphertext becomes nullable and `removed_at` / `removed_by_user_id` appear.
No existing row is changed -- a mailbox that was already inactive keeps its
password and is NOT marked removed -- and the downgrade restores NOT NULL
without bringing a credential back.

Replayed ALONE against a scratch SQLite file (the technique of
tests/test_autopilot_channel_mode_migration.py): `alembic heads` cannot be
trusted while several migrations are being written at once, and what is under
test is this file. Spec: docs/features/inactive-mailboxes.md.
"""

from __future__ import annotations

import importlib.util
import os
import uuid

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m  # noqa: F401
from app.db.base import Base

MIGRATION = "0122_smtp_account_removal.py"
TABLE = "custom_smtp_accounts"
NEW_COLUMNS = ("removed_at", "removed_by_user_id")
PASSWORD_COLUMN = "smtp_password_ciphertext"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTIVE_ID, INACTIVE_ID = uuid.uuid4(), uuid.uuid4()


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name[:-3], os.path.join(ROOT, "alembic", "versions", name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, fn):
    with engine.begin() as connection, Operations.context(
            MigrationContext.configure(connection)):
        fn()


def _columns(engine):
    return {c["name"]: c for c in sa.inspect(engine).get_columns(TABLE)}


def _rows(engine):
    with engine.connect() as conn:
        return {row["email_address"]: dict(row) for row in conn.execute(sa.text(
            f"SELECT * FROM {TABLE}")).mappings()}


@pytest.fixture()
def before(tmp_path):
    """Every table as the model declares it, but custom_smtp_accounts as it
    was BEFORE 0122 -- no removal columns, password NOT NULL -- holding one
    active mailbox and one that is already inactive."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    meta = sa.MetaData(naming_convention=Base.metadata.naming_convention)
    for table in Base.metadata.sorted_tables:
        table.to_metadata(meta)
    accounts = meta.tables[TABLE]
    for name in NEW_COLUMNS:
        column = accounts.c[name]
        for constraint in [c for c in accounts.constraints
                           if isinstance(c, sa.ForeignKeyConstraint)
                           and column in list(c.columns)]:
            accounts.constraints.discard(constraint)
        accounts._columns.remove(column)
    accounts.c[PASSWORD_COLUMN].nullable = False
    meta.create_all(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("PRAGMA foreign_keys=OFF"))
        for account_id, address, active in ((ACTIVE_ID, "on@example.com", True),
                                            (INACTIVE_ID, "off@example.com", False)):
            conn.execute(accounts.insert().values(
                id=account_id, user_id=uuid.uuid4(), email_address=address,
                smtp_host="smtp.example.com", smtp_port=587, smtp_username=address,
                smtp_password_ciphertext="stored-ciphertext", use_tls=True,
                daily_limit=25, is_active=active))
    yield engine
    engine.dispose()


def test_the_revision_follows_0121():
    module = _load(MIGRATION)
    assert module.revision == "0122_smtp_account_removal"
    assert module.down_revision == "0121_account_address_timezone"


def test_the_fixture_is_the_schema_before_the_migration(before):
    cols = _columns(before)
    assert not set(NEW_COLUMNS) & set(cols)
    assert cols[PASSWORD_COLUMN]["nullable"] is False


def test_upgrade_matches_the_model(before, tmp_path):
    _run(before, _load(MIGRATION).upgrade)

    model = sa.create_engine(f"sqlite:///{tmp_path / 'model.db'}")
    Base.metadata.create_all(model)
    want = {c["name"]: c for c in sa.inspect(model).get_columns(TABLE)}
    want_fks = {(tuple(fk["constrained_columns"]), fk["referred_table"],
                 fk["options"].get("ondelete"))
                for fk in sa.inspect(model).get_foreign_keys(TABLE)}
    model.dispose()

    got = _columns(before)
    assert set(got) == set(want)
    for name in (*NEW_COLUMNS, PASSWORD_COLUMN):
        assert str(got[name]["type"]) == str(want[name]["type"]), name
        assert got[name]["nullable"] is True and want[name]["nullable"] is True, name
    got_fks = {(tuple(fk["constrained_columns"]), fk["referred_table"],
                fk["options"].get("ondelete"))
               for fk in sa.inspect(before).get_foreign_keys(TABLE)}
    assert got_fks == want_fks
    assert (("removed_by_user_id",), "users", "SET NULL") in got_fks


def test_upgrade_changes_no_row_and_marks_no_inactive_mailbox_removed(before):
    """Rows already inactive at deploy: nothing says whether one was removed,
    paused or rejected, so none is touched."""
    _run(before, _load(MIGRATION).upgrade)
    rows = _rows(before)
    assert set(rows) == {"on@example.com", "off@example.com"}
    for row in rows.values():
        assert row[PASSWORD_COLUMN] == "stored-ciphertext"
        assert row["removed_at"] is None and row["removed_by_user_id"] is None
    assert bool(rows["off@example.com"]["is_active"]) is False


def test_a_removed_mailbox_can_hold_no_password_after_the_upgrade(before):
    _run(before, _load(MIGRATION).upgrade)
    with before.begin() as conn:
        conn.execute(sa.text(
            f"UPDATE {TABLE} SET {PASSWORD_COLUMN} = NULL, "
            "removed_at = '2026-12-03 09:00:00' WHERE email_address = 'off@example.com'"))
    assert _rows(before)["off@example.com"][PASSWORD_COLUMN] is None


def test_downgrade_restores_not_null_and_never_brings_a_credential_back(before):
    module = _load(MIGRATION)
    _run(before, module.upgrade)
    with before.begin() as conn:
        conn.execute(sa.text(
            f"UPDATE {TABLE} SET {PASSWORD_COLUMN} = NULL, "
            "removed_at = '2026-12-03 09:00:00' WHERE email_address = 'off@example.com'"))

    _run(before, module.downgrade)

    cols = _columns(before)
    assert not set(NEW_COLUMNS) & set(cols)
    assert cols[PASSWORD_COLUMN]["nullable"] is False
    rows = _rows(before)
    assert rows["on@example.com"][PASSWORD_COLUMN] == "stored-ciphertext"
    assert rows["off@example.com"][PASSWORD_COLUMN] == "", (
        "an erased password comes back as an empty string, which decrypts to nothing")


def test_upgrade_downgrade_upgrade_round_trips(before):
    module = _load(MIGRATION)
    _run(before, module.upgrade)
    _run(before, module.downgrade)
    _run(before, module.upgrade)
    cols = _columns(before)
    assert set(NEW_COLUMNS) <= set(cols) and cols[PASSWORD_COLUMN]["nullable"] is True
    assert len(_rows(before)) == 2


def test_an_empty_stored_password_is_unusable_not_a_login():
    """What the downgrade writes must fail closed in the channel."""
    from app.services.smtp_channel import SmtpChannel

    account = m.CustomSmtpAccount(
        id=uuid.uuid4(), user_id=uuid.uuid4(), email_address="off@example.com",
        smtp_host="smtp.example.com", smtp_port=587, smtp_username="off@example.com",
        smtp_password_ciphertext="", use_tls=True, daily_limit=25, is_active=False)
    assert SmtpChannel(account).health_check() is False
