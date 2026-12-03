"""sequence-campaign-duration: an optional "run for N days, then stop"
duration on a sequence.

WHY THIS EXISTS
    GAP-LV-15 noted that nothing in app/, scripts/ or frontend/src ever
    writes `SequenceStatus.PAUSED` or `COMPLETED` -- the GAP-LV-08 gate
    (STOPPED_SEQUENCE_STATUSES) is honoured but unreachable. This gives it
    its first automatic writer: a sequence given a campaign end date is
    marked COMPLETED once that date passes, by the `end_expired_campaigns`
    beat sweep. It deliberately reuses the existing gate rather than
    inventing a new one -- no send-path code changes (R-L1).

    This is a ONE-WAY automatic stop, not a manual pause/resume control.
    GAP-LV-15's own question (is a resumable per-sequence pause wanted) is
    still open and is not what this file is about.

Offline and deterministic (R-G6): SQLite session fixture, no network, no
wall-clock sleeps -- every check passes an explicit `now` or sets the column
directly.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import sequence_admin
from app.services import sequence_engine as engine
from app.workers.outreach_tasks import send_message_impl
from tests.conftest import NOW
from tests.test_sequence_status_gate import _sequence


def _future(days: int = 30) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


def _past(days: int = 1) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


class TestCreate:
    def test_duration_days_sets_campaign_ends_at(self, client, verified_strategy):
        resp = client.post(
            f"/strategies/{verified_strategy.id}/sequences",
            json={"name": "30-day push", "channel": "email",
                  "steps": [{"step_no": 1, "template": "Hi"}],
                  "campaign_duration_days": 30},
        )
        assert resp.status_code == 201, resp.text
        ends_at = resp.json()["campaign_ends_at"]
        assert ends_at is not None
        parsed = datetime.fromisoformat(ends_at)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        delta = parsed - datetime.now(timezone.utc)
        assert timedelta(days=29) <= delta <= timedelta(days=30)

    def test_no_duration_leaves_it_unset(self, client, verified_strategy):
        resp = client.post(
            f"/strategies/{verified_strategy.id}/sequences",
            json={"name": "No limit", "channel": "email",
                  "steps": [{"step_no": 1, "template": "Hi"}]},
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["campaign_ends_at"] is None


class TestActivation:
    def test_enroll_sets_deadline_once_if_unset(
        self, client, db_session, email_sequence, verified_leads, gmail_account, fake_claude,
    ):
        resp = client.post(f"/sequences/{email_sequence.id}/enroll",
                           json={"campaign_duration_days": 14})
        assert resp.status_code == 202, resp.text
        db_session.refresh(email_sequence)
        assert email_sequence.campaign_ends_at is not None

    def test_enroll_does_not_overwrite_an_existing_deadline(
        self, client, db_session, email_sequence, verified_leads, gmail_account, fake_claude,
    ):
        fixed = _future(5)
        email_sequence.campaign_ends_at = fixed
        db_session.commit()
        resp = client.post(f"/sequences/{email_sequence.id}/enroll",
                           json={"campaign_duration_days": 30})
        assert resp.status_code == 202, resp.text
        db_session.refresh(email_sequence)
        stored = email_sequence.campaign_ends_at
        if stored.tzinfo is None:
            stored = stored.replace(tzinfo=timezone.utc)
        assert stored == fixed

    def test_cannot_activate_past_its_own_deadline(
        self, client, db_session, email_sequence, verified_leads, gmail_account, fake_claude,
    ):
        email_sequence.campaign_ends_at = _past()
        db_session.commit()
        resp = client.post(f"/sequences/{email_sequence.id}/enroll", json={})
        assert resp.status_code == 409, resp.text
        assert "campaign window ended" in resp.json()["detail"]


class TestExpirySweep:
    def test_active_past_deadline_becomes_completed(self, db_session):
        seq = _sequence(db_session, m.SequenceStatus.ACTIVE)
        seq.campaign_ends_at = _past()
        db_session.commit()
        result = sequence_admin.end_expired_campaigns(db_session)
        db_session.refresh(seq)
        assert seq.status is m.SequenceStatus.COMPLETED
        assert result["ended"] == 1
        assert str(seq.id) in result["sequence_ids"]

    def test_draft_past_deadline_is_untouched(self, db_session):
        seq = _sequence(db_session, m.SequenceStatus.DRAFT)
        seq.campaign_ends_at = _past()
        db_session.commit()
        sequence_admin.end_expired_campaigns(db_session)
        db_session.refresh(seq)
        assert seq.status is m.SequenceStatus.DRAFT

    def test_no_deadline_is_untouched(self, db_session):
        seq = _sequence(db_session, m.SequenceStatus.ACTIVE)
        assert seq.campaign_ends_at is None
        sequence_admin.end_expired_campaigns(db_session)
        db_session.refresh(seq)
        assert seq.status is m.SequenceStatus.ACTIVE

    def test_active_not_yet_past_deadline_is_untouched(self, db_session):
        seq = _sequence(db_session, m.SequenceStatus.ACTIVE)
        seq.campaign_ends_at = _future()
        db_session.commit()
        sequence_admin.end_expired_campaigns(db_session)
        db_session.refresh(seq)
        assert seq.status is m.SequenceStatus.ACTIVE

    @pytest.mark.parametrize("status", [m.SequenceStatus.COMPLETED, m.SequenceStatus.PAUSED])
    def test_already_stopped_is_untouched(self, db_session, status):
        seq = _sequence(db_session, status)
        seq.campaign_ends_at = _past()
        db_session.commit()
        result = sequence_admin.end_expired_campaigns(db_session)
        assert result["ended"] == 0

    def test_enroll_after_sweep_raises_sequence_stopped(self, db_session):
        seq = _sequence(db_session, m.SequenceStatus.ACTIVE)
        seq.campaign_ends_at = _past()
        db_session.commit()
        sequence_admin.end_expired_campaigns(db_session)
        db_session.refresh(seq)
        with pytest.raises(engine.SequenceStopped):
            engine.enroll_leads(db_session, seq)

    def test_send_after_sweep_returns_sequence_completed(
        self, db_session, email_sequence, verified_leads, gmail_account, fake_claude,
        fake_channel,
    ):
        count = engine.enroll_leads(db_session, email_sequence, now=NOW)
        assert count == 3
        email_sequence.campaign_ends_at = _past()
        db_session.commit()
        sequence_admin.end_expired_campaigns(db_session)
        db_session.refresh(email_sequence)
        assert email_sequence.status is m.SequenceStatus.COMPLETED
        msg = db_session.execute(
            select(m.Message).where(m.Message.sequence_id == email_sequence.id,
                                    m.Message.status == m.MessageStatus.SCHEDULED)
        ).scalars().first()
        assert msg is not None
        result = send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW)
        assert result == "sequence_completed"
