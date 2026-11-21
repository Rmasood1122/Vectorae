"""Migration 0068 creates exactly the tables the models declare (create-only;
same technique as tests/test_consent_migration.py)."""

from __future__ import annotations

import importlib.util
import os

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m  # noqa: F401
from app.db.base import Base

MIGRATION = "0068_linkedin_network.py"
#: Later migrations that also shape these tables, oldest first. The MODEL is
#: the sum of the whole chain, so test_table_matches_the_model replays these
#: after 0068; test_no_email_column_in_0068 deliberately does not.
#: test_no_follow_up_migration_is_missing fails if one is left out.
FOLLOW_UPS = ["0115_linkedin_connection_email.py"]
TABLES = ["linkedin_imports", "linkedin_connections", "linkedin_connection_matches"]
_PREREQ = ["users", "products"]


def _load(name):
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        name[:-3], os.path.join(root, "alembic", "versions", name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_prereqs(engine):
    meta = sa.MetaData(naming_convention=Base.metadata.naming_convention)
    for table in Base.metadata.sorted_tables:
        table.to_metadata(meta)
    meta.create_all(engine, tables=[meta.tables[t] for t in _PREREQ])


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
    """0068 ALONE -- what that migration itself created."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    _build_prereqs(engine)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            _load(MIGRATION).upgrade()
    yield sa.inspect(engine)
    engine.dispose()


@pytest.fixture()
def from_chain(tmp_path):
    """0068 plus every later migration that touches these tables.

    The model comparison needs this one: 0115_linkedin_connection_email adds
    a column and an index, so 0068 alone stopped matching the model the day
    that landed -- which is how this suite went red on master.
    """
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'chain.db'}")
    _build_prereqs(engine)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            _load(MIGRATION).upgrade()
            for name in FOLLOW_UPS:
                _load(name).upgrade()
    yield sa.inspect(engine)
    engine.dispose()


def test_the_revision_follows_0067():
    module = _load(MIGRATION)
    assert module.revision == "0068_linkedin_network"
    assert module.down_revision == "0067_strategy_steps_per_phase"


@pytest.mark.parametrize("table", TABLES)
def test_table_matches_the_model(from_models, from_chain, table):
    """0068 plus its follow-ups == the model."""
    assert _describe(from_chain, table) == _describe(from_models, table)


def test_every_row_goes_when_the_account_goes(from_migration):
    """Erasure of an account must erase its network: user_id is CASCADE on all."""
    for table in TABLES:
        rules = {tuple(f["constrained_columns"]): f["options"].get("ondelete")
                 for f in from_migration.get_foreign_keys(table)}
        assert rules[("user_id",)] == "CASCADE"


def test_no_email_column_in_0068(from_migration):
    """0068 itself stored no email or phone for a connection.

    RENAMED from test_no_email_column_exists, which had become a FALSE
    ASSURANCE: it reads as a standing guarantee, but it only ever inspected
    0068, and 0115_linkedin_connection_email (#283) added
    `linkedin_connections.email`. The name is now scoped to what is actually
    checked. Whether storing that address is right is a privacy question
    about #283, raised for the founders (GAP-OPS-03 notes it) and not
    decided here.
    """
    cols = {c["name"] for c in from_migration.get_columns("linkedin_connections")}
    assert not {c for c in cols if "email" in c or "phone" in c}


def test_the_model_does_now_have_an_email_column(from_models):
    """The other half, stated outright so the rename above cannot be read as
    hiding it: the LIVE model stores a connection's email address."""
    cols = {c["name"] for c in from_models.get_columns("linkedin_connections")}
    assert "email" in cols


def test_no_follow_up_migration_is_missing():
    """Guard the guard: a later migration naming one of these tables and not
    listed in FOLLOW_UPS would make the model comparison check a partial
    schema -- which is exactly how this suite broke."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    versions = os.path.join(root, "alembic", "versions")
    missing = []
    for name in sorted(os.listdir(versions)):
        if not name.endswith(".py") or name == MIGRATION or name in FOLLOW_UPS:
            continue
        source = open(os.path.join(versions, name), encoding="utf-8").read()
        body = source.split("def upgrade")[-1]
        if any(f'"{table}"' in body or f"'{table}'" in body for table in TABLES):
            missing.append(name)
    assert not missing, f"add to FOLLOW_UPS (oldest first): {missing}"


def test_one_connection_per_person_per_account(from_migration):
    uniques = {tuple(sorted(u["column_names"]))
               for u in from_migration.get_unique_constraints("linkedin_connections")}
    assert ("dedupe_key", "user_id") in uniques


def test_downgrade_round_trips(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'rt.db'}")
    _build_prereqs(engine)
    module = _load(MIGRATION)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            module.upgrade()
            module.downgrade()
    assert not set(TABLES) & set(sa.inspect(engine).get_table_names())
    engine.dispose()
