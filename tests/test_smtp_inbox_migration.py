"""Migration 0117: the IMAP reading state on `custom_smtp_accounts`
(docs/features/smtp-inbox-reading.md).

The migration ships ALONE, one release ahead of the model columns: the worker
deploys beside the API and only the API runs `alembic upgrade`, and every send
SELECTs CustomSmtpAccount, so a model naming a column the database does not have
yet would fail every send until the migration landed. This file therefore pins
what the migration itself adds and drops, spelled out here rather than read from
the model."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m

ROOT = Path(__file__).resolve().parents[1]
TABLE = "custom_smtp_accounts"
#: name -> SQL type. Every one nullable: NULL means "never polled".
NEW_COLUMNS = {"imap_host": "VARCHAR(255)", "imap_port": "INTEGER",
               "imap_uidvalidity": "BIGINT", "imap_last_uid": "BIGINT",
               "last_poll_at": "DATETIME", "last_read_at": "DATETIME",
               "imap_last_error": "VARCHAR(200)"}


def _migration():
    spec = importlib.util.spec_from_file_location(
        "m0117", ROOT / "alembic" / "versions" / "0117_smtp_inbox_reading.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_migration_0117_adds_exactly_its_columns_nullable_and_downgrades(tmp_path):
    migration = _migration()
    assert migration.down_revision == "0116_merge_0115_heads"
    model = m.CustomSmtpAccount.__table__
    engine_ = sa.create_engine(f"sqlite:///{tmp_path / 'before.db'}")
    meta = sa.MetaData()
    sa.Table(TABLE, meta, *[sa.Column(c.name, c.type, nullable=c.nullable) for c in model.c
                            if c.name not in NEW_COLUMNS])       # the table as 0116 left it
    meta.create_all(engine_)
    before = {c["name"] for c in sa.inspect(engine_).get_columns(TABLE)}
    assert before and not before & set(NEW_COLUMNS)

    def columns(step):
        with engine_.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                step()
        return {c["name"]: (str(c["type"]), c["nullable"])
                for c in sa.inspect(engine_).get_columns(TABLE)}

    after = columns(migration.upgrade)
    assert set(after) == before | set(NEW_COLUMNS)
    for name, sql_type in NEW_COLUMNS.items():
        assert after[name] == (sql_type, True), name
    assert set(columns(migration.downgrade)) == before, "downgrade drops them and nothing else"


def test_the_model_declares_exactly_the_columns_migration_0117_added():
    """Arrived with the model columns, one PR after the migration: the model and
    the database must agree, or a send fails on a column that is not there."""
    model = m.CustomSmtpAccount.__table__
    assert set(NEW_COLUMNS) <= set(model.c.keys())
    dialect = sa.create_engine("sqlite://").dialect
    for name, sql_type in NEW_COLUMNS.items():
        column = model.c[name]
        assert (str(column.type.compile(dialect)), column.nullable) == (sql_type, True), name
