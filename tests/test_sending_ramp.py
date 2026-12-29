"""The sending ramp of a custom SMTP mailbox (founder, 2026-12-29): 10 a day on
sending days 1-3, 15 on 4-7, 20 on 8-20, never on a Sunday, then the owner's own
limit. Spec: docs/features/sending-ramp.md."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.db import models as m
from app.services import custom_smtp_service as svc
from app.services import lead_send_slot, mailbox_plan, why_reasons
from tests.test_sender_account_priority import NOW, _enroll, _smtp, wired  # noqa: F401

SUNDAY = datetime(2026, 8, 16, 14, 0, tzinfo=timezone.utc)


@pytest.fixture()
def sent_on(db_session, email_sequence, verified_leads):
    def add(box, days_ago, *, count=1, now=NOW, status=m.MessageStatus.SENT):
        for day in days_ago:
            for _ in range(count):
                db_session.add(m.Message(
                    sequence_id=email_sequence.id, lead_id=verified_leads[0].id, step_no=2,
                    channel=m.ChannelType.EMAIL, template="t", status=status,
                    sender_ref=f"smtp:{box.id}", sent_at=now - timedelta(days=day)))
        db_session.commit()
    return add


def _limit(db, box, now=NOW, **kwargs):
    return svc.warmup_limits(db, [box], now, **kwargs)[box.id]


@pytest.mark.parametrize("earlier,limit", [
    (0, 10), (2, 10), (3, 15), (6, 15), (7, 20), (19, 20), (20, 50), (40, 50)])
def test_the_limit_follows_the_sending_day(db_session, verified_strategy, sent_on, earlier, limit):
    box = _smtp(db_session, verified_strategy, daily_limit=50)
    sent_on(box, range(1, earlier + 1), count=2)       # two emails are still one day
    sent_on(box, [0], count=3)                         # today is not an earlier day
    assert svc.sending_days_used(db_session, [box.id], NOW) == {box.id: earlier}
    assert _limit(db_session, box) == limit


def test_the_owners_lower_limit_always_wins(db_session, verified_strategy, sent_on):
    box = _smtp(db_session, verified_strategy, daily_limit=4)
    assert _limit(db_session, box) == 4
    sent_on(box, range(1, 30))
    assert _limit(db_session, box) == 4


def test_an_idle_mailbox_does_not_climb(db_session, verified_strategy, sent_on):
    box = _smtp(db_session, verified_strategy, daily_limit=50,
                created_at=NOW - timedelta(days=200))
    sent_on(box, [150, 151])
    assert _limit(db_session, box) == 10


def test_an_email_that_bounced_later_was_still_sent(db_session, verified_strategy, sent_on):
    box = _smtp(db_session, verified_strategy, daily_limit=50)
    sent_on(box, [1, 2, 3], status=m.MessageStatus.BOUNCED)
    assert _limit(db_session, box) == 15


def test_days_turn_at_the_midnight_sends_today_uses(db_session, verified_strategy, sent_on):
    box = _smtp(db_session, verified_strategy)
    midnight = NOW.replace(hour=0)
    sent_on(box, [0], now=midnight - timedelta(seconds=1))
    sent_on(box, [0], now=midnight)
    assert svc.sending_days_used(db_session, [box.id], NOW) == {box.id: 1}
    assert svc.sends_today(db_session, box.id, NOW) == 1


def test_a_pool_is_one_query_and_mailboxes_do_not_mix(db_session, verified_strategy, sent_on):
    boxes = [_smtp(db_session, verified_strategy, f"b{i}", daily_limit=50) for i in range(6)]
    sent_on(boxes[0], range(1, 9))
    statements = []

    def count(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    bind = db_session.get_bind()
    ids = [box.id for box in boxes]
    event.listen(bind, "before_cursor_execute", count)
    try:
        limits = svc.warmup_limits(db_session, boxes, NOW)
    finally:
        event.remove(bind, "before_cursor_execute", count)
    assert [limits[i] for i in ids] == [20, 10, 10, 10, 10, 10]
    assert len([s for s in statements if "messages" in s]) == 1


class TestSunday:
    def test_a_mailbox_in_the_ramp_rests_and_a_long_used_one_does_not(
            self, db_session, verified_strategy, sent_on):
        new = _smtp(db_session, verified_strategy, "new")
        old = _smtp(db_session, verified_strategy, "old", daily_limit=25)
        sent_on(old, range(1, 22), now=SUNDAY)
        assert _limit(db_session, new, SUNDAY) == 0 and _limit(db_session, old, SUNDAY) == 25
        assert _limit(db_session, new, SUNDAY - timedelta(days=1)) == 10      # Saturday
        assert _limit(db_session, new, SUNDAY + timedelta(days=1)) == 10      # Monday
        assert svc.pick_account(db_session, new.user_id, now=SUNDAY) == old

    def test_sunday_is_the_utc_day(self, db_session, verified_strategy):
        box = _smtp(db_session, verified_strategy)
        west = timezone(timedelta(hours=-7))
        assert _limit(db_session, box, datetime(2026, 8, 15, 18, 0, tzinfo=west)) == 0
        assert _limit(db_session, box, datetime(2026, 8, 16, 18, 0, tzinfo=west)) == 10

    def test_it_defers_and_never_uses_gmail(
            self, db_session, fake_claude, wired, fake_channel, email_sequence,  # noqa: F811
            verified_leads, verified_strategy, gmail_account, monkeypatch):
        from app.workers import outreach_tasks

        _smtp(db_session, verified_strategy)
        monkeypatch.setattr(outreach_tasks.engine, "in_send_window", lambda *_a, **_k: True)
        msg = _enroll(db_session, email_sequence)[0]
        assert wired.send_message_impl(db_session, msg.id, now=SUNDAY) == "deferred_cap"
        db_session.refresh(msg)
        assert wired.used == [] and fake_channel.sent == []
        assert msg.status is m.MessageStatus.SCHEDULED and msg.sender_ref is None
        assert msg.scheduled_at.replace(tzinfo=timezone.utc).date() > SUNDAY.date()
        assert why_reasons.message_reason(msg.error, "scheduled") == "mailbox_pool_unavailable"
        assert "Sunday" in msg.error

    def test_pages_do_not_call_it_broken(self, db_session, verified_strategy, monkeypatch):
        from app.services import doctor_fixes

        monkeypatch.setattr(svc, "_now", lambda: SUNDAY)
        box = _smtp(db_session, verified_strategy)
        assert mailbox_plan.connected_mailboxes(db_session, box.user_id)[0]["daily"] == 10
        user = db_session.get(m.User, box.user_id)
        assert doctor_fixes._fix_smtp_pool(db_session, user)["active_but_capped"] == []
        assert svc.pick_account(db_session, box.user_id) is None              # but it sends nothing

    def test_a_proposed_time_sees_the_sunday(self, db_session, verified_strategy):
        _smtp(db_session, verified_strategy)
        assert lead_send_slot.mailbox_room(db_session, verified_strategy, SUNDAY, now=NOW) == 0
        monday = SUNDAY + timedelta(days=1)
        assert lead_send_slot.mailbox_room(db_session, verified_strategy, monday, now=NOW) == 10
