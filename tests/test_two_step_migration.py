"""Migration 0123 must create exactly the five tables the models declare,
drop them again on downgrade, and sit at the tip of a linear chain.

Replayed ALONE on a scratch SQLite database: a `users` table from the model
metadata, then upgrade, compare, downgrade, upgrade.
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
MIGRATION = "0123_two_step_verification.py"
TABLES = ("two_step_settings", "two_step_recovery_codes", "two_step_codes",
          "two_step_challenges", "two_step_session_grants")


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
            "indexes": {(tuple(i["column_names"]), bool(i["unique"]))
                        for i in inspector.get_indexes(name)},
            "uniques": {tuple(u["column_names"])
                        for u in inspector.get_unique_constraints(name)},
            "fks": {(tuple(f["constrained_columns"]), f["referred_table"],
                     (f.get("options") or {}).get("ondelete"))
                    for f in inspector.get_foreign_keys(name)},
        }
    return out


@pytest.fixture()
def scratch(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    Base.metadata.create_all(engine, tables=[Base.metadata.tables["users"]])
    yield engine
    engine.dispose()


def test_the_revision_follows_0122_and_the_chain_stays_linear():
    """REQUIREMENT CHANGED 2026-12-06 (R-G2/M-62 both want this said out loud):
    this asserted `script.get_heads() == [module.revision]`, i.e. that 0123 is
    the TIP of the chain. 0123 stopped being the tip when
    0124_first_touch_race landed, so that assertion fires on every migration
    added after it -- M-64's pattern of a test naming a revision that later
    changes, and the same trip-wire `scripts/activate_with_keys.py`'s
    TARGET_REVISION is designed to make deliberate.

    What is asserted now is the invariant R-C5 actually states and M-67/M-68
    actually need -- exactly ONE head, 0123 still IN the chain, and nothing
    branching off 0122 -- not that 0123 is last. Same correction, with the same
    reasoning, that `tests/test_send_approval_pre_auth.py` already carries for
    0114: "0114 stopped being the head when 0115 landed, so what is asserted
    is that 0114 is still IN the chain and that nothing has branched."
    No coverage is lost: a second head and a fork both still fail here.
    """
    module = _load()
    assert module.revision == "0123_two_step_verification"
    assert module.down_revision == "0122_smtp_account_removal"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    assert len(heads) == 1, f"expected exactly one head, got {heads}"
    revisions = {r.revision for r in script.walk_revisions()}
    assert module.revision in revisions, f"{module.revision} left the chain"
    # Linear: nothing else claims 0122 as its parent (M-67, M-68).
    children = [r.revision for r in script.walk_revisions()
                if module.down_revision in (r.down_revision if isinstance(
                    r.down_revision, tuple) else (r.down_revision,))]
    assert children == [module.revision]


def test_upgrade_matches_the_models(tmp_path, scratch):
    _run(scratch, "upgrade")
    modelled = sa.create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    Base.metadata.create_all(
        modelled, tables=[Base.metadata.tables[n] for n in ("users", *TABLES)])
    migrated, expected = _shape(scratch), _shape(modelled)
    modelled.dispose()
    assert set(migrated) == set(TABLES)
    for name in TABLES:
        assert migrated[name] == expected[name], name
        assert migrated[name]["fks"] == {(("user_id",), "users", "CASCADE")}, name


def test_downgrade_drops_everything_and_upgrade_works_again(scratch):
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert _shape(scratch) == {}
    assert sa.inspect(scratch).has_table("users")
    _run(scratch, "upgrade")
    assert set(_shape(scratch)) == set(TABLES)
