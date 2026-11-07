"""Migration 0107: 0104 created bulk_imports / bulk_import_rows timestamps
NOT NULL with no default, but the ORM relies on the database default, so
every insert failed. After 0107 an insert that omits them must succeed."""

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


def _load(name):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        name[:-3], os.path.join(root, "alembic", "versions", name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, name, fn="upgrade"):
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(_load(name), fn)()


@pytest.fixture()
def as_0104(tmp_path):
    """The schema 0104 leaves: built by 0104 itself on top of its parents."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    Base.metadata.create_all(engine, tables=[
        t for t in Base.metadata.sorted_tables
        if t.name not in ("bulk_imports", "bulk_import_rows")])
    _run(engine, "0104_bulk_import.py")
    return engine


def _insert(engine):
    with engine.begin() as c:
        c.execute(sa.text("INSERT INTO users (id, email, plan, theme_json, is_admin, is_suspended, "
                          "email_verified, identity_required, phone_verified, created_at, updated_at) "
                          "VALUES (:u, 'a@x.com', 'free', '{}', 0, 0, 1, 0, 0, "
                          "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"), {"u": uuid.uuid4().hex})
        uid = c.execute(sa.text("SELECT id FROM users")).scalar()
        c.execute(sa.text("INSERT INTO bulk_imports (id, user_id, filename) VALUES (:i, :u, 'f.csv')"),
                  {"i": uuid.uuid4().hex, "u": uid})


def test_before_0107_an_insert_without_timestamps_fails(as_0104):
    with pytest.raises(sa.exc.IntegrityError):
        _insert(as_0104)


def test_after_0107_the_database_fills_the_timestamps(as_0104):
    _run(as_0104, "0107_bulk_import_ts_defaults.py")
    _insert(as_0104)
    with as_0104.connect() as c:
        row = c.execute(sa.text("SELECT created_at, updated_at FROM bulk_imports")).one()
    assert row.created_at is not None and row.updated_at is not None


def test_downgrade_removes_the_defaults(as_0104):
    _run(as_0104, "0107_bulk_import_ts_defaults.py")
    _run(as_0104, "0107_bulk_import_ts_defaults.py", "downgrade")
    cols = {c["name"]: c for c in sa.inspect(as_0104).get_columns("bulk_imports")}
    assert cols["created_at"]["default"] is None
