"""Migration 0115 adds autopilot_launches.channel_mode exactly as the model
declares it: every existing row reads "all" (how it already ran), and the
downgrade removes the column again (same technique as
tests/test_autopilot_launch_migration.py)."""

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

MIGRATION = "0115_autopilot_channel_mode.py"
TABLE = "autopilot_launches"
COLUMN = "channel_mode"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


@pytest.fixture()
def before(tmp_path):
    """Every table as the model declares it, but autopilot_launches WITHOUT
    channel_mode -- the schema 0115 upgrades -- holding one existing row."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    meta = sa.MetaData(naming_convention=Base.metadata.naming_convention)
    for table in Base.metadata.sorted_tables:
        table.to_metadata(meta)
    launches = meta.tables[TABLE]
    launches._columns.remove(launches.c[COLUMN])
    meta.create_all(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("PRAGMA foreign_keys=OFF"))
        conn.execute(launches.insert().values(
            id=uuid.uuid4(), strategy_id=uuid.uuid4(), enabled=True, state="launched",
            chain_attempts=0))
    yield engine
    engine.dispose()


def test_the_revision_is_the_head_of_a_linear_chain():
    """RENAMED from test_the_revision_follows_0114, and the parent changed.

    This migration was written on 0114_send_approval_pre_auth -- so were
    0115_linkedin_connection_email (#283) and 0115_business_record_title
    (#287), and all three merged. Three heads meant the API entrypoint's
    `alembic upgrade head` refused the chain and production crash-looped.
    The repair was to linearise rather than add a merge revision, because
    verify.yml runs `alembic downgrade -1` and that is an "Ambiguous walk"
    from a merge point (GAP-OPS-03, founder decision 2026-11-21).

    What this migration DOES is untouched; only its position moved. The
    property worth asserting is the one that broke: it sits on a single
    linear chain, which tests/test_crm_migration.py checks repo-wide.
    """
    module = _load(MIGRATION)
    assert module.revision == "0115_autopilot_channel_mode"
    assert module.down_revision == "0115_business_record_title"


def test_upgrade_adds_the_column_like_the_model_and_existing_rows_read_all(before, tmp_path):
    _run(before, _load(MIGRATION).upgrade)
    cols = {c["name"]: c for c in sa.inspect(before).get_columns(TABLE)}
    model = sa.create_engine(f"sqlite:///{tmp_path / 'model.db'}")
    Base.metadata.create_all(model)
    want = {c["name"]: c for c in sa.inspect(model).get_columns(TABLE)}[COLUMN]
    model.dispose()
    assert str(cols[COLUMN]["type"]) == str(want["type"]) == "VARCHAR(20)"
    assert cols[COLUMN]["nullable"] is False and want["nullable"] is False
    with before.connect() as conn:
        assert conn.execute(sa.text(f"SELECT {COLUMN} FROM {TABLE}")).scalars().all() == ["all"]


def test_downgrade_removes_the_column_and_keeps_the_row(before):
    module = _load(MIGRATION)
    _run(before, module.upgrade)
    _run(before, module.downgrade)
    cols = {c["name"] for c in sa.inspect(before).get_columns(TABLE)}
    assert COLUMN not in cols and "state" in cols
    with before.connect() as conn:
        assert conn.execute(sa.text(f"SELECT state FROM {TABLE}")).scalars().all() == [
            "launched"]
