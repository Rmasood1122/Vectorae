"""Migration 0111 (commissions) must create exactly the four tables the
models declare, and nothing else."""

from __future__ import annotations

import importlib.util
import os

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m  # noqa: F401
from app.db.base import Base

MIGRATION = "0111_commissions.py"
TABLES = ["commission_members", "commission_deals", "commission_client_payments",
          "commission_payouts"]
_PREREQ = ["users", "deals"]


def _load(name):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        name[:-3], os.path.join(root, "alembic", "versions", name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_prereqs(engine):
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[t] for t in _PREREQ])


def _describe(inspector, table):
    return {
        "columns": {c["name"]: {"type": str(c["type"]), "nullable": bool(c["nullable"])}
                    for c in inspector.get_columns(table)},
        "indexes": {i["name"]: list(i["column_names"]) for i in inspector.get_indexes(table)},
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


def test_the_revision_follows_0110():
    module = _load(MIGRATION)
    assert module.revision == "0111_commissions"
    assert module.down_revision == "0110_doctor_actions"


def test_the_chain_has_one_head_built_on_it_and_activation_targets_it():
    import re  # noqa: PLC0415

    from scripts.activate_with_keys import TARGET_REVISION  # noqa: PLC0415

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    versions = os.path.join(root, "alembic", "versions")
    revisions, parents = set(), set()
    for name in os.listdir(versions):
        if name.endswith(".py"):
            source = open(os.path.join(versions, name), encoding="utf-8").read()
            rev = re.search(r'^revision\s*=\s*"([^"]+)"', source, re.M)
            down = re.search(r'^down_revision\s*=\s*(\([^)]*\)|[^\n]+)', source, re.M)
            if rev:
                revisions.add(rev.group(1))
            if down:
                parents.update(re.findall(r'"([^"]+)"', down.group(1)))
    # Was "0111_commissions is the only head". 0111_add_qualifying_batch_stage
    # is now chained after it; keep the single-head check, that 0111_commissions
    # is in the chain, and that the activation script targets the head.
    heads = revisions - parents
    assert len(heads) == 1
    assert "0111_commissions" in parents
    assert {TARGET_REVISION} == heads


@pytest.mark.parametrize("table", TABLES)
def test_table_matches_the_model(from_models, from_migration, table):
    assert _describe(from_migration, table) == _describe(from_models, table)


def test_only_the_four_tables_are_added(from_migration):
    assert set(from_migration.get_table_names()) == set(_PREREQ) | set(TABLES)


def test_money_is_integer_cents(from_migration):
    for table in ("commission_client_payments", "commission_payouts"):
        columns = {c["name"]: str(c["type"]).upper() for c in from_migration.get_columns(table)}
        assert "INT" in columns["amount_cents"]


def test_removing_a_login_keeps_payout_history(from_migration):
    rules = {tuple(f["constrained_columns"]): f["options"].get("ondelete")
             for f in from_migration.get_foreign_keys("commission_payouts")}
    assert rules[("member_id",)] == "SET NULL"
    assert rules[("recorded_by_user_id",)] == "SET NULL"
    members = {tuple(f["constrained_columns"]): f["options"].get("ondelete")
               for f in from_migration.get_foreign_keys("commission_members")}
    assert members[("member_user_id",)] == "SET NULL"


def test_downgrade_round_trips(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'rt.db'}")
    _build_prereqs(engine)
    module = _load(MIGRATION)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
            module.downgrade()
    names = sa.inspect(engine).get_table_names()
    assert not set(TABLES) & set(names)
    assert "deals" in names
    engine.dispose()
