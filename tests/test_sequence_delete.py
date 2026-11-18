"""`app/services/sequence_admin.delete_sequence`: the cascade and its guards.

WHY THIS FILE EXISTS
    GAP-LV-06 left three `active` "Outreach" sequences on one strategy, all
    enrolling the same lead, and NOTHING in the product could remove one:
    `app/api/sequences.py` had no DELETE route, the connector had no tool, and
    no script did it. Deleting is therefore new, destructive behaviour and the
    guards are the whole point of the module.

WHAT THE GUARDS PROTECT
    1. Sent mail. `messages` cascades from `sequences`, so deleting a sequence
       that has sent would destroy the record of what was mailed, to whom and
       when -- what an unsubscribe complaint or a CAN-SPAM question is
       answered from. Refused, with "pause it instead".
    2. Autopilot. It stores a sequence id per channel in
       `AutopilotLaunch.sequences_json` and reads it back with
       `db.get(Sequence, ...)` WITHOUT a None check, so deleting a tracked
       sequence would crash that strategy's next sweep. The id is cleared
       first.

Offline and deterministic (R-G6): SQLite session fixture, no network.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import sequence_admin

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def _world(db, *, steps: int = 2):
    user = m.User(email="owner@leadpilot.dev", email_verified=True)
    db.add(user)
    db.flush()
    product = m.Product(user=user, name="P", description="p", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS)
    db.add(strategy)
    db.flush()
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                          name="Outreach", status=m.SequenceStatus.ACTIVE)
    db.add(sequence)
    db.flush()
    for i in range(1, steps + 1):
        db.add(m.SequenceStep(sequence_id=sequence.id, step_no=i, template="brief",
                              variant="A", delay_days=0 if i == 1 else 2))
    lead = m.Lead(strategy_id=strategy.id, source="apollo", full_name="A Lead",
                  company="Co", email="lead@example.com",
                  status=m.LeadStatus.VERIFIED)
    db.add(lead)
    db.commit()
    return strategy, sequence, lead


def _enroll(db, sequence, lead):
    row = m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id,
                               status=m.EnrollmentStatus.ACTIVE, current_step=1)
    db.add(row)
    db.commit()
    return row


def _message(db, sequence, lead, *, sent: bool, status=m.MessageStatus.SCHEDULED):
    row = m.Message(sequence_id=sequence.id, lead_id=lead.id,
                    channel=m.ChannelType.EMAIL, step_no=1, template="brief",
                    subject="Hi", body="body", status=status,
                    sent_at=NOW if sent else None)
    db.add(row)
    db.commit()
    return row


class TestTheCascade:
    def test_it_deletes_the_sequence_and_everything_hanging_off_it(
            self, db_session) -> None:
        _, sequence, lead = _world(db_session)
        _enroll(db_session, sequence, lead)
        _message(db_session, sequence, lead, sent=False)
        sequence_id = sequence.id

        summary = sequence_admin.delete_sequence(db_session, sequence)

        assert db_session.get(m.Sequence, sequence_id) is None
        assert summary["steps_deleted"] == 2
        assert summary["enrollments_deleted"] == 1
        assert summary["messages_deleted"] == 1
        for model in (m.SequenceStep, m.SequenceEnrollment, m.Message):
            left = db_session.execute(
                select(model.id).where(model.sequence_id == sequence_id)).all()
            assert left == [], f"{model.__name__} rows survived the cascade"

    def test_the_lead_itself_is_not_deleted(self, db_session) -> None:
        """Removing a cadence must not remove the prospect."""
        _, sequence, lead = _world(db_session)
        _enroll(db_session, sequence, lead)
        lead_id = lead.id
        sequence_admin.delete_sequence(db_session, sequence)
        assert db_session.get(m.Lead, lead_id) is not None

    def test_the_summary_names_what_went(self, db_session) -> None:
        _, sequence, _ = _world(db_session, steps=1)
        summary = sequence_admin.delete_sequence(db_session, sequence)
        assert summary["name"] == "Outreach"
        assert summary["channel"] == "email"
        assert summary["status"] == "active"


class TestTheSentMailGuard:
    def test_a_sequence_that_has_sent_is_refused(self, db_session) -> None:
        _, sequence, lead = _world(db_session)
        _message(db_session, sequence, lead, sent=True, status=m.MessageStatus.SENT)
        sequence_id = sequence.id

        with pytest.raises(sequence_admin.SequenceHasSentMail) as caught:
            sequence_admin.delete_sequence(db_session, sequence)

        assert caught.value.sent == 1
        assert "Pause it instead" in str(caught.value)
        db_session.expire_all()
        assert db_session.get(m.Sequence, sequence_id) is not None, (
            "a refusal must change nothing")

    def test_sent_then_bounced_still_counts_as_sent(self, db_session) -> None:
        """`sent_at`, not `status`, is the test: a bounced message is still
        mail that left the building, and its row is still the record."""
        _, sequence, lead = _world(db_session)
        _message(db_session, sequence, lead, sent=True, status=m.MessageStatus.BOUNCED)
        with pytest.raises(sequence_admin.SequenceHasSentMail):
            sequence_admin.delete_sequence(db_session, sequence)

    @pytest.mark.parametrize("status", [m.MessageStatus.SCHEDULED,
                                        m.MessageStatus.CANCELLED,
                                        m.MessageStatus.FAILED],
                             ids=["scheduled", "cancelled", "failed"])
    def test_messages_that_never_left_do_not_block(self, db_session, status) -> None:
        """The GAP-LV-06 case exactly: all three duplicates' messages were
        `cancelled` with `sent_at` null, so nothing of record is lost."""
        _, sequence, lead = _world(db_session)
        _message(db_session, sequence, lead, sent=False, status=status)
        summary = sequence_admin.delete_sequence(db_session, sequence)
        assert summary["messages_deleted"] == 1


class TestTheAutopilotGuard:
    def test_the_id_is_cleared_from_autopilot_before_the_delete(
            self, db_session) -> None:
        """Autopilot resolves this id with db.get() and uses the result with
        no None check, so a dangling id crashes its next sweep."""
        strategy, sequence, _ = _world(db_session)
        launch = m.AutopilotLaunch(
            strategy_id=strategy.id, enabled=True, state="launched",
            channels_json={}, notified_json={},
            sequences_json={"email": str(sequence.id), "linkedin": "other-id"})
        db_session.add(launch)
        db_session.commit()

        summary = sequence_admin.delete_sequence(db_session, sequence)

        db_session.expire_all()
        remaining = db_session.get(m.AutopilotLaunch, launch.id).sequences_json
        assert "email" not in remaining, "a dangling id would crash the sweep"
        assert remaining.get("linkedin") == "other-id", "other channels untouched"
        assert summary["autopilot_channels_cleared"] == ["email"]

    def test_an_untracked_sequence_clears_nothing(self, db_session) -> None:
        strategy, sequence, _ = _world(db_session)
        launch = m.AutopilotLaunch(
            strategy_id=strategy.id, enabled=True, state="launched",
            channels_json={}, notified_json={},
            sequences_json={"email": "some-other-sequence"})
        db_session.add(launch)
        db_session.commit()

        summary = sequence_admin.delete_sequence(db_session, sequence)

        db_session.expire_all()
        assert summary["autopilot_channels_cleared"] == []
        assert db_session.get(m.AutopilotLaunch, launch.id).sequences_json == {
            "email": "some-other-sequence"}


class TestCommitControl:
    def test_commit_false_leaves_it_to_the_caller(self, db_session) -> None:
        _, sequence, _ = _world(db_session)
        sequence_id = sequence.id
        sequence_admin.delete_sequence(db_session, sequence, commit=False)
        db_session.rollback()
        assert db_session.get(m.Sequence, sequence_id) is not None, (
            "commit=False must be rollback-able")
