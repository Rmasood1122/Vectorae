"""Migration 0125 must add exactly the three columns the model declares,
drop them again on downgrade, and leave the chain with ONE head.

Replayed ALONE on a scratch SQLite database built from the model's own
`strategies` table minus the new columns, so the migration is measured
against the model rather than against a hand-written expectation.

Why the chain assertions are shaped this way: a test that asserts "0125 is
the TIP" fires on the next migration anyone adds (M-64), which is the trap
`tests/test_two_step_migration.py` was corrected for on 2026-12-06. What is
asserted here is the invariant R-C5 states and M-67/M-68 need -- exactly one
head, 0125 still IN the chain, and nothing else branching off 0124.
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
MIGRATION = "0125_strategy_auto_run_schedule.py"
NEW_COLUMNS = ("auto_run_local_time", "auto_run_timezone", "auto_run_last_fired_on")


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
    return {c["name"]: (str(c["type"]).upper(), bool(c["nullable"]))
            for c in sa.inspect(engine).get_columns("strategies")}


@pytest.fixture()
def scratch(tmp_path):
    """`strategies` as it stood BEFORE 0125.

    Built by creating the full model schema and then DROPPING the three new
    columns, rather than by copying the table into a bare MetaData: the table
    carries foreign keys (`products`, `client_workspaces`) that a detached
    copy cannot resolve, and rebuilding it by hand would be a second,
    drifting definition of the very thing under test.
    """
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        for name in NEW_COLUMNS:
            connection.execute(sa.text(f"ALTER TABLE strategies DROP COLUMN {name}"))
    yield engine
    engine.dispose()


def test_the_revision_follows_0124_and_the_chain_stays_linear():
    module = _load()
    assert module.revision == "0125_strategy_auto_run_schedule"
    assert module.down_revision == "0124_first_touch_race"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    # A second head makes `alembic upgrade head` refuse, and the API
    # entrypoint runs exactly that on boot -- which crash-looped production
    # once already (M-67).
    assert len(heads) == 1, f"expected exactly one head, got {heads}"
    revisions = {r.revision for r in script.walk_revisions()}
    assert module.revision in revisions, f"{module.revision} left the chain"
    children = [r.revision for r in script.walk_revisions()
                if module.down_revision in (r.down_revision if isinstance(
                    r.down_revision, tuple) else (r.down_revision,))]
    assert children == [module.revision], f"0124 has more than one child: {children}"


def test_upgrade_adds_exactly_the_three_columns_the_model_declares(scratch):
    before = _columns(scratch)
    assert not set(NEW_COLUMNS) & set(before), "fixture did not start from the pre-0125 shape"

    _run(scratch, "upgrade")
    after = _columns(scratch)

    assert set(after) - set(before) == set(NEW_COLUMNS), "0125 changed more than its columns"
    for name in NEW_COLUMNS:
        type_, nullable = after[name]
        # NULLABLE is the feature, not an oversight: NULL means OFF, so every
        # strategy that already exists keeps behaving exactly as it does.
        assert nullable is True, f"{name} must be nullable -- NULL is 'no schedule'"
    assert after["auto_run_local_time"][0] == "TIME"
    assert after["auto_run_last_fired_on"][0] == "DATE"
    assert after["auto_run_timezone"][0].startswith("VARCHAR")


def test_downgrade_removes_them_and_upgrade_works_again(scratch):
    before = _columns(scratch)
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert _columns(scratch) == before, "downgrade did not restore the earlier shape"
    _run(scratch, "upgrade")
    assert set(NEW_COLUMNS) <= set(_columns(scratch))
