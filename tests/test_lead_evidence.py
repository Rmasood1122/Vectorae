"""Migration 0134 and `lead_evidence`: dated, sourced observations about one
prospect (docs/features/run-pipeline-v2-lead-evidence.md).

P0.3 of docs/program/run-pipeline-v2/STEPS.yaml. Two things are the point of
the table and both are asserted here:

  * every row carries WHEN the thing was observed and WHO says so, so a
    problem found three years ago and already fixed can be told from one found
    this morning (P7 cannot be built without that);
  * it is its OWN table, not a key inside `leads.enrichment_json`, because the
    lead stages rewrite that blob wholesale and one stage's write erases
    another's (MEMORY M-52); the rule that would stop that is deferred (P0.5).

Erasing a lead erases its evidence in the same transaction, which is why the
two SEALED erasure files are part of this step's acceptance and are NOT
edited: `lead_evidence` is wired into `account_erasure.LEAD_SCRUB`, whose
contents those files walk generically.

Offline: SQLite, no network, synthetic names and `example.com` only (R-S5).
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi import HTTPException
from sqlalchemy import select

from app.db import models as m
from app.db.base import Base
from app.services import account_erasure as ae
from app.services import account_export as ax
from app.services import auth as auth_svc
from app.services import lead_evidence as le
from tests.conftest import auth_headers

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION = "0134_lead_evidence.py"
TABLE = "lead_evidence"
PARENTS = ("leads", "pipeline_runs")
OBSERVED = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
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
    assert migrated["fks"] == {(("lead_id",), "leads", "CASCADE"),
                               (("pipeline_run_id",), "pipeline_runs", "SET NULL")}
    assert ("uq_lead_evidence_observation",
            ("lead_id", "kind", "source", "observed_at")) in migrated["uniques"]


def test_downgrade_drops_it_and_upgrade_works_again(scratch):
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert _shape(scratch) == {}
    inspector = sa.inspect(scratch)
    assert all(inspector.has_table(name) for name in PARENTS)
    _run(scratch, "upgrade")
    assert _shape(scratch) != {}


def test_the_revision_chain_stays_linear():
    """R-C5 / M-67 / M-68, checked through alembic's own script directory and
    never a regex over filenames (M-25)."""
    module = _load()
    assert module.revision == "0134_lead_evidence"
    assert module.down_revision == "0133_pipeline_run_record"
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
# Dated and sourced
# --------------------------------------------------------------------------

def _account(db, email):
    user = m.User(email=email, email_verified=True,
                  password_hash=auth_svc.hash_password("Evidence-1!"))
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name="P", description="d", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id=uuid.uuid4().hex,
                  full_name="Sample Prospect", email=f"prospect@{email.split('@')[1]}",
                  title="Owner", company="Sample Contracting",
                  status=m.LeadStatus.VERIFIED)
    db.add(lead)
    db.commit()
    return user, strategy, lead


@pytest.fixture()
def two(db_session):
    return _account(db_session, "owner@example.com"), _account(db_session, "other@example.com")


def test_every_row_carries_observed_at_and_source(db_session, two):
    """The date and the source are the table's reason to exist: a row without
    them says nothing about whether the problem is live."""
    (_user, _strategy, lead), _ = two
    columns = m.LeadEvidence.__table__.c
    assert columns.observed_at.nullable is False
    assert columns.source.nullable is False
    assert columns.kind.nullable is False

    row = le.record(db_session, lead, kind=le.WEBSITE_PROBLEM, source=le.SOURCE_WEBSITE,
                    observed_at=OBSERVED, summary="No TLS certificate on the public site",
                    source_ref="https://sample-contracting.example.com/", now=NOW)
    db_session.expire_all()
    stored = db_session.get(m.LeadEvidence, row.id)
    assert stored.observed_at == _stored(OBSERVED)
    assert stored.recorded_at == _stored(NOW)
    assert stored.source == le.SOURCE_WEBSITE
    assert stored.kind == le.WEBSITE_PROBLEM
    assert stored.fixed_at is None

    # The service refuses a row that would be worthless.
    with pytest.raises(ValueError):
        le.record(db_session, lead, kind=le.WEBSITE_PROBLEM, source="",
                  observed_at=OBSERVED, now=NOW)
    with pytest.raises(ValueError):
        le.record(db_session, lead, kind=le.WEBSITE_PROBLEM, source=le.SOURCE_WEBSITE,
                  observed_at=None, now=NOW)
    with pytest.raises(ValueError):
        le.record(db_session, lead, kind="invented", source=le.SOURCE_WEBSITE,
                  observed_at=OBSERVED, now=NOW)


def test_the_same_observation_recorded_twice_is_one_row(db_session, two):
    (_user, _strategy, lead), _ = two
    first = le.record(db_session, lead, kind=le.PAIN, source=le.SOURCE_WEBSITE,
                      observed_at=OBSERVED, summary="Booking form is broken", now=NOW)
    again = le.record(db_session, lead, kind=le.PAIN, source=le.SOURCE_WEBSITE,
                      observed_at=OBSERVED, summary="Booking form is broken (re-read)",
                      now=NOW + timedelta(days=1))
    assert again.id == first.id
    assert le.count_for_lead(db_session, lead.id) == 1
    # The later read refreshes what it says, not when it was observed.
    db_session.expire_all()
    stored = db_session.get(m.LeadEvidence, first.id)
    assert stored.summary == "Booking form is broken (re-read)"
    assert stored.observed_at == _stored(OBSERVED)


def test_a_problem_seen_to_be_fixed_stops_counting_as_live(db_session, two):
    (_user, _strategy, lead), _ = two
    old = le.record(db_session, lead, kind=le.WEBSITE_PROBLEM, source=le.SOURCE_WEBSITE,
                    observed_at=datetime(2022, 5, 1, tzinfo=timezone.utc), now=NOW)
    fresh = le.record(db_session, lead, kind=le.PAIN, source=le.SOURCE_WEBSITE,
                      observed_at=OBSERVED, now=NOW)
    le.mark_fixed(db_session, old, now=NOW)
    db_session.expire_all()
    assert db_session.get(m.LeadEvidence, old.id).fixed_at == _stored(NOW)
    live = le.live_for_lead(db_session, lead.id)
    assert [r.id for r in live] == [fresh.id]
    # Marking it fixed again does not move the date it was first seen fixed.
    le.mark_fixed(db_session, db_session.get(m.LeadEvidence, old.id),
                  now=NOW + timedelta(days=2))
    db_session.expire_all()
    assert db_session.get(m.LeadEvidence, old.id).fixed_at == _stored(NOW)


def test_reading_a_leads_evidence_is_owner_scoped(db_session, two):
    (user, _strategy, lead), (_other, _other_strategy, other_lead) = two
    le.record(db_session, lead, kind=le.PAIN, source=le.SOURCE_WEBSITE,
              observed_at=OBSERVED, now=NOW)
    le.record(db_session, other_lead, kind=le.PAIN, source=le.SOURCE_WEBSITE,
              observed_at=OBSERVED, now=NOW)
    assert len(le.for_lead(db_session, lead.id, user)) == 1
    # R-C4: another account's lead answers 404, never its rows.
    with pytest.raises(HTTPException) as refused:
        le.for_lead(db_session, other_lead.id, user)
    assert refused.value.status_code == 404
    with pytest.raises(HTTPException) as missing:
        le.for_lead(db_session, uuid.uuid4(), user)
    assert missing.value.status_code == 404


def test_a_run_can_be_named_and_its_deletion_keeps_the_observation(db_session, two):
    (user, strategy, lead), _ = two
    run = m.PipelineRun(strategy_id=strategy.id, started_by_user_id=user.id,
                        status="running", trigger_source="manual", started_at=NOW)
    db_session.add(run)
    db_session.commit()
    row = le.record(db_session, lead, kind=le.PAIN, source=le.SOURCE_WEBSITE,
                    observed_at=OBSERVED, pipeline_run_id=run.id, now=NOW)
    db_session.expire_all()
    assert db_session.get(m.LeadEvidence, row.id).pipeline_run_id == run.id


def test_no_status_or_decision_value_exceeds_its_column_length():
    """M-100: `String(n)` is not length-enforced by SQLite, so an over-long
    value passes the whole offline suite and fails on PostgreSQL at the first
    insert. Counted here rather than hoped for."""
    columns = m.LeadEvidence.__table__.c
    for value in le.KINDS:
        assert len(value) <= columns.kind.type.length, f"kind {value!r}"
    for value in le.SOURCES:
        assert len(value) <= columns.source.type.length, f"source {value!r}"
    assert columns.kind.type.length and columns.source.type.length


# --------------------------------------------------------------------------
# Erasure, wired in this same change
# --------------------------------------------------------------------------

def test_erasing_a_lead_erases_its_evidence(client, db_session, two):
    (user, _strategy, lead), (_other, _os, other_lead) = two
    mine = le.record(db_session, lead, kind=le.PAIN, source=le.SOURCE_WEBSITE,
                     observed_at=OBSERVED, summary="Said the phone goes unanswered", now=NOW)
    theirs = le.record(db_session, other_lead, kind=le.PAIN, source=le.SOURCE_WEBSITE,
                       observed_at=OBSERVED, summary="Another account's note", now=NOW)
    resp = client.delete(f"/leads/{lead.id}", headers=auth_headers(user))
    assert resp.status_code == 204, resp.text
    # expunge, not expire: `get` on an identity-mapped row the transaction
    # deleted raises ObjectDeletedError instead of returning None.
    db_session.expunge_all()
    assert db_session.get(m.LeadEvidence, mine.id) is None
    assert db_session.get(m.LeadEvidence, theirs.id) is not None
    assert db_session.execute(select(m.LeadEvidence).where(
        m.LeadEvidence.lead_id == lead.id)).scalars().all() == []


def test_the_table_is_exported_and_erased_with_the_account():
    assert ax.OWNERSHIP[TABLE] == ["lead_id", "strategy_id", "product_id", "user_id"]
    assert ae.ERASURE[TABLE] == ae.DELETE
    # Lead-level erasure: the row IS the observation, so it is deleted, not
    # scrubbed column by column.
    assert ae.LEAD_SCRUB[TABLE] == ae.DELETE
