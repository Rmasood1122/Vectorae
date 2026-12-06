"""Migration 0126 must create exactly the two tables the models declare, drop
them again on downgrade, and sit at the tip of a linear chain.

Replayed ALONE on a scratch SQLite database: `users` and `leads` (with the
tables `leads` points at) from the model metadata, then upgrade, compare,
downgrade, upgrade. Same technique as tests/test_two_step_migration.py.
"""

from __future__ import annotations

import importlib.util
import os

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.db import models as m  # noqa: F401
from app.db.base import Base

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION = "0126_call_sheet.py"
TABLES = ("call_sheet_runs", "call_sheet_items")
PARENTS = ("users", "leads")


def _load():
    spec = importlib.util.spec_from_file_location(
        MIGRATION[:-3], os.path.join(ROOT, "alembic", "versions", MIGRATION))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, direction: str) -> None:
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(_load(), direction)()


def _shape(engine) -> dict:
    inspector = sa.inspect(engine)
    out = {}
    for name in TABLES:
        if not inspector.has_table(name):
            continue
        out[name] = {
            "columns": {c["name"]: (str(c["type"]), bool(c["nullable"]))
                        for c in inspector.get_columns(name)},
            "indexes": {(i["name"], tuple(i["column_names"]), bool(i["unique"]))
                        for i in inspector.get_indexes(name)},
            "uniques": {(u["name"], tuple(u["column_names"]))
                        for u in inspector.get_unique_constraints(name)},
            "fks": {(tuple(f["constrained_columns"]), f["referred_table"],
                     (f.get("options") or {}).get("ondelete"))
                    for f in inspector.get_foreign_keys(name)},
        }
    return out


def _bare_parents(engine) -> None:
    """`users` and `leads` with their primary keys only: the migration's
    foreign keys need the tables to exist, not their columns."""
    meta = sa.MetaData()
    for name in PARENTS:
        sa.Table(name, meta, sa.Column("id", sa.Uuid(), primary_key=True))
    meta.create_all(engine)


@pytest.fixture()
def scratch(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    _bare_parents(engine)
    yield engine
    engine.dispose()


def test_the_revision_follows_0125_on_a_linear_chain():
    module = _load()
    assert module.revision == "0126_call_sheet"
    assert module.down_revision == "0125_strategy_auto_run_schedule"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    assert len(script.get_heads()) == 1
    # Linear: nothing else claims 0125 as its parent (M-67, M-68).
    children = [r.revision for r in script.walk_revisions()
                if module.down_revision in (r.down_revision if isinstance(
                    r.down_revision, tuple) else (r.down_revision,))]
    assert children == [module.revision]


def test_upgrade_matches_the_models(tmp_path, scratch):
    _run(scratch, "upgrade")
    modelled = sa.create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    _bare_parents(modelled)
    Base.metadata.create_all(modelled, tables=[Base.metadata.tables[n] for n in TABLES])
    migrated, expected = _shape(scratch), _shape(modelled)
    modelled.dispose()
    assert set(migrated) == set(TABLES)
    for name in TABLES:
        assert migrated[name] == expected[name], name
    assert migrated["call_sheet_runs"]["fks"] == {(("owner_id",), "users", "CASCADE")}
    assert migrated["call_sheet_items"]["fks"] == {
        (("owner_id",), "users", "CASCADE"), (("lead_id",), "leads", "CASCADE")}
    assert ("uq_call_sheet_runs_owner_date", ("owner_id", "run_date")) in \
        migrated["call_sheet_runs"]["uniques"]
    assert ("uq_call_sheet_items_owner_lead", ("owner_id", "lead_id")) in \
        migrated["call_sheet_items"]["uniques"]


def test_neither_table_can_hold_a_phone_an_address_or_a_name(scratch):
    _run(scratch, "upgrade")
    columns = {c for table in _shape(scratch).values() for c in table["columns"]}
    assert columns == {"id", "owner_id", "run_date", "status", "result_json", "created_at",
                       "finished_at", "lead_id", "first_sent_on", "phone_shown",
                       "phone_shown_on"}


def test_downgrade_drops_both_and_upgrade_works_again(scratch):
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert _shape(scratch) == {}
    inspector = sa.inspect(scratch)
    assert inspector.has_table("users") and inspector.has_table("leads")
    _run(scratch, "upgrade")
    assert set(_shape(scratch)) == set(TABLES)


def test_the_claim_is_one_run_per_owner_per_date(scratch):
    """The unique pair is the only lock the daily job has."""
    import uuid

    _run(scratch, "upgrade")
    owner = uuid.uuid4().hex
    insert = sa.text("INSERT INTO call_sheet_runs (id, owner_id, run_date, status) "
                     "VALUES (:id, :owner, :day, 'claimed')")
    with scratch.begin() as connection:
        connection.execute(sa.text("INSERT INTO users (id) VALUES (:id)"), {"id": owner})
        connection.execute(insert, {"id": uuid.uuid4().hex, "owner": owner,
                                    "day": "2026-12-07"})
    with pytest.raises(sa.exc.IntegrityError):
        with scratch.begin() as connection:
            connection.execute(insert, {"id": uuid.uuid4().hex, "owner": owner,
                                        "day": "2026-12-07"})
