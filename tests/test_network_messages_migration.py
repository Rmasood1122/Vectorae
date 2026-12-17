"""Migration 0070 creates the table the model declares, with every later
migration that touches it replayed on top (same technique as
tests/test_consent_migration.py; FOLLOW_UPS per MEMORY.md M-56)."""

from __future__ import annotations

import importlib.util
import os

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m  # noqa: F401
from app.db.base import Base

MIGRATION = "0070_linkedin_network_messages.py"
# Every later migration that touches TABLES, oldest first. Replaying 0070
# ALONE against the live model breaks the moment one is added -- M-56.
FOLLOW_UPS = ("0140_linkedin_msg_product_key.py",)
TABLES = ["linkedin_network_messages"]
_PREREQ = ["users", "products", "linkedin_connections"]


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
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    _build_prereqs(engine)
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            _load(MIGRATION).upgrade()
            for name in FOLLOW_UPS:
                _load(name).upgrade()
    yield sa.inspect(engine)
    engine.dispose()


def test_the_revision_follows_0069():
    module = _load(MIGRATION)
    assert module.revision == "0070_linkedin_network_messages"
    assert module.down_revision == "0069_user_full_name"


@pytest.mark.parametrize("table", TABLES)
def test_table_matches_the_model(from_models, from_migration, table):
    assert _describe(from_migration, table) == _describe(from_models, table)


def test_every_row_goes_when_the_account_goes(from_migration):
    """Erasure of an account must erase its network: user_id is CASCADE on all."""
    for table in TABLES:
        rules = {tuple(f["constrained_columns"]): f["options"].get("ondelete")
                 for f in from_migration.get_foreign_keys(table)}
        assert rules[("user_id",)] == "CASCADE"


def test_one_message_per_connection_PER_PRODUCT(from_migration):
    """Changed requirement (GAP-LI-12): the key spans product_id.

    This asserted ("connection_id", "user_id") until 0140. That key held one
    message per connection across EVERY product a user sells, and
    network_messages.draft matched it, so drafting about a second product
    returned the first product's row. The two-column key must now be GONE,
    or the defect is still reachable.
    """
    uniques = {tuple(sorted(u["column_names"]))
               for u in from_migration.get_unique_constraints("linkedin_network_messages")}
    assert ("connection_id", "product_id", "user_id") in uniques
    assert ("connection_id", "user_id") not in uniques


def test_connection_fk_cascades(from_migration):
    rules = {f["constrained_columns"][0]: f["options"].get("ondelete")
             for f in from_migration.get_foreign_keys("linkedin_network_messages")}
    assert rules["connection_id"] == "CASCADE"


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


def test_no_follow_up_migration_is_missing():
    """Guard the guard: a later migration that touches one of these tables and
    is not in FOLLOW_UPS makes test_table_matches_the_model compare a partial
    schema against the full model -- which is exactly how it broke when 0140
    was added. This fails instead, naming the file to add.

    The WHOLE file is scanned, not the body after ``def upgrade``: 0140 names
    the table in a module-level ``_TABLE`` constant, so a body-only scan (the
    shape tests/test_business_dataset_migration.py uses) misses it and the
    guard silently guards nothing. The cost is that a migration merely
    mentioning the table in a comment is reported too; adding it to FOLLOW_UPS
    is harmless, and a false report is cheaper than a missed one.
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    versions = os.path.join(root, "alembic", "versions")
    missing = []
    for name in sorted(os.listdir(versions)):
        if not name.endswith(".py") or name == MIGRATION or name in FOLLOW_UPS:
            continue
        with open(os.path.join(versions, name), encoding="utf-8") as fh:
            source = fh.read()
        if any(f'"{table}"' in source or f"'{table}'" in source for table in TABLES):
            missing.append(name)
    assert not missing, f"add to FOLLOW_UPS (oldest first): {missing}"
