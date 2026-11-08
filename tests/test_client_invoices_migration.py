"""Migration 0108 (Admin > Clients) must create exactly the client_invoices
table the model declares, and nothing else."""

from __future__ import annotations

import importlib.util
import os

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m  # noqa: F401
from app.db.base import Base

MIGRATION = "0108_client_invoices.py"
TABLE = "client_invoices"
_PREREQ = ["users", "workspaces", "client_workspaces"]


def _load(name):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        name[:-3], os.path.join(root, "alembic", "versions", name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_prereqs(engine):
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[t] for t in _PREREQ])


def _describe(inspector, table=TABLE):
    return {
        "columns": {c["name"]: {"type": str(c["type"]), "nullable": bool(c["nullable"])}
                    for c in inspector.get_columns(table)},
        "indexes": {i["name"]: list(i["column_names"])
                    for i in inspector.get_indexes(table)},
        "uniques": {u["name"]: sorted(u["column_names"])
                    for u in inspector.get_unique_constraints(table)},
        "fks": {(tuple(f["constrained_columns"]), f["referred_table"],
                 f["options"].get("ondelete"))
                for f in inspector.get_foreign_keys(table)},
    }


@pytest.fixture()
def from_models(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    Base.metadata.create_all(engine)
    yield sa.inspect(engine)
    engine.dispose()


@pytest.fixture()
def from_migration(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    _build_prereqs(engine)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            _load(MIGRATION).upgrade()
    yield sa.inspect(engine)
    engine.dispose()


def test_the_revision_follows_0107():
    module = _load(MIGRATION)
    assert module.revision == "0108_client_invoices"
    assert module.down_revision == "0107_bulk_import_ts_defaults"


def test_table_matches_the_model(from_models, from_migration):
    assert _describe(from_migration) == _describe(from_models)


def test_deleting_an_admin_keeps_the_invoice_history(from_migration):
    rules = {tuple(f["constrained_columns"]): f["options"].get("ondelete")
             for f in from_migration.get_foreign_keys(TABLE)}
    assert rules[("issued_by_user_id",)] == "SET NULL"
    assert rules[("paid_recorded_by_user_id",)] == "SET NULL"
    assert rules[("voided_by_user_id",)] == "SET NULL"
    assert rules[("client_workspace_id",)] == "CASCADE"


def test_money_is_integer_cents(from_migration):
    columns = {c["name"]: str(c["type"]).upper() for c in from_migration.get_columns(TABLE)}
    assert "INT" in columns["amount_cents"]


def test_a_new_invoice_starts_issued(from_migration):
    columns = {c["name"]: c for c in from_migration.get_columns(TABLE)}
    assert "issued" in str(columns["status"]["default"])


def test_downgrade_round_trips(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'rt.db'}")
    _build_prereqs(engine)
    module = _load(MIGRATION)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
            module.downgrade()
    inspector = sa.inspect(engine)
    assert TABLE not in inspector.get_table_names()
    assert "client_workspaces" in inspector.get_table_names()
    engine.dispose()
