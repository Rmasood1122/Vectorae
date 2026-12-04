"""Migration 0121 adds the postal-address columns to users and
client_workspaces and users.timezone exactly as the models declare them, all
nullable with no backfill, and the downgrade removes them again (the
technique of tests/test_autopilot_channel_mode_migration.py: replay this one
migration alone against the schema it upgrades)."""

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

MIGRATION = "0121_account_address_timezone.py"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDRESS = ("address_line1", "address_line2", "address_city", "address_region",
           "address_postal_code", "address_country")
ADDED = {"users": ADDRESS + ("timezone",), "client_workspaces": ADDRESS}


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


def _columns(engine, table):
    return {c["name"]: c for c in sa.inspect(engine).get_columns(table)}


@pytest.fixture()
def before(tmp_path):
    """Every table as the models declare it, but users and client_workspaces
    WITHOUT the columns 0121 adds, each holding one existing row."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    meta = sa.MetaData(naming_convention=Base.metadata.naming_convention)
    for table in Base.metadata.sorted_tables:
        table.to_metadata(meta)
    for name, columns in ADDED.items():
        table = meta.tables[name]
        for column in columns:
            table._columns.remove(table.c[column])
    meta.create_all(engine)
    user_id, client_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(sa.text("PRAGMA foreign_keys=OFF"))
        conn.execute(meta.tables["users"].insert().values(
            id=user_id, email="existing@leadpilot.dev", plan="free", theme_json={},
            is_admin=False, is_suspended=False))
        conn.execute(meta.tables["client_workspaces"].insert().values(
            id=client_id, workspace_id=uuid.uuid4(), name="Existing Client",
            slug="existing-client"))
    yield engine
    engine.dispose()


def test_the_revision_follows_0120():
    module = _load(MIGRATION)
    assert module.revision == "0121_account_address_timezone"
    assert module.down_revision == "0120_sequence_auto_enroll"


def test_upgrade_adds_the_columns_like_the_models_and_backfills_nothing(before):
    module = _load(MIGRATION)
    _run(before, module.upgrade)
    for name, columns in ADDED.items():
        live = _columns(before, name)
        model = Base.metadata.tables[name]
        for column in columns:
            assert column in live, f"{name}.{column} missing"
            assert live[column]["nullable"] is True
            assert live[column]["type"].length == model.c[column].type.length, column
        with before.connect() as conn:
            row = conn.execute(sa.text(
                f"SELECT {', '.join(columns)} FROM {name}")).one()
        assert all(value is None for value in row), "an existing row was backfilled"


def test_downgrade_removes_them_and_upgrade_runs_again(before):
    module = _load(MIGRATION)
    _run(before, module.upgrade)
    _run(before, module.downgrade)
    for name, columns in ADDED.items():
        live = _columns(before, name)
        assert not set(columns) & set(live), name
        with before.connect() as conn:
            assert conn.execute(sa.text(f"SELECT count(*) FROM {name}")).scalar() == 1
    _run(before, module.upgrade)
    for name, columns in ADDED.items():
        assert set(columns) <= set(_columns(before, name))
