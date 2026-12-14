"""Migration 0133 and `pipeline_runs`: one row per Run Pipeline, written
before any stage does work (docs/features/run-pipeline-v2-orchestrator.md).

P0.2 of docs/program/run-pipeline-v2/STEPS.yaml. The row exists so that a run
has an ID later phases can reference; it is committed BEFORE the first stage,
so a worker killed mid-run (M-38: it has been killed for memory) still leaves
a record that the run started.

Replayed ALONE on a scratch SQLite database, the technique of
tests/test_call_sheet_migration.py: the parent tables' primary keys from bare
metadata, then upgrade, compare against the model, downgrade, upgrade again.

Offline: SQLite, no network, every timestamp the assertions compare is pinned
(M-69 -- a relative deadline measured against a DB-supplied clock passes today
and fails next week).
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi import HTTPException

from app.db import models as m
from app.db.base import Base
from app.services import account_erasure as ae
from app.services import account_export as ax
from app.services import auth as auth_svc
from app.services.pipeline_stages import record

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION = "0133_pipeline_run_record.py"
TABLE = "pipeline_runs"
PARENTS = ("users", "strategies")
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)


def _stored(moment: datetime) -> datetime:
    """The same instant as SQLite gives it back: the offline suite's DATETIME
    keeps no offset, so a pinned UTC timestamp reads naive on the way out."""
    return moment.replace(tzinfo=None)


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
    if not inspector.has_table(TABLE):
        return {}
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


# --------------------------------------------------------------------------
# The migration
# --------------------------------------------------------------------------

def test_upgrade_matches_the_model(tmp_path, scratch):
    _run(scratch, "upgrade")
    modelled = sa.create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    _bare_parents(modelled)
    Base.metadata.create_all(modelled, tables=[Base.metadata.tables[TABLE]])
    migrated, expected = _shape(scratch), _shape(modelled)
    modelled.dispose()
    assert migrated == expected
    assert migrated["fks"] == {(("strategy_id",), "strategies", "CASCADE"),
                               (("started_by_user_id",), "users", "SET NULL")}


def test_downgrade_drops_it_and_upgrade_works_again(scratch):
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert _shape(scratch) == {}
    inspector = sa.inspect(scratch)
    assert all(inspector.has_table(name) for name in PARENTS)
    _run(scratch, "upgrade")
    assert _shape(scratch) != {}


def test_the_revision_chain_stays_linear():
    """R-C5 / M-67 / M-68: one head, and nothing else claims this parent.

    Two heads crash-loop the production API, which runs `alembic upgrade head`
    on boot, and a merge revision cannot be used here at all (verify.yml runs
    `alembic downgrade -1`, an Ambiguous walk from a merge point). Checked
    through alembic's own script directory, never a regex over filenames
    (M-25: two files already share a `0111_` prefix).
    """
    module = _load()
    assert module.revision == "0133_pipeline_run_record"
    assert module.down_revision == "0132_member_seq_permission"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    assert len(script.get_heads()) == 1
    for revision in script.walk_revisions():
        parents = (revision.down_revision if isinstance(revision.down_revision, tuple)
                   else (revision.down_revision,))
        assert len(parents) == 1, f"{revision.revision} is a merge revision"
    children = [r.revision for r in script.walk_revisions()
                if r.down_revision == module.down_revision]
    assert children == [module.revision]


# --------------------------------------------------------------------------
# The record itself
# --------------------------------------------------------------------------

def _account(db, email):
    user = m.User(email=email, email_verified=True,
                  password_hash=auth_svc.hash_password("Run-pipeline-1!"))
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name="P", description="d", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.commit()
    return user, strategy


@pytest.fixture()
def two(db_session):
    return _account(db_session, "owner@o.example"), _account(db_session, "other@o.example")


def test_one_row_is_written_before_any_step_and_is_owner_scoped(db_session, two):
    (user, strategy), (other, other_strategy) = two
    run = record.start(db_session, strategy.id, user, trigger=record.TRIGGER_MANUAL, now=NOW)

    # Committed before any stage runs: a fresh session sees it (M-110 -- a run
    # that mails and then records what it did leaves no record when the worker
    # is killed between the two).
    db_session.expire_all()
    stored = db_session.get(m.PipelineRun, run.id)
    assert stored is not None
    assert stored.strategy_id == strategy.id
    assert stored.started_by_user_id == user.id
    assert stored.status == record.RUNNING
    assert stored.trigger_source == record.TRIGGER_MANUAL
    assert stored.started_at == _stored(NOW) and stored.finished_at is None

    # R-C4: another account's strategy answers 404, not another account's run.
    with pytest.raises(HTTPException) as refused:
        record.start(db_session, other_strategy.id, user, trigger=record.TRIGGER_MANUAL)
    assert refused.value.status_code == 404
    with pytest.raises(HTTPException) as missing:
        record.start(db_session, uuid.uuid4(), user, trigger=record.TRIGGER_MANUAL)
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as listed:
        record.runs_for(db_session, strategy.id, other)
    assert listed.value.status_code == 404
    assert [r.id for r in record.runs_for(db_session, strategy.id, user)] == [run.id]


def test_finishing_a_run_records_the_outcome(db_session, two):
    (user, strategy), _ = two
    run = record.start(db_session, strategy.id, user, trigger=record.TRIGGER_SCHEDULE, now=NOW)
    later = datetime(2026, 12, 13, 9, 30, tzinfo=timezone.utc)
    record.finish(db_session, run, record.COMPLETED, summary={"verified": 3}, now=later)
    db_session.expire_all()
    stored = db_session.get(m.PipelineRun, run.id)
    assert stored.status == record.COMPLETED
    assert stored.finished_at == _stored(later)
    assert stored.summary_json == {"verified": 3}
    assert stored.error is None


def test_a_failed_run_keeps_its_reason_and_cannot_be_finished_twice(db_session, two):
    (user, strategy), _ = two
    run = record.start(db_session, strategy.id, user, trigger=record.TRIGGER_MANUAL, now=NOW)
    later = datetime(2026, 12, 13, 9, 5, tzinfo=timezone.utc)
    record.finish(db_session, run, record.FAILED, error="stage find_emails gave up", now=later)
    again = datetime(2026, 12, 13, 9, 9, tzinfo=timezone.utc)
    record.finish(db_session, run, record.COMPLETED, now=again)
    db_session.expire_all()
    stored = db_session.get(m.PipelineRun, run.id)
    assert stored.status == record.FAILED
    assert stored.error == "stage find_emails gave up"
    assert stored.finished_at == _stored(later)


def test_no_status_or_decision_value_exceeds_its_column_length():
    """M-100: `String(n)` is not length-enforced by SQLite, so a value one
    character too long passes the whole offline suite and fails on PostgreSQL
    at the first insert. compliance_audit_log.decision is String(30) and a
    31-character value already did it.
    """
    columns = m.PipelineRun.__table__.c
    for value in record.STATUSES:
        assert len(value) <= columns.status.type.length, f"status {value!r}"
    for value in record.TRIGGERS:
        assert len(value) <= columns.trigger_source.type.length, f"trigger {value!r}"
    # Every stored string column has a length at all (an unbounded VARCHAR
    # would make the check above vacuous).
    assert columns.status.type.length and columns.trigger_source.type.length


# --------------------------------------------------------------------------
# Erasure (the table holds an account's data)
# --------------------------------------------------------------------------

def test_the_table_is_exported_and_erased_with_the_account():
    assert ax.OWNERSHIP[TABLE] == ["strategy_id", "product_id", "user_id"]
    assert ae.ERASURE[TABLE] == ae.DELETE
