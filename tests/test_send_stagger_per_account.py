"""First-touch pacing is counted PER ACCOUNT OWNER, not once per sweep.

Founder decision 2026-12-03 (GAP-OUT-13, "yes, build it"): one client's
backlog must not delay another's. Before this, `dispatch_due_messages_impl`
kept ONE counter for the whole sweep, so about 30 first emails left per sweep
across EVERY account, in `scheduled_at` order -- an account with a backlog took
every slot and the next account's first touches waited for a later sweep.

Now each account owner (Strategy -> Product.user_id) has its own counter: its
own first slot at countdown 0, its own spacing, its own window. Within one
account the order and the arithmetic are exactly what they were.
Spec: docs/features/send-stagger.md.

Every call pins `now` (MEMORY.md M-102: an unpinned dispatch test fails by the
wall clock at minutes :02, :03, :32 and :33). NOW is 10:00, so the next sweep
is 10:04 and the window is 4 * 60 - 60 = 180 s: at a 60 s stagger an account
has FOUR first-touch slots (countdowns 0, 60, 120, 180).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event

from app.config import settings
from app.db import models as m
from app.services import sequence_engine as engine
from app.workers import outreach_tasks
from app.workers.outreach_tasks import dispatch_due_messages_impl
from tests.conftest import NOW

SLOTS = 4                       # per account, at NOW with the settings below
FULL = [0, 60, 120, 180]


@pytest.fixture(autouse=True)
def _pacing(monkeypatch):
    monkeypatch.setattr(settings, "send_stagger_seconds", 60)
    monkeypatch.setattr(settings, "beat_sweep_minutes", 30)
    assert outreach_tasks._stagger_window_seconds(NOW) == 180


@pytest.fixture
def recorder():
    calls: list[tuple[str, int]] = []

    def enqueue(mid, countdown):
        calls.append((mid, countdown))

    enqueue.calls = calls
    return enqueue


class Account:
    """One account owner with one strategy and one email sequence."""

    def __init__(self, db, label: str):
        self.db, self.label, self._n = db, label, 0
        self.user = m.User(email=f"owner-{label}@example.com", email_verified=True)
        db.add(self.user)
        db.flush()
        product = m.Product(user_id=self.user.id, name=f"Product {label}",
                            description="A sample product", type=m.ProductType.SKILL)
        db.add(product)
        db.flush()
        self.strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
        db.add(self.strategy)
        db.flush()
        self.sequence = m.Sequence(strategy_id=self.strategy.id, channel=m.ChannelType.EMAIL,
                                   name=f"Sequence {label}", status=m.SequenceStatus.ACTIVE)
        db.add(self.sequence)
        db.commit()
        assert self.strategy.campaign_state == engine.CAMPAIGN_ACTIVE

    def due(self, count: int, *, minutes_ago: int, step_no: int = 1) -> list[str]:
        """`count` due messages, one minute apart, the oldest `minutes_ago`."""
        ids = []
        for i in range(count):
            self._n += 1
            lead = m.Lead(strategy_id=self.strategy.id, source="apollo",
                          external_id=f"{self.label}-{self._n}",
                          full_name=f"Sample Person {self._n}", company="Sample Co",
                          email=f"person{self._n}@{self.label}.example.com",
                          status=m.LeadStatus.VERIFIED)
            self.db.add(lead)
            self.db.flush()
            message = m.Message(
                sequence_id=self.sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                step_no=step_no, template="brief", status=m.MessageStatus.SCHEDULED,
                scheduled_at=NOW - timedelta(minutes=minutes_ago) + timedelta(minutes=i))
            self.db.add(message)
            self.db.flush()
            ids.append(str(message.id))
        self.db.commit()
        return ids


def _countdowns(recorder, ids) -> list[int]:
    wanted = set(ids)
    return [c for mid, c in recorder.calls if mid in wanted]


class TestEachAccountHasItsOwnSlots:
    def test_two_backlogged_accounts_each_get_a_full_allocation(self, db_session, recorder):
        """A's whole backlog is OLDER than B's. With one shared counter A took
        all four slots and B sent nothing this sweep."""
        a, b = Account(db_session, "a"), Account(db_session, "b")
        a_ids = a.due(SLOTS + 3, minutes_ago=50)
        b_ids = b.due(SLOTS + 2, minutes_ago=20)

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert _countdowns(recorder, a_ids) == FULL
        assert _countdowns(recorder, b_ids) == FULL, (
            "account B's first touches were delayed by account A's backlog")
        assert len(out) == 2 * SLOTS

    def test_each_account_is_served_oldest_first(self, db_session, recorder):
        a, b = Account(db_session, "a"), Account(db_session, "b")
        a_ids = a.due(SLOTS + 3, minutes_ago=50)
        b_ids = b.due(SLOTS + 2, minutes_ago=20)

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        sent = [mid for mid, _c in recorder.calls]
        assert [mid for mid in sent if mid in set(a_ids)] == a_ids[:SLOTS]
        assert [mid for mid in sent if mid in set(b_ids)] == b_ids[:SLOTS]

    def test_interleaved_backlogs_do_not_share_a_counter(self, db_session, recorder):
        """Same minutes on both accounts: a shared counter would hand out
        0, 60, 120, 180 across the two of them."""
        a, b = Account(db_session, "a"), Account(db_session, "b")
        a_ids = a.due(3, minutes_ago=30)
        b_ids = b.due(3, minutes_ago=30)

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert _countdowns(recorder, a_ids) == [0, 60, 120]
        assert _countdowns(recorder, b_ids) == [0, 60, 120]

    def test_a_small_account_is_not_held_behind_a_large_one(self, db_session, recorder):
        big, small = Account(db_session, "big"), Account(db_session, "small")
        big.due(40, minutes_ago=59)
        (only,) = small.due(1, minutes_ago=1)       # the newest row of the sweep

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert _countdowns(recorder, [only]) == [0]

    def test_two_strategies_of_one_owner_share_that_owners_counter(self, db_session,
                                                                   recorder):
        """Per account OWNER, not per strategy or client workspace."""
        a = Account(db_session, "a")
        second = m.Strategy(product_id=a.strategy.product_id,
                            flow_type=m.FlowType.WITH_CLIENTS)
        db_session.add(second)
        db_session.flush()
        other_sequence = m.Sequence(strategy_id=second.id, channel=m.ChannelType.EMAIL,
                                    name="Second", status=m.SequenceStatus.ACTIVE)
        db_session.add(other_sequence)
        db_session.commit()
        first_ids = a.due(3, minutes_ago=40)
        a.strategy, a.sequence = second, other_sequence
        second_ids = a.due(3, minutes_ago=20)

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert _countdowns(recorder, first_ids + second_ids) == FULL
        assert _countdowns(recorder, second_ids) == [180]


class TestOneAccountAloneIsUnchanged:
    def test_spacing_and_the_window_cap_are_what_they_were(self, db_session, recorder):
        a = Account(db_session, "a")
        ids = a.due(SLOTS + 5, minutes_ago=50)

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert recorder.calls == list(zip(ids[:SLOTS], FULL))
        assert out == ids[:SLOTS]

    def test_follow_ups_still_go_at_zero_and_take_no_slot(self, db_session, recorder):
        a, b = Account(db_session, "a"), Account(db_session, "b")
        follow_ups = a.due(6, minutes_ago=55, step_no=2)
        a_first = a.due(2, minutes_ago=40)
        b_first = b.due(2, minutes_ago=30)

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert _countdowns(recorder, follow_ups) == [0] * 6
        assert _countdowns(recorder, a_first) == [0, 60]
        assert _countdowns(recorder, b_first) == [0, 60]

    def test_a_paused_campaign_takes_no_slot_from_anyone(self, db_session, recorder):
        a, b = Account(db_session, "a"), Account(db_session, "b")
        paused_ids = a.due(5, minutes_ago=50)
        a.strategy.campaign_state = "paused_manual"
        db_session.commit()
        b_ids = b.due(2, minutes_ago=20)

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert _countdowns(recorder, paused_ids) == []
        assert _countdowns(recorder, b_ids) == [0, 60]
        assert out == b_ids

    @pytest.mark.parametrize("status", [m.SequenceStatus.PAUSED, m.SequenceStatus.COMPLETED])
    def test_a_stopped_sequence_takes_no_slot_from_its_own_account(
            self, db_session, recorder, status):
        """Its rows are the OLDEST and never move, so they took every slot of
        every sweep and the account's live sequence never opened."""
        a = Account(db_session, "a")
        stopped_ids = a.due(SLOTS + 2, minutes_ago=59)
        a.sequence.status = status
        live = m.Sequence(strategy_id=a.strategy.id, channel=m.ChannelType.EMAIL,
                          name="Live", status=m.SequenceStatus.ACTIVE)
        db_session.add(live)
        db_session.commit()
        stopped, a.sequence = a.sequence, live
        live_ids = a.due(2, minutes_ago=10)

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert out == live_ids
        assert _countdowns(recorder, live_ids) == [0, 60]
        assert _countdowns(recorder, stopped_ids) == []
        # Reversible: still queued, and due again once the sequence resumes.
        stopped.status = m.SequenceStatus.ACTIVE
        db_session.commit()
        assert set(stopped_ids[:2]) <= set(
            dispatch_due_messages_impl(db_session, now=NOW, enqueue=lambda *_: None))

    def test_a_draft_sequence_still_dispatches(self, db_session, recorder):
        a = Account(db_session, "a")
        a.sequence.status = m.SequenceStatus.DRAFT      # Autopilot enrols into one (M-47)
        ids = a.due(1, minutes_ago=5)
        assert dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder) == ids

    def test_zero_stagger_still_sends_everything_at_once(self, db_session, recorder,
                                                         monkeypatch):
        monkeypatch.setattr(settings, "send_stagger_seconds", 0)
        a, b = Account(db_session, "a"), Account(db_session, "b")
        ids = a.due(9, minutes_ago=50) + b.due(9, minutes_ago=20)

        dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        assert _countdowns(recorder, ids) == [0] * 18


class TestTheStrategyScopedRunIsUnchanged:
    def test_run_pipeline_dispatches_only_its_strategy_with_its_own_counter(
            self, db_session, recorder):
        a, b = Account(db_session, "a"), Account(db_session, "b")
        a.due(SLOTS + 3, minutes_ago=50)
        b_ids = b.due(SLOTS + 2, minutes_ago=20)

        out = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder,
                                         strategy_id=b.strategy.id)

        assert recorder.calls == list(zip(b_ids[:SLOTS], FULL))
        assert out == b_ids[:SLOTS]


class TestTheHeldCountIsStillLogged:
    def test_the_backlog_line_counts_every_accounts_held_first_touches(
            self, db_session, recorder, caplog):
        a, b = Account(db_session, "a"), Account(db_session, "b")
        a.due(SLOTS + 3, minutes_ago=50)
        b.due(SLOTS + 2, minutes_ago=20)

        with caplog.at_level("INFO", logger=outreach_tasks.logger.name):
            dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)

        lines = [r.getMessage() for r in caplog.records if "held for the next" in r.getMessage()]
        assert len(lines) == 1 and "5 first-touch message(s)" in lines[0]
        assert "2 account(s)" in lines[0]


class TestNoQueryPerAccount:
    def _statements(self, db_session, accounts: int, recorder) -> int:
        for i in range(accounts):
            Account(db_session, f"q{accounts}-{i}").due(SLOTS + 1, minutes_ago=30)
        db_session.expire_all()
        seen: list[str] = []

        def count(conn, cursor, statement, parameters, context, executemany):
            seen.append(statement)

        bind = db_session.get_bind()
        event.listen(bind, "before_cursor_execute", count)
        try:
            dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)
        finally:
            event.remove(bind, "before_cursor_execute", count)
        return len(seen)

    def test_statement_count_does_not_grow_with_the_number_of_accounts(
            self, db_session, recorder):
        one = self._statements(db_session, 1, recorder)
        for message in db_session.query(m.Message).all():     # start again from empty
            db_session.delete(message)
        db_session.commit()
        recorder.calls.clear()
        many = self._statements(db_session, 6, recorder)

        assert len({c for _mid, c in recorder.calls}) == SLOTS      # it really ran
        assert len(recorder.calls) == 6 * SLOTS
        assert many == one, (
            f"{one} statement(s) for one account but {many} for six: the owner must "
            "come from the dispatch query itself")


class TestDispatchReadsNoStrategyDocuments:
    def test_the_sweep_never_fetches_them_with_the_due_messages(self, db_session, recorder):
        """2026-12-22: the whole strategy, research included, came back with
        every due message and the worker was killed for memory each sweep."""
        account = Account(db_session, "a")
        due = account.due(3, minutes_ago=5) + account.due(2, minutes_ago=5, step_no=2)
        db_session.commit()
        db_session.expunge_all()
        seen: list[str] = []
        bind = db_session.get_bind()

        def record(conn, cursor, statement, *_):
            seen.append(statement)

        event.listen(bind, "before_cursor_execute", record)
        try:
            sent = dispatch_due_messages_impl(db_session, now=NOW, enqueue=recorder)
        finally:
            event.remove(bind, "before_cursor_execute", record)
        assert sorted(sent) == sorted(due)
        assert not [s for s in seen if "strategy_document" in s or "gtm_document" in s
                    or "verified_passes_json" in s]
