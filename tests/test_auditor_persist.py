"""Persistence, held to the SAME behaviour the in-memory store already proves.

The whole suite in tests/test_auditor_sweep.py is re-run against the
database store by parametrizing its fixture, so the two cannot drift: a
database store that quietly resolves a finding the memory store keeps would
turn those tests red, not just these.

What the database adds that memory cannot: the duplicate is refused by an
INDEX, not by application code. GAP-OUT-21's reasoning -- the database
arbitrates the claim, because application-side checks lose races.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from auditor import persist
from auditor import record as r
from auditor import sweep as s


@pytest.fixture()
def engine():
    eng = create_engine("sqlite://")
    persist.METADATA.create_all(eng)
    return eng


def _obs(check_id="c1", key="mb-1", statement="7 of 9.", **kw):
    return r.Observation(check_id=check_id, domain="sending",
                         subject=r.Subject("account", "acct-1", key),
                         statement=statement, **kw)


class TestTheSchema:
    def test_it_declares_its_own_metadata_not_vectoraes(self):
        """A separate service: its tables must never land in Vectorae's
        migration chain, which must stay linear and single-headed."""
        assert persist.METADATA is not None
        names = set(persist.METADATA.tables)
        assert names == {"auditor_findings", "auditor_sweeps", "auditor_check_runs",
                         "auditor_authorizations", "auditor_fix_attempts"}

    def test_no_table_name_collides_with_a_vectorae_table(self):
        from app.db.models import Base
        assert not (set(persist.METADATA.tables) & set(Base.metadata.tables))

    def test_a_duplicate_open_finding_is_refused_by_the_DATABASE(self, engine):
        store = persist.SqlStore(engine)
        fp = s.fingerprint(_obs())
        store.insert_open(fp, _obs())
        with pytest.raises((IntegrityError, s.DuplicateFinding)):
            store.insert_raw_duplicate(fp, _obs())

    def test_the_index_is_what_refuses_it(self, engine):
        """Drop the index and the refusal must stop working -- otherwise the
        guarantee is application code wearing a database's clothes."""
        store = persist.SqlStore(engine)
        fp = s.fingerprint(_obs())
        store.insert_open(fp, _obs())
        with engine.begin() as conn:
            from sqlalchemy import text
            conn.execute(text("DROP INDEX uq_auditor_open_finding"))
        store.insert_raw_duplicate(fp, _obs())        # now accepted
        assert store.count_rows(fp) == 2

    def test_a_resolved_finding_is_outside_the_index(self, engine):
        """So a defect that comes back gets a FRESH row with a fresh
        first_seen -- 'it came back' is information."""
        store = persist.SqlStore(engine)
        ran = {"c1"}
        store.record(_obs(), ran=ran)
        for _ in range(s.RESOLVE_AFTER_SWEEPS):
            store.record(None, ran=ran)
        assert store.get(s.fingerprint(_obs())).status == "resolved"
        store.record(_obs(), ran=ran)
        assert store.get(s.fingerprint(_obs())).status == "new"
        assert store.count_rows(s.fingerprint(_obs())) == 2


class TestItSurvivesARestart:
    def test_findings_are_still_there_on_a_new_store(self, engine):
        first = persist.SqlStore(engine)
        first.record(_obs(), ran={"c1"})
        again = persist.SqlStore(engine)
        found = again.get(s.fingerprint(_obs()))
        assert found.status == "new"
        assert found.observation.statement == "7 of 9."

    def test_self_resolution_works_ACROSS_restarts(self, engine):
        """The point of persisting at all: in memory, nothing can resolve
        across real time, because the process that saw it is gone."""
        persist.SqlStore(engine).record(_obs(), ran={"c1"})
        for _ in range(s.RESOLVE_AFTER_SWEEPS):
            persist.SqlStore(engine).record(None, ran={"c1"})
        assert persist.SqlStore(engine).get(s.fingerprint(_obs())).status == "resolved"

    def test_a_crashed_check_still_closes_nothing_across_restarts(self, engine):
        persist.SqlStore(engine).record(_obs(), ran={"c1"})
        for _ in range(10):
            persist.SqlStore(engine).record(None, ran=set(),
                                            errored={"c1": "connection reset"})
        assert persist.SqlStore(engine).get(s.fingerprint(_obs())).status != "resolved"

    def test_the_sweep_number_keeps_counting(self, engine):
        persist.SqlStore(engine).record(_obs(), ran={"c1"})
        second = persist.SqlStore(engine)
        second.record(_obs(), ran={"c1"})
        assert second.sweep_no == 2


class TestCheckRunsAreRecorded:
    def test_each_sweep_records_what_ran_and_what_errored(self, engine):
        store = persist.SqlStore(engine)
        store.record(_obs(), ran={"c1"}, errored={"c2": "boom"})
        runs = store.check_runs(sweep_no=1)
        assert runs == {"c1": "ran", "c2": "errored"}

    def test_the_error_reason_is_kept(self, engine):
        store = persist.SqlStore(engine)
        store.record(None, ran=set(), errored={"c2": "connection reset"})
        assert "connection reset" in store.check_run_reason(1, "c2")


class TestNoPiiIsPersisted:
    def test_an_observation_carrying_an_address_is_refused(self, engine):
        """R-S5. The supervisor rejects it before publication, but a store
        that would accept it is a second place to get this wrong."""
        store = persist.SqlStore(engine)
        bad = _obs(statement="bryan@acme-example.com did not reply.")
        with pytest.raises(persist.RefusedPii):
            store.record(bad, ran={"c1"})
