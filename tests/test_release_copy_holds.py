"""Editing a step's brief releases the messages a copy guard held for it.

Spec: docs/features/sender-match-guard.md, "Editing the brief releases what it
held". The case that must never happen is the last one in TestWhatStaysPut: a
follow-up pulled forward to today would write to one person twice.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import generated_copy_guard as guard
from app.services import sequence_admin

# Far in the future on purpose: the route tests below reach release_copy_holds
# with the real clock, and it only moves messages due LATER than that. With a
# near date LATER fell into the past the next day and one of them failed (M-69).
NOW = datetime(2099, 12, 22, 15, 0, tzinfo=timezone.utc)
LATER = NOW + timedelta(hours=20)
MISMATCH = guard.SENDER_MATCH_ERROR_PREFIX + "signed with another name"


@pytest.fixture
def queue(db_session, email_sequence):
    """Returns add(error, step_no, status) -> a message due LATER."""
    count = 0

    def add(error, *, step_no=1, status=m.MessageStatus.SCHEDULED):
        nonlocal count
        count += 1
        lead = m.Lead(strategy_id=email_sequence.strategy_id, source="apollo",
                      external_id=f"hold-{count}", full_name="Sample Person",
                      email=f"hold{count}@example.com", status=m.LeadStatus.VERIFIED)
        db_session.add(lead)
        db_session.flush()
        message = m.Message(sequence_id=email_sequence.id, lead_id=lead.id,
                            channel=m.ChannelType.EMAIL, step_no=step_no, template="brief",
                            status=status, scheduled_at=LATER, error=error)
        db_session.add(message)
        db_session.commit()
        return message.id
    return add


def _at(db_session, message_id) -> datetime:
    db_session.expire_all()
    value = db_session.get(m.Message, message_id).scheduled_at
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@pytest.mark.parametrize("prefix", [
    guard.ATTACHMENT_ERROR_PREFIX, guard.RESEARCH_ERROR_PREFIX, guard.SIGNOFF_ERROR_PREFIX,
    guard.PLACEHOLDER_ERROR_PREFIX, guard.SENDER_MATCH_ERROR_PREFIX])
def test_every_hold_whose_remedy_is_the_brief_is_released(
        db_session, email_sequence, queue, prefix):
    held = queue(prefix + "why")
    assert sequence_admin.release_copy_holds(db_session, email_sequence.id, 1, now=NOW) == 1
    db_session.commit()
    assert _at(db_session, held) == NOW
    row = db_session.get(m.Message, held)
    assert row.error is None and row.status is m.MessageStatus.SCHEDULED


class TestWhatStaysPut:
    @pytest.mark.parametrize("error", [None, "daily sending limit: used up",
                                       "daily_send_approval: waiting"])
    def test_a_message_waiting_for_any_other_reason(
            self, db_session, email_sequence, queue, error):
        waiting = queue(error)
        assert sequence_admin.release_copy_holds(
            db_session, email_sequence.id, 1, now=NOW) == 0
        assert _at(db_session, waiting) == LATER

    def test_a_hold_on_another_step(self, db_session, email_sequence, queue):
        other = queue(MISMATCH, step_no=2)
        assert sequence_admin.release_copy_holds(
            db_session, email_sequence.id, 1, now=NOW) == 0
        assert _at(db_session, other) == LATER

    def test_a_message_that_is_not_queued(self, db_session, email_sequence, queue):
        queue(MISMATCH, status=m.MessageStatus.CANCELLED)
        assert sequence_admin.release_copy_holds(
            db_session, email_sequence.id, 1, now=NOW) == 0

    def test_a_follow_up_waiting_for_its_own_date(
            self, client, db_session, email_sequence, queue):
        held, follow_up = queue(MISMATCH, step_no=2), queue(None, step_no=2)
        r = client.patch(f"/sequences/{email_sequence.id}/steps/2",
                         json={"template": "Sign with the sender's own name."})
        assert r.status_code == 200, r.text
        assert _at(db_session, follow_up) == LATER
        assert db_session.get(m.Message, held).error is None


def test_saving_only_the_delay_releases_nothing(client, db_session, email_sequence, queue):
    held = queue(MISMATCH, step_no=2)
    r = client.patch(f"/sequences/{email_sequence.id}/steps/2", json={"delay_days": 4})
    assert r.status_code == 200, r.text
    assert db_session.get(m.Message, held).error == MISMATCH
