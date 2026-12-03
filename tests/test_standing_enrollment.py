"""Standing sequence (docs/features/standing-sequence.md).

Founder requirement: "I create ONE sequence ONE time; from then on every
newly verified lead of that strategy is automatically enrolled into that
sequence, for a month."

Pinned here, offline and deterministic (R-G6: SQLite session, FakeClaude, an
explicit `now`, no network):

  * a newly verified lead is enrolled and its step-1 message is scheduled;
  * a second run enrols nothing new;
  * a lead already in ANOTHER sequence of the strategy is left alone;
  * the outreach_segment caps hold leads back and a later run reaches them;
  * a stopped or expired sequence, a paused campaign and a missing or stale
    lawful-basis confirmation each return a reason and enrol nothing;
  * the confirmation is required and recorded at switch-on (LEGAL GUARD,
    same shape as the Autopilot opt-in), on creation and on PATCH;
  * one standing sequence per strategy per channel;
  * another account's strategy or sequence answers 404 (R-C4);
  * the finalize stage calls it, and its failure never fails the stage.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import sequence_engine as engine
from app.services import standing_enrollment as standing
from app.services import system_settings
from app.workers import lead_tasks
from tests.conftest import NOW, auth_headers


def _stand(db, sequence, user):
    """Switch auto-enrol on with the CURRENT confirmation, as a person would."""
    return standing.set_auto_enroll(
        db, sequence, enabled=True, confirmed=True, text_version=standing.VERSION,
        actor_id=user.id, owner_id=user.id, now=NOW)


def _enrollments(db, sequence):
    return db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.sequence_id == sequence.id)).scalars().all()


def _second_sequence(db, strategy, *, channel=m.ChannelType.EMAIL, name="Second"):
    seq = m.Sequence(strategy_id=strategy.id, channel=channel, name=name,
                     status=m.SequenceStatus.ACTIVE)
    db.add(seq)
    db.flush()
    db.add(m.SequenceStep(sequence_id=seq.id, step_no=1, template="Brief", delay_days=0))
    db.commit()
    return seq


def _other_tenant(db):
    """Another account with its own strategy and sequence."""
    other = m.User(email="other@leadpilot.dev", email_verified=True)
    db.add(other)
    db.flush()
    product = m.Product(user_id=other.id, name="Other product", description="x",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=m.StrategyStatus.VERIFIED)
    db.add(strategy)
    db.flush()
    seq = _second_sequence(db, strategy, name="Theirs")
    return other, strategy, seq


CONFIRM = {"auto_enroll": True, "auto_enroll_confirmed": True}


def _confirm_body():
    return {**CONFIRM, "auto_enroll_text_version": standing.VERSION}


@pytest.fixture()
def standing_sequence(db_session, email_sequence, test_user, gmail_account, fake_claude):
    _stand(db_session, email_sequence, test_user)
    return email_sequence


class TestEnrollNewLeads:
    def test_verified_leads_are_enrolled_and_step_one_is_scheduled(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result == {"sequence_id": str(standing_sequence.id), "enrolled": 3,
                          "held_back": 0, "reason": None}
        rows = _enrollments(db_session, standing_sequence)
        assert {e.lead_id for e in rows} == {lead.id for lead in verified_leads}
        assert all(e.status is m.EnrollmentStatus.ACTIVE for e in rows)
        messages = db_session.execute(select(m.Message).where(
            m.Message.sequence_id == standing_sequence.id)).scalars().all()
        assert len(messages) == 3
        assert {msg.lead_id for msg in messages} == {lead.id for lead in verified_leads}
        assert all(msg.step_no == 1 and msg.status is m.MessageStatus.SCHEDULED
                   and msg.scheduled_at is not None for msg in messages)

    def test_has_standing_sequence(self, db_session, verified_strategy, email_sequence,
                                   test_user, gmail_account, fake_claude):
        assert standing.has_standing_sequence(db_session, verified_strategy.id) is False
        _stand(db_session, email_sequence, test_user)
        assert standing.has_standing_sequence(db_session, verified_strategy.id) is True

    def test_a_second_run_enrols_nothing_new(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        again = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert again["enrolled"] == 0 and again["held_back"] == 0
        assert again["reason"] == "no_new_leads"
        assert len(_enrollments(db_session, standing_sequence)) == 3
        assert len(db_session.execute(select(m.Message)).scalars().all()) == 3

    def test_a_lead_in_another_sequence_of_the_strategy_is_skipped(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        other = _second_sequence(db_session, verified_strategy)
        taken = verified_leads[0]
        assert engine.enroll_leads(db_session, other, now=NOW, lead_ids=[taken.id]) == 1

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 2
        assert taken.id not in {e.lead_id for e in _enrollments(db_session, standing_sequence)}

    def test_only_verified_leads_are_enrolled(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        verified_leads[0].status = m.LeadStatus.FLAGGED
        verified_leads[1].status = m.LeadStatus.DROPPED
        db_session.commit()

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 1
        assert [e.lead_id for e in _enrollments(db_session, standing_sequence)] == [
            verified_leads[2].id]

    def test_another_strategys_leads_are_never_enrolled(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        _, their_strategy, _ = _other_tenant(db_session)
        theirs = m.Lead(strategy_id=their_strategy.id, source="apollo", external_id="T1",
                        full_name="Their Lead", title="Owner", company="Their Co",
                        email="lead@their-co.example.com", status=m.LeadStatus.VERIFIED)
        db_session.add(theirs)
        db_session.commit()

        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert theirs.id not in {e.lead_id for e in _enrollments(db_session, standing_sequence)}
        assert standing.enroll_new_leads(db_session, their_strategy, now=NOW) == {
            "sequence_id": None, "enrolled": 0, "held_back": 0,
            "reason": "no_standing_sequence"}

    def test_caps_hold_leads_back_and_a_later_run_reaches_them(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        system_settings.set(db_session, "outreach_segment_max_recipients", 2)

        first = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        assert (first["enrolled"], first["held_back"], first["reason"]) == (2, 1, None)
        assert len(_enrollments(db_session, standing_sequence)) == 2

        second = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        assert (second["enrolled"], second["held_back"]) == (1, 0)
        assert {e.lead_id for e in _enrollments(db_session, standing_sequence)} == {
            lead.id for lead in verified_leads}

    def test_the_per_employer_cap_applies(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        for lead in verified_leads:
            lead.company = "Same Employer Inc"
        db_session.commit()
        system_settings.set(db_session, "outreach_max_contacts_per_company", 1)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert (result["enrolled"], result["held_back"]) == (1, 2)

    def test_a_suppressed_lead_does_not_take_a_capped_place(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        """A lead enrolment would refuse anyway must not occupy the segment,
        or it would be re-chosen on every run and starve the rest for ever."""
        system_settings.set(db_session, "outreach_segment_max_recipients", 1)
        blocked = verified_leads[0]
        blocked.fpta_overall = 99                       # ranked first if eligible
        db_session.add(m.SuppressionEntry(email=blocked.email, reason="unsubscribed"))
        db_session.commit()

        first = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        second = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert first["enrolled"] == 1 and second["enrolled"] == 1
        assert blocked.id not in {e.lead_id
                                  for e in _enrollments(db_session, standing_sequence)}

    def test_a_draft_standing_sequence_is_activated_by_its_first_enrolment(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        standing_sequence.status = m.SequenceStatus.DRAFT
        db_session.commit()

        assert standing.enroll_new_leads(db_session, verified_strategy, now=NOW)["enrolled"] == 3
        db_session.refresh(standing_sequence)
        assert standing_sequence.status is m.SequenceStatus.ACTIVE


class TestRefusalsReturnAReason:
    @pytest.mark.parametrize("status", [m.SequenceStatus.PAUSED, m.SequenceStatus.COMPLETED])
    def test_a_stopped_sequence(self, db_session, verified_strategy, standing_sequence,
                                verified_leads, status):
        standing_sequence.status = status
        db_session.commit()

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result == {"sequence_id": str(standing_sequence.id), "enrolled": 0,
                          "held_back": 0, "reason": f"sequence_{status.value}"}
        assert _enrollments(db_session, standing_sequence) == []

    def test_an_expired_sequence_the_sweep_has_not_completed_yet(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        standing_sequence.campaign_ends_at = NOW - timedelta(minutes=1)
        db_session.commit()

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 0 and result["reason"] == "campaign_ended"
        assert _enrollments(db_session, standing_sequence) == []

    def test_a_sequence_inside_its_month_still_enrols(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        # Wall clock, not the fixed NOW: the launch gate this goes through
        # (_launch_checks) compares the deadline with the real time.
        standing_sequence.campaign_ends_at = datetime.now(timezone.utc) + timedelta(days=30)
        db_session.commit()
        assert standing.enroll_new_leads(db_session, verified_strategy, now=NOW)["enrolled"] == 3

    def test_a_missing_confirmation_enrols_nothing(
            self, db_session, verified_strategy, email_sequence, verified_leads,
            gmail_account, fake_claude):
        # The flag alone, as a hand-edited row or a bug would leave it.
        email_sequence.auto_enroll = True
        db_session.commit()

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 0 and result["reason"] == "confirmation_missing"
        assert _enrollments(db_session, email_sequence) == []

    def test_a_stale_confirmation_enrols_nothing(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        """The text changed after the person confirmed: stop until they
        confirm the current one, as Autopilot pauses."""
        monkeypatch.setattr(standing, "VERSION", "standing-lawful-basis-9999-01-01")

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 0 and result["reason"] == "confirmation_stale"
        assert _enrollments(db_session, standing_sequence) == []

    def test_a_paused_campaign(self, db_session, verified_strategy, standing_sequence,
                               verified_leads):
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 0 and result["reason"] == "campaign_paused"
        assert _enrollments(db_session, standing_sequence) == []

    def test_a_refused_launch_gate_is_not_bypassed(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        """The strategy lost its VERIFIED status: the same gate a person
        pressing Launch meets refuses, and nothing is enrolled."""
        verified_strategy.status = m.StrategyStatus.NEEDS_HUMAN_REVIEW
        db_session.commit()

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 0
        assert result["reason"].startswith("launch_refused")
        assert _enrollments(db_session, standing_sequence) == []


class TestSwitchingItOn:
    def test_the_confirmation_is_stored_and_audited(
            self, db_session, email_sequence, test_user, standing_sequence):
        assert email_sequence.auto_enroll is True
        assert email_sequence.auto_enroll_confirmed_by_user_id == test_user.id
        assert email_sequence.auto_enroll_confirmed_at is not None
        assert email_sequence.auto_enroll_text_version == standing.VERSION
        assert email_sequence.auto_enroll_confirmed_text == standing.TEXT
        audit = db_session.execute(select(m.ComplianceAuditLog).where(
            m.ComplianceAuditLog.decision == standing.AUDIT_ON)).scalars().all()
        assert len(audit) == 1
        assert audit[0].checks_json["sequence_id"] == str(email_sequence.id)
        assert audit[0].checks_json["text"] == standing.TEXT
        events = db_session.execute(select(m.SecurityAuditEvent).where(
            m.SecurityAuditEvent.action == standing.SECURITY_ON)).scalars().all()
        assert len(events) == 1

    @pytest.mark.parametrize("confirmed, version", [
        (False, None), (None, None), (True, None), (True, "an-old-version")])
    def test_without_the_current_confirmation_it_is_refused(
            self, db_session, email_sequence, test_user, confirmed, version):
        with pytest.raises(standing.ConfirmationRequired):
            standing.set_auto_enroll(
                db_session, email_sequence, enabled=True, confirmed=confirmed,
                text_version=version, actor_id=test_user.id, owner_id=test_user.id, now=NOW)
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False

    def test_a_second_standing_sequence_on_the_channel_is_refused(
            self, db_session, verified_strategy, standing_sequence, test_user):
        second = _second_sequence(db_session, verified_strategy)
        with pytest.raises(standing.StandingSequenceExists):
            _stand(db_session, second, test_user)
        db_session.refresh(second)
        assert second.auto_enroll is False

    def test_another_channel_may_have_its_own(
            self, db_session, verified_strategy, standing_sequence, test_user):
        linkedin = _second_sequence(db_session, verified_strategy,
                                    channel=m.ChannelType.LINKEDIN)
        _stand(db_session, linkedin, test_user)
        assert linkedin.auto_enroll is True

    def test_switching_off_stops_enrolment_and_is_audited(
            self, db_session, verified_strategy, standing_sequence, verified_leads, test_user):
        standing.set_auto_enroll(db_session, standing_sequence, enabled=False,
                                 actor_id=test_user.id, owner_id=test_user.id, now=NOW)

        assert standing_sequence.auto_enroll is False
        assert standing.has_standing_sequence(db_session, verified_strategy.id) is False
        assert standing.enroll_new_leads(db_session, verified_strategy, now=NOW)[
            "reason"] == "no_standing_sequence"
        assert db_session.execute(select(m.ComplianceAuditLog).where(
            m.ComplianceAuditLog.decision == standing.AUDIT_OFF)).scalars().all()

    def test_a_win_back_sequence_cannot_be_a_standing_one(
            self, db_session, email_sequence, test_user):
        email_sequence.audience = "customers"
        db_session.commit()
        with pytest.raises(standing.StandingUnavailable):
            _stand(db_session, email_sequence, test_user)


class TestRoutes:
    def _create(self, client, strategy, **extra):
        return client.post(f"/strategies/{strategy.id}/sequences", json={
            "name": "Standing", "channel": "email",
            "steps": [{"step_no": 1, "template": "Hi", "delay_days": 0}], **extra})

    def test_the_text_is_served(self, client):
        r = client.get("/launch/standing-lawful-basis")
        assert r.status_code == 200
        assert r.json() == {"version": standing.VERSION, "text": standing.TEXT}

    def test_create_defaults_to_off(self, client, verified_strategy):
        r = self._create(client, verified_strategy)
        assert r.status_code == 201, r.text
        assert r.json()["auto_enroll"] is False

    def test_create_with_auto_enroll_and_a_month(self, client, db_session, verified_strategy,
                                                 test_user):
        r = self._create(client, verified_strategy, campaign_duration_days=30,
                         **_confirm_body())
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["auto_enroll"] is True and body["campaign_ends_at"] is not None
        seq = db_session.get(m.Sequence, uuid.UUID(body["id"]))
        assert seq.auto_enroll_text_version == standing.VERSION
        assert seq.auto_enroll_confirmed_by_user_id == test_user.id

    def test_create_without_the_confirmation_is_422_and_creates_nothing(
            self, client, db_session, verified_strategy):
        r = self._create(client, verified_strategy, auto_enroll=True)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "standing_confirmation_required"
        assert db_session.execute(select(m.Sequence)).scalars().all() == []

    def test_create_a_second_one_is_409_and_creates_nothing(
            self, client, db_session, verified_strategy, standing_sequence):
        r = self._create(client, verified_strategy, **_confirm_body())
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "standing_sequence_exists"
        assert len(db_session.execute(select(m.Sequence)).scalars().all()) == 1

    def test_patch_switches_it_on_and_off(self, client, db_session, email_sequence):
        on = client.patch(f"/sequences/{email_sequence.id}", json=_confirm_body())
        assert on.status_code == 200, on.text
        assert on.json()["auto_enroll"] is True
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is True

        off = client.patch(f"/sequences/{email_sequence.id}", json={"auto_enroll": False})
        assert off.status_code == 200, off.text
        assert off.json()["auto_enroll"] is False

    def test_patch_without_the_confirmation_is_422(self, client, db_session, email_sequence):
        r = client.patch(f"/sequences/{email_sequence.id}", json={"auto_enroll": True})
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "standing_confirmation_required"
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False

    def test_an_empty_patch_changes_nothing(self, client, db_session, standing_sequence):
        r = client.patch(f"/sequences/{standing_sequence.id}", json={})
        assert r.status_code == 200, r.text
        assert r.json()["auto_enroll"] is True

    def test_patch_a_second_one_is_409(self, client, db_session, verified_strategy,
                                       standing_sequence):
        second = _second_sequence(db_session, verified_strategy)
        r = client.patch(f"/sequences/{second.id}", json=_confirm_body())
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "standing_sequence_exists"

    def test_another_accounts_sequence_is_404(self, client, db_session):
        _, _, theirs = _other_tenant(db_session)
        r = client.patch(f"/sequences/{theirs.id}", json=_confirm_body())
        assert r.status_code == 404
        db_session.refresh(theirs)
        assert theirs.auto_enroll is False

    def test_another_accounts_strategy_is_404(self, client, db_session):
        _, their_strategy, _ = _other_tenant(db_session)
        r = self._create(client, their_strategy, **_confirm_body())
        assert r.status_code == 404
        assert len(db_session.execute(select(m.Sequence)).scalars().all()) == 1

    def test_an_sdr_cannot_switch_it_on(self, client, db_session, test_user, email_sequence):
        from app.services import workspaces

        ws = workspaces.personal_workspace(db_session, test_user)
        sdr = m.User(email="sdr@leadpilot.dev", email_verified=True)
        db_session.add(sdr)
        db_session.flush()
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=sdr.id, role="sdr"))
        db_session.commit()
        headers = {**auth_headers(sdr), "X-Workspace-Id": str(ws.id)}

        r = client.patch(f"/sequences/{email_sequence.id}", headers=headers,
                         json=_confirm_body())

        assert r.status_code == 403, r.text
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False


class _NoClose:
    def __init__(self, session):
        self._s = session

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._s, name)


class TestFinalizeHook:
    @pytest.fixture()
    def batch(self, db_session, lead_batch, verified_leads, monkeypatch):
        for lead in verified_leads:
            lead.batch_id = lead_batch.id
        db_session.commit()
        monkeypatch.setattr(lead_tasks, "SessionLocal", lambda: _NoClose(db_session))
        return lead_batch

    def test_finalizing_a_batch_enrols_its_strategys_new_leads(
            self, db_session, batch, standing_sequence, verified_leads):
        result = lead_tasks.finalize_lead_batch(None, batch_id=str(batch.id))

        db_session.refresh(batch)
        assert batch.stage is m.BatchStage.FINALIZED
        assert result["total"] == 3                     # the stage's own return, unchanged
        assert {e.lead_id for e in _enrollments(db_session, standing_sequence)} == {
            lead.id for lead in verified_leads}

    def test_no_standing_sequence_means_nothing_is_enrolled(
            self, db_session, batch, email_sequence, fake_claude):
        lead_tasks.finalize_lead_batch(None, batch_id=str(batch.id))
        assert _enrollments(db_session, email_sequence) == []

    def test_a_failing_enrolment_does_not_fail_or_retry_the_stage(
            self, db_session, batch, standing_sequence, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("enrolment broke")

        monkeypatch.setattr(standing, "enroll_new_leads", boom)

        result = lead_tasks.finalize_lead_batch(None, batch_id=str(batch.id))

        db_session.refresh(batch)
        assert result["total"] == 3
        assert batch.stage is m.BatchStage.FINALIZED and batch.error is None

    def test_a_batch_that_did_not_finalize_enrols_nothing(
            self, db_session, batch, standing_sequence, monkeypatch):
        """A stage the spend cap skipped returns without finalizing."""
        monkeypatch.setattr(lead_tasks, "_run_stage", lambda impl, batch_id, task: {
            "skipped": "spend cap"})

        lead_tasks.finalize_lead_batch(None, batch_id=str(batch.id))

        assert _enrollments(db_session, standing_sequence) == []
