"""Migration 0137 must create exactly the table the model declares, drop it on
downgrade, and sit at the tip of a linear chain (MEMORY M-67, M-68).

Replayed ALONE on a scratch SQLite database, the technique of
tests/test_call_sheet_migration.py. PostgreSQL was not run (R-G6).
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
MIGRATION = "0137_auto_dial_claims.py"
TABLE = "auto_dial_claims"
PARENTS = ("users", "leads", "calls")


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


def _shape(engine) -> dict | None:
    inspector = sa.inspect(engine)
    if not inspector.has_table(TABLE):
        return None
    return {
        "columns": {c["name"]: (str(c["type"]), bool(c["nullable"]))
                    for c in inspector.get_columns(TABLE)},
        "indexes": {(i["name"], tuple(i["column_names"]), bool(i["unique"]))
                    for i in inspector.get_indexes(TABLE)},
        "uniques": {(u["name"], tuple(u["column_names"]))
                    for u in inspector.get_unique_constraints(TABLE)},
        "fks": {(tuple(f["constrained_columns"]), f["referred_table"],
                 (f.get("options") or {}).get("ondelete"))
                for f in inspector.get_foreign_keys(TABLE)},
    }


def _bare_parents(engine) -> None:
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


def test_the_revision_follows_0136_on_a_linear_chain():
    module = _load()
    assert module.revision == "0137_auto_dial_claims"
    assert module.down_revision == "0136_user_cold_calling_allowed"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    assert len(script.get_heads()) == 1
    children = [r.revision for r in script.walk_revisions()
                if module.down_revision in (r.down_revision if isinstance(
                    r.down_revision, tuple) else (r.down_revision,))]
    assert children == [module.revision]


def test_the_activation_script_names_the_one_head():
    from scripts import activate_with_keys as act

    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == [act.TARGET_REVISION]


def test_upgrade_matches_the_model(tmp_path, scratch):
    _run(scratch, "upgrade")
    modelled = sa.create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    _bare_parents(modelled)
    Base.metadata.create_all(modelled, tables=[Base.metadata.tables[TABLE]])
    migrated, expected = _shape(scratch), _shape(modelled)
    modelled.dispose()
    assert migrated == expected
    assert migrated["fks"] == {(("owner_id",), "users", "CASCADE"),
                               (("lead_id",), "leads", "CASCADE"),
                               (("call_id",), "calls", "SET NULL")}
    assert ("uq_auto_dial_claims_lead", ("lead_id",)) in migrated["uniques"]


def test_the_table_cannot_hold_a_phone_an_address_or_a_name(scratch):
    _run(scratch, "upgrade")
    assert set(_shape(scratch)["columns"]) == {
        "id", "owner_id", "lead_id", "call_id", "status", "attempts", "reason",
        "claimed_at", "settled_at"}


def test_downgrade_drops_it_and_upgrade_works_again(scratch):
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert _shape(scratch) is None
    _run(scratch, "upgrade")
    assert _shape(scratch) is not None
