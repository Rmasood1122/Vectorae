"""Identity across sweeps, and a finding that closes itself.

The safety property here is the one that decides whether the auditor can be
trusted at all: a check that CRASHES must close nothing. Without a record of
whether each check ran, a crashed check silently resolves every finding it
owns and the auditor reports a clean bill of health for a broken product.
"""
from __future__ import annotations

import pytest

from auditor import record as r
from auditor import sweep as s


@pytest.fixture(params=["memory", "sql"])
def make_store(request):
    """A factory, for tests that need more than one store."""
    def build():
        if request.param == "memory":
            return s.Store()
        from sqlalchemy import create_engine

        from auditor import persist
        engine = create_engine("sqlite://")
        persist.METADATA.create_all(engine)
        return persist.SqlStore(engine)
    return build


@pytest.fixture()
def store(make_store):
    """Every behavioural test below runs against BOTH stores.

    This is what stops the database store drifting from the one already
    proven: a SqlStore that quietly resolved a finding the memory store
    keeps would turn these tests red, not only its own suite's.
    """
    return make_store()


def _obs(check_id="mailbox_display_name_missing", key="mb-1", statement="7 of 9.",
         **kw):
    return r.Observation(check_id=check_id, domain="sending",
                         subject=r.Subject("account", "acct-1", key),
                         statement=statement, **kw)


class TestIdentityIsTheSubject:
    def test_the_same_defect_twice_is_one_finding(self, store):
        """Different counts, different wording, different clock -- one row."""
        a = s.fingerprint(_obs(statement="7 of 9 mailboxes have no name."))
        b = s.fingerprint(_obs(statement="8 of 9 mailboxes have no name."))
        assert a == b

    def test_a_different_subject_is_a_different_finding(self):
        assert s.fingerprint(_obs(key="mb-1")) != s.fingerprint(_obs(key="mb-2"))

    def test_a_renamed_check_is_a_different_finding(self, store):
        """Renaming a check is a deliberate migration, not a side effect."""
        assert s.fingerprint(_obs()) != s.fingerprint(_obs(check_id="other"))

    def test_nobody_ever_types_a_finding_id(self, store):
        """MEMORY.md M-84: two branches both claimed the next MEMORY.md id and
        git merged them cleanly, so master carried M-70, M-71 and M-72 TWICE
        -- 'nothing asserts id uniqueness'. The same failure is live in the
        gap register now, which carries two unrelated GAP-OUT-25 rows. So the
        id is derived, and a store must refuse a duplicate."""
        store.record(_obs(), ran={"mailbox_display_name_missing"})
        with pytest.raises(s.DuplicateFinding):
            store.insert_open(s.fingerprint(_obs()), _obs())


class TestAFindingClosesItself:
    def test_a_defect_that_goes_away_resolves(self, store):
        ran = {"mailbox_display_name_missing"}
        store.record(_obs(), ran=ran)
        for _ in range(s.RESOLVE_AFTER_SWEEPS):
            store.record(None, ran=ran)
        found = store.get(s.fingerprint(_obs()))
        assert found.status == "resolved"
        assert found.resolved_by == "absent"

    def test_a_crashed_check_closes_NOTHING(self, store):
        """Sabotage target: delete the ran/errored guard and this goes red."""
        store.record(_obs(), ran={"mailbox_display_name_missing"})
        for _ in range(10):
            store.record(None, ran=set(),
                         errored={"mailbox_display_name_missing": "connection reset"})
        found = store.get(s.fingerprint(_obs()))
        assert found.status != "resolved", found.status
        assert store.degraded_checks() == ["mailbox_display_name_missing"]

    def test_one_flaky_read_does_not_close_a_real_defect(self, store):
        ran = {"mailbox_display_name_missing"}
        store.record(_obs(), ran=ran)
        store.record(None, ran=ran)              # one absence
        assert store.get(s.fingerprint(_obs())).status != "resolved"

    def test_a_defect_that_returns_gets_a_fresh_first_seen(self, store):
        """'It came back' is information, so a resolved row is not reopened."""
        ran = {"mailbox_display_name_missing"}
        store.record(_obs(), ran=ran)
        first = store.get(s.fingerprint(_obs())).first_seen
        for _ in range(s.RESOLVE_AFTER_SWEEPS):
            store.record(None, ran=ran)
        store.record(_obs(), ran=ran)
        again = store.get(s.fingerprint(_obs()))
        assert again.status == "new" and again.first_seen != first


class TestAcknowledgementIsNotABacklog:
    def test_acknowledged_stays_quiet_while_its_numbers_hold(self, store):
        ran = {"mailbox_display_name_missing"}
        store.record(_obs(recipients_affected=7), ran=ran)
        store.acknowledge(s.fingerprint(_obs()))
        store.record(_obs(recipients_affected=7), ran=ran)
        assert store.get(s.fingerprint(_obs())).status == "acknowledged"

    def test_acknowledged_returns_when_its_numbers_move(self, store):
        """'I know about a 7-mailbox problem' must not silently cover a
        9-mailbox one."""
        ran = {"mailbox_display_name_missing"}
        store.record(_obs(recipients_affected=7), ran=ran)
        store.acknowledge(s.fingerprint(_obs()))
        store.record(_obs(recipients_affected=9), ran=ran)
        assert store.get(s.fingerprint(_obs())).status == "new"


class TestNoiseControl:
    def _many(self, n, legal="none"):
        return [_obs(check_id=f"c{i}", key=f"k{i}", legal_exposure=legal,
                     recipients_affected=1) for i in range(n)]

    def test_a_wall_of_findings_publishes_at_most_the_cap(self, store):
        obs = self._many(130)
        store.record_many(obs, ran={o.check_id for o in obs})
        published = store.publish()
        assert len(published) <= s.REPORT_CAP
        assert len(store.all_open()) == 130

    def test_legal_exposure_bypasses_the_cap(self, store):
        obs = self._many(9, legal="can_spam_postal")
        store.record_many(obs, ran={o.check_id for o in obs})
        published = store.publish()
        assert len(published) == 9
        assert all(f.legal_exposure != "none" for f in published)

    def test_ranking_is_total_and_stable(self, make_store):
        """Two shuffles of the same set must publish the same ordered list.

        A FRESH store per shuffle, because first_seen is the sweep number:
        recording the same set twice into one store would give the second
        shuffle a later first_seen and prove nothing.
        """
        import random
        obs = self._many(30)
        out = []
        for seed in (1, 2):
            shuffled = obs[:]
            random.Random(seed).shuffle(shuffled)
            store = make_store()
            store.record_many(shuffled, ran={o.check_id for o in shuffled})
            out.append([f.fingerprint for f in store.publish()])
        assert out[0] == out[1]
