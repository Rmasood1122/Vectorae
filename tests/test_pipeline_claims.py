"""Run Pipeline v2 wiring: the once-only claim table, the three record
columns on `leads`, and what the lead-level erasure does with them.

Offline, synthetic data (R-S5, R-G6).
"""
from __future__ import annotations

import importlib.util
import os
import uuid

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from app.db import models as m
from app.db.base import Base
from app.services import account_erasure as ae
from app.services import account_export as ax
from app.services import pipeline_claims as claims
from tests.test_leads_api import seed_leads

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION = "0135_run_pipeline_v2_wiring.py"
TABLE = "pipeline_claims"
LEAD_COLUMNS = ("scoring_gate_json", "gate_verification_json", "pain_freshness_json")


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


def _shape(engine, table: str) -> dict:
    inspector = sa.inspect(engine)
    if not inspector.has_table(table):
        return {}
    return {
        "columns": {c["name"]: (str(c["type"]), bool(c["nullable"]))
                    for c in inspector.get_columns(table)},
        "uniques": {(u["name"], tuple(u["column_names"]))
                    for u in inspector.get_unique_constraints(table)},
    }


@pytest.fixture()
def scratch(tmp_path):
    """A database as it stands BEFORE this migration, as far as it matters:
    a `leads` table without the three columns."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    meta = sa.MetaData()
    sa.Table("leads", meta, sa.Column("id", sa.Uuid(), primary_key=True),
             sa.Column("enrichment_json", sa.JSON(), nullable=True))
    meta.create_all(engine)
    yield engine
    engine.dispose()


# --------------------------------------------------------------------------
# The migration
# --------------------------------------------------------------------------

def test_upgrade_matches_the_model(tmp_path, scratch):
    _run(scratch, "upgrade")
    modelled = sa.create_engine(f"sqlite:///{tmp_path / 'models.db'}")
    Base.metadata.create_all(modelled, tables=[Base.metadata.tables[TABLE]])
    assert _shape(scratch, TABLE) == _shape(modelled, TABLE)
    modelled.dispose()
    assert _shape(scratch, TABLE)["uniques"] == {
        ("uq_pipeline_claims_once", ("scope", "scope_id", "key"))}
    lead_columns = _shape(scratch, "leads")["columns"]
    model_columns = m.Lead.__table__.c
    for name in LEAD_COLUMNS:
        assert lead_columns[name] == ("JSON", True)
        assert model_columns[name].nullable is True
        assert isinstance(model_columns[name].type, sa.JSON)
        assert model_columns[name].default is None
        assert model_columns[name].server_default is None


def test_downgrade_removes_exactly_what_upgrade_added(scratch):
    before = _shape(scratch, "leads")
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert _shape(scratch, TABLE) == {}
    assert _shape(scratch, "leads") == before
    _run(scratch, "upgrade")
    assert set(LEAD_COLUMNS) <= set(_shape(scratch, "leads")["columns"])


def test_one_linear_head_and_the_activation_script_names_it():
    """R-C5 / M-67 / M-68, through alembic's own script directory (M-25)."""
    from scripts import activate_with_keys as act

    module = _load()
    assert module.revision == "0135_run_pipeline_v2_wiring"
    assert module.down_revision == "0134_lead_evidence"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    # 0135 was the head when this was written; migration 0136
    # (docs/features/cold-calling-access.md) moved it. What must still hold is
    # ONE head that the activation script names, and 0135 as the only child of
    # 0134 -- both asserted here and below.
    assert script.get_heads() == [act.TARGET_REVISION]
    for revision in script.walk_revisions():
        parents = (revision.down_revision if isinstance(revision.down_revision, tuple)
                   else (revision.down_revision,))
        assert len(parents) == 1, f"{revision.revision} is a merge revision"
    children = [r.revision for r in script.walk_revisions()
                if r.down_revision == module.down_revision]
    assert children == [module.revision]


def test_constraint_names_fit_postgres():
    source = open(os.path.join(ROOT, "alembic", "versions", MIGRATION), encoding="utf-8").read()
    assert "uq_pipeline_claims_once" in source and len("uq_pipeline_claims_once") <= 63


# --------------------------------------------------------------------------
# claim / release / last_key
# --------------------------------------------------------------------------

RUN = "7d0c0f2e-0000-4000-8000-000000000001"


def test_a_claim_is_taken_once(db_session):
    assert claims.claim(db_session, claims.SCOPE_RUN, RUN, "kickoff:owner") is True
    assert claims.claim(db_session, claims.SCOPE_RUN, RUN, "kickoff:owner") is False
    assert claims.claim(db_session, claims.SCOPE_RUN, RUN, "kickoff:owner") is False
    assert db_session.query(m.PipelineClaim).count() == 1
    assert claims.is_claimed(db_session, claims.SCOPE_RUN, RUN, "kickoff:owner") is True


def test_a_claim_is_committed_before_it_returns(db_session):
    """M-110: the record must survive whatever happens next. A second
    session on the same database sees it without any commit by the caller,
    and the caller's rollback does not take it back."""
    assert claims.claim(db_session, claims.SCOPE_RUN, RUN, "kickoff:owner") is True
    db_session.rollback()
    with Session(db_session.get_bind()) as other:
        assert claims.is_claimed(other, claims.SCOPE_RUN, RUN, "kickoff:owner") is True
        # ... and that second worker loses.
        assert claims.claim(other, claims.SCOPE_RUN, RUN, "kickoff:owner") is False


def test_losing_a_claim_leaves_the_session_usable(db_session):
    claims.claim(db_session, claims.SCOPE_RUN, RUN, "kickoff:owner")
    assert claims.claim(db_session, claims.SCOPE_RUN, RUN, "kickoff:owner") is False
    assert claims.claim(db_session, claims.SCOPE_RUN, RUN, "kickoff:manager") is True


def test_scope_id_and_key_each_separate_claims(db_session):
    other_run = str(uuid.uuid4())
    assert claims.claim(db_session, "run", RUN, "kickoff:owner")
    assert claims.claim(db_session, "run", RUN, "kickoff:manager")
    assert claims.claim(db_session, "run", other_run, "kickoff:owner")
    assert claims.claim(db_session, "strategy", RUN, "kickoff:owner")
    assert db_session.query(m.PipelineClaim).count() == 4


def test_a_uuid_and_its_text_are_the_same_scope_id(db_session):
    assert claims.claim(db_session, "run", uuid.UUID(RUN), "kickoff:owner") is True
    assert claims.claim(db_session, "run", RUN, "kickoff:owner") is False


def test_release_gives_it_back(db_session):
    claims.claim(db_session, "run", RUN, "kickoff:owner")
    assert claims.release(db_session, "run", RUN, "kickoff:owner") is True
    assert claims.release(db_session, "run", RUN, "kickoff:owner") is False
    assert claims.claim(db_session, "run", RUN, "kickoff:owner") is True


def test_last_key_and_keys_by_prefix(db_session):
    from datetime import datetime, timezone

    assert claims.last_key(db_session, "run", RUN, "weekly:") is None
    for week, day in ((1, 8), (2, 15), (3, 22)):
        db_session.add(m.PipelineClaim(
            scope="run", scope_id=RUN, key=f"weekly:{week}:owner",
            created_at=datetime(2026, 12, day, 9, 0, tzinfo=timezone.utc)))
    db_session.add(m.PipelineClaim(
        scope="run", scope_id=RUN, key="kickoff:owner",
        created_at=datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)))
    db_session.commit()
    assert claims.last_key(db_session, "run", RUN, "weekly:") == "weekly:3:owner"
    assert claims.last_key(db_session, "run", RUN) == "kickoff:owner"
    assert claims.last_key(db_session, "run", str(uuid.uuid4()), "weekly:") is None
    assert claims.keys(db_session, "run", RUN, "weekly:") == [
        "weekly:1:owner", "weekly:2:owner", "weekly:3:owner"]
    # The prefix is literal: a wildcard in it matches nothing.
    assert claims.last_key(db_session, "run", RUN, "%") is None


@pytest.mark.parametrize("scope,scope_id,key", [
    ("", RUN, "k"), ("run", "", "k"), ("run", RUN, ""), ("run", None, "k"),
    ("s" * 41, RUN, "k"), ("run", "i" * 65, "k"), ("run", RUN, "k" * 61),
])
def test_a_value_that_does_not_fit_its_column_is_refused(db_session, scope, scope_id, key):
    """SQLite does not enforce a String length, PostgreSQL does (M-100)."""
    with pytest.raises(claims.ClaimRefused):
        claims.claim(db_session, scope, scope_id, key)
    assert db_session.query(m.PipelineClaim).count() == 0


def test_the_column_lengths_are_the_ones_the_service_checks():
    columns = m.PipelineClaim.__table__.c
    assert (columns.scope.type.length, columns.scope_id.type.length,
            columns.key.type.length) == (claims.SCOPE_MAX, claims.SCOPE_ID_MAX, claims.KEY_MAX)
    # The longest key the run notices build fits.
    assert len("weekly:9999:manager") <= claims.KEY_MAX


def test_for_run_is_the_shape_run_notice_takes(db_session):
    claim, release = claims.for_run(db_session)
    assert claim(RUN, "kickoff:owner") is True
    assert claim(RUN, "kickoff:owner") is False
    release(RUN, "kickoff:owner")
    assert claim(RUN, "kickoff:owner") is True


# --------------------------------------------------------------------------
# Export and erasure
# --------------------------------------------------------------------------

def test_the_claim_table_is_excluded_from_the_export_with_a_reason():
    assert TABLE in ax.EXCLUDED and TABLE not in ax.OWNERSHIP
    assert "no owner" in ax.EXCLUDED[TABLE]


def test_the_lead_erasure_scrub_names_exactly_the_three_columns():
    assert tuple(ae.LEAD_ROW_SCRUB) == LEAD_COLUMNS
    assert all(value is None for value in ae.LEAD_ROW_SCRUB.values())


def test_erasing_a_lead_clears_its_v2_records(leads_client, db_session, verified_strategy):
    """Each of the three is derived from the person's data (a job title, a
    status, scores, what was observed about them), so it goes with the rest
    (GDPR Art. 17), as the scores do."""
    erased, kept = seed_leads(db_session, verified_strategy, n=2)
    for lead in (erased, kept):
        lead.scoring_gate_json = {"version": 1, "total": 55, "passed": True,
                                  "rules": [{"rule_id": "title",
                                             "inputs": {"title": "Owner"}}]}
        lead.gate_verification_json = {"version": 1, "outcome": "agreed", "passed": True}
        lead.pain_freshness_json = {"decision": "advance", "reason": "no_evidence"}
    db_session.commit()

    assert leads_client.delete(f"/leads/{erased.id}").status_code == 204

    db_session.expire_all()
    erased, kept = db_session.get(m.Lead, erased.id), db_session.get(m.Lead, kept.id)
    assert {name: getattr(erased, name) for name in LEAD_COLUMNS} == dict.fromkeys(LEAD_COLUMNS)
    assert erased.status is m.LeadStatus.DROPPED
    # Another lead's records are untouched.
    assert all(getattr(kept, name) is not None for name in LEAD_COLUMNS)
