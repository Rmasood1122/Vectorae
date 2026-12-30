"""A send backlog never blocks the next sweep, reply reading or another account.

2026-12-30, production, one worker process: one sweep enqueued 197 emails on
the `outreach` queue. The next dispatch AND the next reply poll were published
to the same queue, behind them, so for over two hours no new email was queued
and no "stop" reply was read while follow-ups kept leaving.
Spec: docs/features/send-stagger.md, "A sweep queues only what fits in it".
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.services import send_batch
from app.services.reply_copilot import ORIGIN
from app.services.sequence_engine import CAMPAIGN_ACTIVE
from app.workers.celery_app import celery_app
from app.workers.outreach_tasks import dispatch_due_messages_impl
from tests.conftest import NOW
from tests.test_send_stagger_per_account import Account

WINDOW = 29 * 60


def _queue_of(name: str) -> str:
    return celery_app.amqp.router.route({}, name)["queue"].name


def _rows(owner: str, count: int, step: int, origin=None, state=CAMPAIGN_ACTIVE):
    return [(f"{owner}-{step}-{i}", step, state, owner, origin) for i in range(count)]


def _ids(rows, owner=None, step=None):
    return [r[0] for r in rows if (owner is None or r[3] == owner)
            and (step is None or r[1] == step)]


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "beat_sweep_minutes", 30)
    monkeypatch.setattr(settings, "send_stagger_seconds", 60)
    monkeypatch.setattr(settings, "send_seconds_estimate", 60, raising=False)   # 29 a sweep


@pytest.mark.parametrize("task", [
    "leadpilot.outreach.dispatch", "leadpilot.outreach.poll_replies",
    "leadpilot.outreach.check_followup_due"])
def test_scheduling_and_reply_reading_do_not_queue_behind_sends(task):
    assert _queue_of("leadpilot.outreach.send") == "outreach"
    assert _queue_of(task) != "outreach"


def test_a_batch_that_fits_is_untouched():
    rows = _rows("a", 10, 1) + _rows("b", 10, 2)
    assert send_batch.fit(rows, stagger=60, window=WINDOW) == rows


def test_a_backlog_is_cut_to_one_sweep_and_the_oldest_go_first():
    out = send_batch.fit(_rows("a", 200, 2), stagger=60, window=WINDOW)
    assert _ids(out) == [f"a-2-{i}" for i in range(29)]


def test_two_accounts_share_the_sweep():
    out = send_batch.fit(_rows("a", 200, 2) + _rows("b", 71, 2), stagger=60, window=WINDOW)
    assert (len(_ids(out, "a")), len(_ids(out, "b"))) == (15, 14)
    assert [r[3] for r in out[:4]] == ["a", "b", "a", "b"], "neither waits for the other"


def test_an_account_with_little_mail_leaves_its_share_to_the_other():
    out = send_batch.fit(_rows("a", 200, 2) + _rows("b", 3, 2), stagger=60, window=WINDOW)
    assert (len(_ids(out, "a")), len(_ids(out, "b"))) == (26, 3)


def test_first_emails_and_follow_ups_both_move():
    out = send_batch.fit(_rows("a", 200, 2) + _rows("a", 200, 1), stagger=60, window=WINDOW)
    assert (len(_ids(out, step=2)), len(_ids(out, step=1))) == (15, 14)


def test_a_persons_answer_to_a_reply_is_never_left_behind():
    rows = _rows("a", 200, 2) + _rows("a", 1, 9, origin=ORIGIN)
    assert _ids(send_batch.fit(rows, stagger=60, window=WINDOW))[0] == "a-9-0"


def test_paused_campaigns_take_no_room():
    out = send_batch.fit(_rows("p", 200, 2, state="paused_manual") + _rows("a", 40, 2),
                         stagger=60, window=WINDOW)
    assert len(_ids(out, "a")) == 29


def test_zero_switches_the_limit_off(monkeypatch):
    monkeypatch.setattr(settings, "send_seconds_estimate", 0)
    rows = _rows("a", 200, 2)
    assert send_batch.fit(rows, stagger=60, window=WINDOW) == rows


def test_dispatch_uses_it_and_the_next_sweep_takes_the_rest(db_session):
    a, b = Account(db_session, "a"), Account(db_session, "b")
    a_ids, b_ids = (a.due(60, minutes_ago=300, step_no=2), b.due(20, minutes_ago=60, step_no=2))
    calls: list[str] = []

    first = dispatch_due_messages_impl(db_session, now=NOW,
                                       enqueue=lambda mid, countdown: calls.append(mid))

    assert first == calls and len(first) == 29
    assert set(first) & set(b_ids), "account B waited for account A's whole backlog"
    assert [i for i in first if i in set(a_ids)] == a_ids[:15]
