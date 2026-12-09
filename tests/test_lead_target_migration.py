"""Migration 0127 must add exactly the one column the model declares, drop it
again on downgrade, and leave the chain with ONE head.

Replayed ALONE on a scratch SQLite database built from the model's own
`strategies` table minus the new column, so the migration is measured against
the model rather than a hand-written expectation (the shape of
tests/test_auto_run_schedule_migration.py).

The chain assertions do not claim 0127 is the TIP: that fires on the next
migration anyone adds (M-64). What is asserted is R-C5's invariant -- exactly
one head, 0127 still in the chain, and its parent with no other child (M-67).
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
MIGRATION = "0127_strategy_lead_target.py"
COLUMN = "monthly_lead_target"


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


def _columns(engine) -> dict:
    return {c["name"]: (str(c["type"]).upper(), bool(c["nullable"]), c.get("default"))
            for c in sa.inspect(engine).get_columns("strategies")}


@pytest.fixture()
def scratch(tmp_path):
    """`strategies` as it stood BEFORE 0127: the full model schema with the
    new column dropped, and one row in it."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(sa.text(f"ALTER TABLE strategies DROP COLUMN {COLUMN}"))
    yield engine
    engine.dispose()


def test_the_revision_follows_0126_and_the_chain_stays_linear():
    module = _load()
    assert module.revision == "0127_strategy_lead_target"
    assert module.down_revision == "0126_call_sheet"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    assert len(heads) == 1, f"expected exactly one head, got {heads}"
    revisions = {r.revision for r in script.walk_revisions()}
    assert module.revision in revisions, f"{module.revision} left the chain"
    children = [r.revision for r in script.walk_revisions()
                if module.down_revision in (r.down_revision if isinstance(
                    r.down_revision, tuple) else (r.down_revision,))]
    assert children == [module.revision], f"0126 has more than one child: {children}"


def test_upgrade_adds_exactly_the_one_column_the_model_declares(scratch):
    before = _columns(scratch)
    assert COLUMN not in before, "fixture did not start from the pre-0127 shape"

    _run(scratch, "upgrade")
    after = _columns(scratch)

    assert set(after) - set(before) == {COLUMN}, "0127 changed more than its column"
    type_, nullable, default = after[COLUMN]
    assert type_ == "INTEGER"
    # NULL is "no target", which is every strategy that exists: no default and
    # no backfill, so nothing paces until an owner sets a number.
    assert nullable is True
    assert default is None
    assert str(m.Strategy.__table__.c[COLUMN].type).upper() == "INTEGER"
    assert m.Strategy.__table__.c[COLUMN].nullable is True


def test_downgrade_removes_it_and_upgrade_works_again(scratch):
    before = _columns(scratch)
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert _columns(scratch) == before, "downgrade did not restore the earlier shape"
    _run(scratch, "upgrade")
    assert COLUMN in _columns(scratch)
