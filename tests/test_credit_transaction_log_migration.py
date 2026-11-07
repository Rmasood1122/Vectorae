"""Migration 0106 must create credit_transaction_log exactly as the model
declares it. The table had a model and GDPR export/erasure code but no
migration, so every data-subject export and erasure failed on PostgreSQL.

Copy-based technique (tests/test_onboarding_email_migration.py): create
`users` from the model metadata, run 0106, compare against the model.
"""

from __future__ import annotations

import importlib.util
import os

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m  # noqa: F401
from app.db.base import Base

TABLE = "credit_transaction_log"


def _load():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "m0106", os.path.join(root, "alembic", "versions", "0106_credit_transaction_log.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, fn="upgrade"):
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(_load(), fn)()


@pytest.fixture()
def engine(tmp_path):
    eng = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    Base.metadata.tables["users"].create(eng)
    assert not sa.inspect(eng).has_table(TABLE)
    return eng


def _shape(insp):
    cols = {c["name"]: (type(c["type"]).__name__, bool(c["nullable"]))
            for c in insp.get_columns(TABLE)}
    idx = {i["name"]: tuple(i["column_names"]) for i in insp.get_indexes(TABLE)}
    fks = [(fk["name"], tuple(fk["constrained_columns"]), fk["referred_table"],
            (fk.get("options") or {}).get("ondelete"))
           for fk in insp.get_foreign_keys(TABLE)]
    return cols, idx, fks


def test_upgrade_matches_the_model(engine, tmp_path):
    _run(engine)
    model = sa.create_engine(f"sqlite:///{tmp_path / 'model.db'}")
    Base.metadata.tables["users"].create(model)
    Base.metadata.tables[TABLE].create(model)
    assert _shape(sa.inspect(engine)) == _shape(sa.inspect(model))


def test_user_delete_cascades(engine):
    _run(engine)
    fks = sa.inspect(engine).get_foreign_keys(TABLE)
    assert [(fk["referred_table"], fk["options"].get("ondelete")) for fk in fks] == [("users", "CASCADE")]


def test_upgrade_is_a_noop_when_the_table_exists(engine):
    Base.metadata.tables[TABLE].create(engine)
    _run(engine)  # must not raise


def test_downgrade_drops_it(engine):
    _run(engine)
    _run(engine, "downgrade")
    assert not sa.inspect(engine).has_table(TABLE)
