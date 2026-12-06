"""Migration 0048 (Feature 5) must produce exactly the schema the models
declare: the new reengagement_attempts table, four strategies columns and
messages.origin. Same technique as tests/test_workspaces_migration.py -- the
columns 0048 ADDS are removed from the prerequisite tables, so the migration
has real work to do rather than comparing a table to itself."""

from __future__ import annotations

import importlib.util
import os

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m  # noqa: F401
from app.db.base import Base

MIGRATION = "0048_reengagement.py"
TABLE = "reengagement_attempts"
ADDED = {
    "strategies": ["reengagement_enabled", "reengagement_delay_days",
                   "reengagement_daily_cap", "reengagement_weekly_cap"],
    "messages": ["origin"],
}
#: Indexes that DEPEND on a column 0048 adds but are created by a LATER
#: migration, so 0048 cannot be expected to produce them.
#:
#: The prerequisite tables are built from the live model with 0048's columns
#: removed, and an index needing a removed column cannot be created then. The
#: helper below already drops an index whose KEY COLUMNS include one; it could
#: not see one that names a removed column only in its partial-index
#: PREDICATE, so `messages` failed to build at all with
#: `no such column: origin`. Such an index is dropped for the build and left
#: out of the comparison, because 0048 neither adds nor should add it.
#:
#: Same shape as M-56: a replay of one migration against the live model has to
#: name what later migrations did, or the next one to touch these tables
#: breaks it. ADD TO THIS SET, with the migration and the test that does cover
#: the index, when a later migration adds another one.
_LATER_INDEXES = {
    # 0124_first_touch_race, predicate "... AND origin IS NULL AND ...".
    # Covered by tests/test_first_touch_race.py.
    "uq_messages_live_first_touch": "0124_first_touch_race",
}


def _index_needs(index, columns: list[str]) -> bool:
    """Whether `index` cannot exist while `columns` are absent -- as a key
    column OR inside a partial-index predicate (sqlite_where / postgresql_where)."""
    if any(c.name in columns for c in index.columns):
        return True
    predicates = " ".join(
        str(options.get("where", ""))
        for options in index.dialect_options.values()
    )
    return any(name in predicates for name in columns)
# `workspaces` and `client_workspaces` are prerequisites because
# `strategies` gained a foreign key to the latter in migration 0063
# (Part 1 Feature 11). Without them the pre-migration `strategies`
# table references a table that does not exist, which SQLite refuses.
_PREREQ = ["users", "products", "workspaces", "client_workspaces", "strategies", "lead_batches", "leads", "whatsapp_templates",
           "linkedin_accounts", "sequences", "sequence_enrollments", "messages"]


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
    for table_name, cols in ADDED.items():
        table = meta.tables[table_name]
        for index in list(table.indexes):
            if _index_needs(index, cols):
                table.indexes.discard(index)
        for name in cols:
            table._columns.remove(table.c[name])
    wanted = [t for t in _PREREQ if t in meta.tables]
    # Pull in anything the prerequisites point at, so their FKs resolve.
    needed = set(wanted)
    changed = True
    while changed:
        changed = False
        for name in list(needed):
            for fk in meta.tables[name].foreign_keys:
                target = fk.column.table.name
                if target not in needed:
                    needed.add(target)
                    changed = True
    meta.create_all(engine, tables=[t for t in meta.sorted_tables if t.name in needed])


def _describe(inspector, table):
    return {
        "columns": {c["name"]: {"type": str(c["type"]), "nullable": bool(c["nullable"])}
                    for c in inspector.get_columns(table)},
        "indexes": {i["name"]: {"columns": list(i["column_names"]), "unique": bool(i["unique"])}
                    for i in inspector.get_indexes(table)},
        "uniques": {u["name"]: sorted(u["column_names"])
                    for u in inspector.get_unique_constraints(table)},
        "fks": {(tuple(f["constrained_columns"]), f["referred_table"])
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


def test_the_revision_follows_0047():
    module = _load(MIGRATION)
    assert module.revision == "0048_reengagement"
    assert module.down_revision == "0047_sequence_reviews"


def test_new_table_matches_the_model(from_models, from_migration):
    assert _describe(from_migration, TABLE) == _describe(from_models, TABLE)


@pytest.mark.parametrize("table", sorted(ADDED))
def test_added_columns_and_indexes_match(from_models, from_migration, table):
    migrated, modelled = _describe(from_migration, table), _describe(from_models, table)
    assert migrated["columns"] == modelled["columns"]
    # An index a LATER migration creates is out of scope: 0048 is not
    # responsible for it, and the prerequisite build cannot even hold it when
    # its predicate names a column 0048 adds. Each one is named in
    # _LATER_INDEXES with the test that does cover it.
    modelled_indexes = {name: spec for name, spec in modelled["indexes"].items()
                        if name not in _LATER_INDEXES}
    migrated_indexes = {name: spec for name, spec in migrated["indexes"].items()
                        if name not in _LATER_INDEXES}
    assert migrated_indexes == modelled_indexes


def test_no_later_index_is_silently_unaccounted_for(from_migration):
    """`_LATER_INDEXES` is an exclusion list, so it must not quietly outlive
    the index it excuses, nor hide an index 0048 should have made.

    Every `messages` index that depends on a column 0048 adds must EITHER be
    created by 0048 (`ix_messages_origin` is) or be named in `_LATER_INDEXES`
    with the migration that creates it. Without this, the next partial index
    whose predicate names `origin` would be silently skipped rather than
    considered, and a stale excuse would survive the index it excuses."""
    on_the_model = {i.name for i in m.Message.__table__.indexes}
    for name, migration in _LATER_INDEXES.items():
        assert name in on_the_model, f"{name} is excused here but gone from the model"
        assert name not in from_migration.get_indexes("messages"), (
            f"{name} IS produced by 0048 -- it does not belong in _LATER_INDEXES")

    made_by_0048 = {i["name"] for i in from_migration.get_indexes("messages")}
    for index in m.Message.__table__.indexes:
        if not _index_needs(index, ADDED["messages"]):
            continue
        assert index.name in made_by_0048 or index.name in _LATER_INDEXES, (
            f"{index.name} depends on a column 0048 adds but 0048 does not create it "
            f"and it is not listed in _LATER_INDEXES -- add it there with its migration")


def test_added_strategy_columns_carry_server_defaults(from_migration):
    """An ALTER adding a NOT NULL column to a table that already has rows needs
    a server default, and that default is what every existing campaign gets --
    so it must exist, and the toggle's must be off."""
    columns = {c["name"]: c for c in from_migration.get_columns("strategies")}
    for name in ADDED["strategies"]:
        assert columns[name]["default"] is not None, f"{name} has no server default"
    assert str(columns["reengagement_enabled"]["default"]).strip("'\"").lower() in {"0", "false"}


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
    assert "origin" not in {c["name"] for c in inspector.get_columns("messages")}
    assert "reengagement_enabled" not in {c["name"] for c in inspector.get_columns("strategies")}
    engine.dispose()
