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
  * "for a month" is real: auto-enrol ends 30 days after switch-on unless a
    duration is given, nothing enrols after it, and people already enrolled
    keep their remaining steps (the sequence is NOT completed by it);
  * it does not stop silently: the last run is stored on the sequence and the
    owner is told once per distinct reason;
  * email only, and never while Autopilot is on for the strategy;
  * one run per strategy at a time (a run lock that survives the engine's
    per-lead commits); a second run returns `run_in_progress` and does nothing;
  * what a run reports is what it WROTE: a real mid-segment race still counts,
    activates and audits the leads this run enrolled;
  * a "run started" audit row is committed before the first enrolment and a
    "run finished" row after the last;
  * a notice is marked as told only after a delivery succeeded, and is a
    fixed sentence for every reason (no lead, no user-typed text);
  * the confirmation is required and recorded at switch-on (LEGAL GUARD,
    same shape as the Autopilot opt-in), on creation and on PATCH;
  * one standing sequence per strategy (email only);
  * another account's strategy or sequence answers 404 (R-C4);
  * the finalize stage calls it, and its failure never fails the stage.
"""

from __future__ import annotations

import contextlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import models as m
from app.services import api_keys, guardrails, sequence_admin, system_settings
from app.services import sequence_engine as engine
from app.services import standing_enrollment as standing
from app.workers import lead_tasks
from tests.conftest import NOW, auth_headers


def _stand(db, sequence, user):
    """Switch auto-enrol on with the CURRENT confirmation, as a person would."""
    return standing.set_auto_enroll(
        db, sequence, enabled=True, confirmed=True, text_version=standing.VERSION,
        actor_id=user.id, owner_id=user.id, now=NOW)


def _result(**over):
    """The full dict enroll_new_leads returns, with the given keys changed."""
    return {"sequence_id": None, "enrolled": 0, "held_back": 0, "reason": None,
            "already_enrolled": 0, "detail": None, **over}


def _utc(value):
    """SQLite hands a timezone-aware column back naive."""
    return standing._aware(value)


def _autopilot(db, strategy, *, enabled=True):
    row = m.AutopilotLaunch(strategy_id=strategy.id, enabled=enabled,
                            state="launched" if enabled else "off")
    db.add(row)
    db.commit()
    return row


def _notices(mailbox, queued_jobs):
    """(emails, events) the standing sequence sent to the owner."""
    emails = [msg for msg in mailbox if "utomatic enrolment" in msg["subject"]]
    events = [e for e in queued_jobs["events"] if e[1] == standing.NOTIFY_EVENT]
    return emails, events


def _enrollments(db, sequence):
    return db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.sequence_id == sequence.id)).scalars().all()


def _audit_rows(db, decision):
    return db.execute(select(m.ComplianceAuditLog).where(
        m.ComplianceAuditLog.decision == decision)).scalars().all()


def _competitor_enrols(db, sequence, lead_id):
    """Someone else -- another session, its own commit -- enrols `lead_id`
    into `sequence` while our run is between two of its per-lead commits."""
    with Session(bind=db.get_bind()) as other:
        other.add(m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead_id,
                                       planned_steps=3))
        other.commit()


def _race_mid_segment(db, sequence, monkeypatch):
    """Make the REAL race happen: after the engine has committed its first
    lead (sequence_engine._schedule_step_message commits per lead), a
    competitor enrols one of the leads the run has not reached yet. Returns
    the list the raced lead id is appended to."""
    real = engine._schedule_step_message
    raced: list = []

    def schedule(session, seq, enrollment, lead, step, base_time):
        message = real(session, seq, enrollment, lead, step, base_time=base_time)
        if not raced:
            done = set(session.execute(select(m.SequenceEnrollment.lead_id).where(
                m.SequenceEnrollment.sequence_id == seq.id)).scalars())
            waiting = session.execute(
                select(m.Lead.id).where(m.Lead.strategy_id == seq.strategy_id,
                                        m.Lead.id.not_in(done))
                .order_by(m.Lead.external_id.desc())).scalars().first()
            raced.append(waiting)
            _competitor_enrols(session, seq, waiting)
        return message

    monkeypatch.setattr(engine, "_schedule_step_message", schedule)
    return raced


class _Crash(BaseException):
    """A worker killed mid-run: not an Exception, so nothing handles it."""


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

        assert result == _result(sequence_id=str(standing_sequence.id), enrolled=3)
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
        assert standing.enroll_new_leads(db_session, their_strategy, now=NOW) == _result(
            reason="no_standing_sequence")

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

        assert result == _result(sequence_id=str(standing_sequence.id),
                                 reason=f"sequence_{status.value}")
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
        """One minute before the auto-enrol end it enrols; AT the end it does
        not. Both halves, so removing the end check fails this test."""
        ends_at = _utc(standing_sequence.auto_enroll_ends_at)
        assert ends_at == NOW + timedelta(days=30)
        verified_leads[2].status = m.LeadStatus.FLAGGED       # verified later
        db_session.commit()

        inside = standing.enroll_new_leads(db_session, verified_strategy,
                                           now=ends_at - timedelta(minutes=1))
        assert (inside["enrolled"], inside["reason"]) == (2, None)

        verified_leads[2].status = m.LeadStatus.VERIFIED
        db_session.commit()
        after = standing.enroll_new_leads(db_session, verified_strategy, now=ends_at)
        assert (after["enrolled"], after["reason"]) == (0, "auto_enroll_ended")
        assert len(_enrollments(db_session, standing_sequence)) == 2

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
        assert result["reason"].startswith("launch_refused: ")
        # The FULL refusal, in the words a person pressing Launch reads.
        from app.services import autopilot

        owner = db_session.get(m.User, standing_sequence.auto_enroll_confirmed_by_user_id)
        full = autopilot.launch_gate(db_session, verified_strategy, standing_sequence, owner)
        assert full and result["detail"] == full
        assert result["reason"] == f"launch_refused: {full}"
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

    def test_another_channel_may_not_have_its_own(
            self, db_session, verified_strategy, standing_sequence, test_user):
        """REQUIREMENT CHANGE (2026-12-03, decision C): email only for now.
        This test used to assert a LinkedIn standing sequence beside the email
        one; that is now refused (WhatsApp opt-in and phone consent are not
        checked on this path as Autopilot checks them)."""
        linkedin = _second_sequence(db_session, verified_strategy,
                                    channel=m.ChannelType.LINKEDIN)
        with pytest.raises(standing.EmailOnly):
            _stand(db_session, linkedin, test_user)
        db_session.refresh(linkedin)
        assert linkedin.auto_enroll is False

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


class TestForAMonth:
    def test_without_a_duration_it_ends_thirty_days_after_switch_on(
            self, db_session, standing_sequence):
        assert standing.DEFAULT_DAYS == 30
        assert _utc(standing_sequence.auto_enroll_ends_at) == NOW + timedelta(days=30)
        audit = db_session.execute(select(m.ComplianceAuditLog).where(
            m.ComplianceAuditLog.decision == standing.AUDIT_ON)).scalars().one()
        assert audit.checks_json["auto_enroll_ends_at"] == (
            NOW + timedelta(days=30)).isoformat()

    def test_a_chosen_duration(self, db_session, email_sequence, test_user):
        standing.set_auto_enroll(
            db_session, email_sequence, enabled=True, confirmed=True,
            text_version=standing.VERSION, days=7, actor_id=test_user.id,
            owner_id=test_user.id, now=NOW)
        assert _utc(email_sequence.auto_enroll_ends_at) == NOW + timedelta(days=7)

    @pytest.mark.parametrize("days", [0, -1, 366])
    def test_a_duration_outside_one_to_365_days_is_refused(
            self, db_session, email_sequence, test_user, days):
        with pytest.raises(standing.StandingEnrollmentError):
            standing.set_auto_enroll(
                db_session, email_sequence, enabled=True, confirmed=True,
                text_version=standing.VERSION, days=days, actor_id=test_user.id,
                owner_id=test_user.id, now=NOW)
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False

    def test_a_lead_enrolled_on_day_29_keeps_its_later_steps(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        """The end date bounds ENROLMENT only. After it nobody new is
        enrolled, but the sequence is not completed -- by this code or by the
        campaign-duration sweep -- so the day-29 lead's enrolment stays active
        and its remaining steps stay sendable (the send path refuses only a
        paused/completed sequence or a stopped enrolment)."""
        early, late = verified_leads[0], verified_leads[1]
        late.status = m.LeadStatus.FLAGGED
        verified_leads[2].status = m.LeadStatus.FLAGGED
        db_session.commit()
        day_29 = standing.enroll_new_leads(db_session, verified_strategy,
                                           now=NOW + timedelta(days=29))
        assert day_29["enrolled"] == 1

        late.status = m.LeadStatus.VERIFIED                 # verified on day 31
        db_session.commit()
        day_31 = NOW + timedelta(days=31)
        result = standing.enroll_new_leads(db_session, verified_strategy, now=day_31)

        assert (result["enrolled"], result["reason"]) == (0, "auto_enroll_ended")
        swept = sequence_admin.end_expired_campaigns(db_session, now=day_31)
        db_session.refresh(standing_sequence)
        assert standing_sequence.status is m.SequenceStatus.ACTIVE, swept
        assert not engine.sequence_is_stopped(standing_sequence)
        assert standing_sequence.campaign_ends_at is None
        rows = _enrollments(db_session, standing_sequence)
        assert [e.lead_id for e in rows] == [early.id]
        assert rows[0].status is m.EnrollmentStatus.ACTIVE
        assert rows[0].planned_steps == 3 and rows[0].stopped_at is None
        message = db_session.execute(select(m.Message).where(
            m.Message.lead_id == early.id)).scalars().one()
        assert message.status is m.MessageStatus.SCHEDULED

    def test_a_row_with_no_end_date_enrols_nothing(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        """A hand-edited row: no end date is not "for ever"."""
        standing_sequence.auto_enroll_ends_at = None
        db_session.commit()
        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        assert (result["enrolled"], result["reason"]) == (0, "auto_enroll_ended")


class TestItDoesNotStopSilently:
    def test_a_run_that_enrolled_is_stored_on_the_sequence(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            mailbox, queued_jobs):
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        db_session.refresh(standing_sequence)
        assert _utc(standing_sequence.auto_enroll_last_run_at) == NOW
        assert standing_sequence.auto_enroll_last_reason is None
        assert standing_sequence.auto_enroll_last_enrolled == 3
        assert _notices(mailbox, queued_jobs) == ([], [])

    def test_nothing_new_is_stored_and_nobody_is_told(
            self, db_session, verified_strategy, standing_sequence, mailbox, queued_jobs):
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        db_session.refresh(standing_sequence)
        assert standing_sequence.auto_enroll_last_reason == "no_new_leads"
        assert standing_sequence.auto_enroll_last_enrolled == 0
        assert _notices(mailbox, queued_jobs) == ([], [])

    def test_the_owner_is_told_once_not_on_every_run(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            test_user, mailbox, queued_jobs):
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()

        for _ in range(3):
            standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        emails, events = _notices(mailbox, queued_jobs)
        assert len(emails) == 1 and len(events) == 1
        assert emails[0]["to"] == test_user.email
        assert events[0][0] == str(test_user.id)
        db_session.refresh(standing_sequence)
        assert standing_sequence.auto_enroll_last_reason == "campaign_paused"
        assert standing_sequence.auto_enroll_last_enrolled == 0
        assert list(standing_sequence.auto_enroll_notified_json) == ["campaign_paused"]
        # No lead PII in the notification.
        sent = emails[0]["text"] + emails[0]["html"] + repr(events[0][2])
        for lead in verified_leads:
            assert lead.email not in sent and lead.full_name not in sent
            assert lead.company not in sent

    def test_a_different_reason_is_told_too(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            mailbox, queued_jobs):
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        standing_sequence.status = m.SequenceStatus.PAUSED
        db_session.commit()
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        emails, events = _notices(mailbox, queued_jobs)
        assert len(emails) == 2 and len(events) == 2
        assert [e[2]["data"]["reason"] for e in events] == ["campaign_paused",
                                                            "sequence_paused"]

    def test_a_reason_that_returns_after_a_good_run_is_told_again(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            mailbox, queued_jobs):
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        verified_strategy.campaign_state = "active"
        db_session.commit()
        assert standing.enroll_new_leads(db_session, verified_strategy, now=NOW)[
            "enrolled"] == 3
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        emails, _events = _notices(mailbox, queued_jobs)
        assert len(emails) == 2

    @pytest.mark.parametrize("reason", [
        "confirmation_missing", "confirmation_stale", "sequence_paused",
        "sequence_completed", "sequence_pending_approval", "campaign_paused",
        "launch_refused", "auto_enroll_ended", "autopilot_on", "channel_not_email"])
    def test_every_reason_a_person_must_act_on_is_told(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            mailbox, queued_jobs, monkeypatch, reason):
        seq = standing_sequence
        if reason == "confirmation_missing":
            seq.auto_enroll_confirmed_at = None
        elif reason == "confirmation_stale":
            monkeypatch.setattr(standing, "VERSION", "standing-lawful-basis-9999-01-01")
        elif reason == "sequence_paused":
            seq.status = m.SequenceStatus.PAUSED
        elif reason == "sequence_completed":
            seq.status = m.SequenceStatus.COMPLETED
        elif reason == "sequence_pending_approval":
            seq.status = m.SequenceStatus.PENDING_APPROVAL
        elif reason == "campaign_paused":
            verified_strategy.campaign_state = "paused_manual"
        elif reason == "launch_refused":
            verified_strategy.status = m.StrategyStatus.NEEDS_HUMAN_REVIEW
        elif reason == "auto_enroll_ended":
            seq.auto_enroll_ends_at = NOW - timedelta(seconds=1)
        elif reason == "autopilot_on":
            _autopilot(db_session, verified_strategy)
        elif reason == "channel_not_email":
            db_session.add(m.SequenceStep(sequence_id=seq.id, step_no=4, template="x",
                                          delay_days=2, channel=m.ChannelType.LINKEDIN))
        db_session.commit()
        db_session.refresh(seq)

        first = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert first["enrolled"] == 0
        assert first["reason"].split(":")[0] == reason
        assert _enrollments(db_session, seq) == []
        emails, events = _notices(mailbox, queued_jobs)
        assert len(emails) == 1 and len(events) == 1
        # No lead PII, for EVERY reason -- and the sentence is the fixed one.
        sent = emails[0]["subject"] + emails[0]["text"] + emails[0]["html"] + repr(events[0])
        for lead in verified_leads:
            assert lead.email not in sent and lead.full_name not in sent
            assert lead.company not in sent and str(lead.id) not in sent
        key = standing.notice_key(first["reason"], first["detail"])
        assert standing.notice_text(key) in emails[0]["text"]
        assert standing.notice_text(key) in events[0][2]["body"]
        assert standing.notice_text(key) != standing._DEFAULT_NOTICE

    def test_a_launch_refusal_never_mails_the_gates_own_words(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            mailbox, queued_jobs, monkeypatch):
        """The launch gate answers in free text -- `_launch_checks` quotes
        `campaign_pause_reason`, which a user types. Whatever it says stays in
        the stored outcome and the API; the notice is a fixed sentence."""
        from app.services import autopilot

        lead = verified_leads[0]
        typed = (f"campaign is paused_manual: asked by {lead.full_name} "
                 f"<{lead.email}> of {lead.company}")
        monkeypatch.setattr(autopilot, "launch_gate", lambda *args, **kwargs: typed)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["detail"] == typed                       # kept for the API
        assert result["reason"] == f"launch_refused: {typed}"
        db_session.refresh(standing_sequence)
        assert standing_sequence.auto_enroll_last_reason == f"launch_refused: {typed}"
        emails, events = _notices(mailbox, queued_jobs)
        assert len(emails) == 1 and len(events) == 1
        sent = emails[0]["subject"] + emails[0]["text"] + emails[0]["html"] + repr(events[0])
        for secret in (lead.full_name, lead.email, lead.company, "asked by",
                       "paused_manual"):
            assert secret not in sent
        assert standing._LAUNCH_NOTICE[standing.LAUNCH_OTHER] in emails[0]["text"]
        # Remembered by category, never by the text.
        assert list(standing_sequence.auto_enroll_notified_json) == ["launch_refused:other"]
        assert typed not in repr(standing_sequence.auto_enroll_notified_json)

    @pytest.mark.parametrize("gate_says, category", [
        ("Verify your phone number before Vectorae can start outreach.",
         "phone_not_verified"),
        ("The pre-send review blocked this sequence's content. Open the sequence "
         "review to see why.", "review_blocked"),
        ("strategy has not passed all 10 verification passes", "other")])
    def test_a_launch_refusal_gets_the_sentence_of_its_category(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            mailbox, queued_jobs, monkeypatch, gate_says, category):
        from app.services import autopilot

        monkeypatch.setattr(autopilot, "launch_gate", lambda *args, **kwargs: gate_says)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        emails, _events = _notices(mailbox, queued_jobs)
        assert len(emails) == 1                                # once per category
        assert standing._LAUNCH_NOTICE[category] in emails[0]["text"]
        assert list(standing_sequence.auto_enroll_notified_json) == [
            f"launch_refused:{category}"]

    def test_the_two_gate_sentences_matched_on_are_the_ones_the_gate_words(self):
        """`_launch_category` matches autopilot.launch_gate's own two fixed
        sentences by their first words; if that wording changes this fails
        instead of every refusal silently becoming `other`."""
        import inspect

        from app.services import autopilot

        source = inspect.getsource(autopilot.launch_gate)
        assert '"Verify your phone number' in source
        assert '"The pre-send review blocked' in source


class TestANoticeIsMarkedOnlyAfterItWasDelivered:
    @pytest.fixture()
    def paused(self, db_session, verified_strategy, standing_sequence, verified_leads):
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()
        return standing_sequence

    def test_the_marker_is_not_stored_when_the_email_is_handed_over(
            self, db_session, verified_strategy, paused, mailbox, monkeypatch):
        from app.services import email_sender

        real = email_sender.send_email
        at_send = []

        def send(**kwargs):
            at_send.append(dict(paused.auto_enroll_notified_json or {}))
            return real(**kwargs)

        monkeypatch.setattr(email_sender, "send_email", send)

        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert at_send == [{}]
        db_session.refresh(paused)
        assert list(paused.auto_enroll_notified_json) == ["campaign_paused"]

    def test_a_notice_nobody_received_is_tried_again_on_the_next_run(
            self, db_session, verified_strategy, paused, mailbox, queued_jobs,
            monkeypatch):
        """Email refused AND the push not queued: nothing is marked, so the
        notice is not lost for good."""
        from app.services import email_sender
        from app.workers import notification_tasks

        def refused(**kwargs):
            raise email_sender.EmailSendError("provider is down")

        with monkeypatch.context() as down:
            down.setattr(email_sender, "send_email", refused)
            down.setattr(notification_tasks, "enqueue_event", lambda *a, **k: False)
            first = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert first["reason"] == "campaign_paused"            # the run itself is fine
        db_session.refresh(paused)
        assert not paused.auto_enroll_notified_json
        assert paused.auto_enroll_last_reason == "campaign_paused"
        assert _notices(mailbox, queued_jobs) == ([], [])

        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        emails, events = _notices(mailbox, queued_jobs)
        assert len(emails) == 1 and len(events) == 1           # tried again, then once
        db_session.refresh(paused)
        assert list(paused.auto_enroll_notified_json) == ["campaign_paused"]

    def test_a_failing_email_is_swallowed_and_the_push_still_counts(
            self, db_session, verified_strategy, paused, mailbox, queued_jobs,
            monkeypatch):
        from app.services import email_sender

        def refused(**kwargs):
            raise email_sender.EmailSendError("provider is down")

        monkeypatch.setattr(email_sender, "send_email", refused)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["reason"] == "campaign_paused"           # not raised
        emails, events = _notices(mailbox, queued_jobs)
        assert emails == [] and len(events) == 1               # push once, marked
        db_session.refresh(paused)
        assert list(paused.auto_enroll_notified_json) == ["campaign_paused"]

    def test_a_failing_push_is_swallowed_and_the_email_still_counts(
            self, db_session, verified_strategy, paused, mailbox, queued_jobs,
            monkeypatch):
        from app.workers import notification_tasks

        def broken(*args, **kwargs):
            raise RuntimeError("broker is down")

        monkeypatch.setattr(notification_tasks, "enqueue_event", broken)

        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        emails, _events = _notices(mailbox, queued_jobs)
        assert len(emails) == 1
        db_session.refresh(paused)
        assert list(paused.auto_enroll_notified_json) == ["campaign_paused"]

    def test_a_suspended_owner_gets_no_email_but_the_push_is_still_sent(
            self, db_session, verified_strategy, paused, test_user, mailbox, queued_jobs):
        test_user.is_suspended = True
        db_session.commit()

        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        emails, events = _notices(mailbox, queued_jobs)
        assert emails == [] and len(events) == 1
        assert events[0][0] == str(test_user.id)


class TestEmailOnly:
    def test_a_non_email_step_refuses_switch_on(
            self, db_session, email_sequence, test_user):
        db_session.add(m.SequenceStep(sequence_id=email_sequence.id, step_no=4, template="x",
                                      delay_days=2, channel=m.ChannelType.WHATSAPP))
        db_session.commit()
        db_session.refresh(email_sequence)
        with pytest.raises(standing.EmailOnly):
            _stand(db_session, email_sequence, test_user)
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False

    def test_a_non_email_step_appended_later_stops_enrolment(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        db_session.add(m.SequenceStep(sequence_id=standing_sequence.id, step_no=4,
                                      template="x", delay_days=2,
                                      channel=m.ChannelType.WHATSAPP))
        db_session.commit()
        db_session.refresh(standing_sequence)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert (result["enrolled"], result["reason"]) == (0, "channel_not_email")
        assert _enrollments(db_session, standing_sequence) == []


class TestAutopilot:
    def test_switch_on_is_refused_while_autopilot_is_on(
            self, db_session, verified_strategy, email_sequence, test_user):
        _autopilot(db_session, verified_strategy)
        with pytest.raises(standing.AutopilotIsOn) as refused:
            _stand(db_session, email_sequence, test_user)
        assert "Autopilot off" in str(refused.value)
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False

    def test_an_autopilot_row_that_is_off_does_not_refuse(
            self, db_session, verified_strategy, email_sequence, test_user, verified_leads,
            gmail_account, fake_claude):
        _autopilot(db_session, verified_strategy, enabled=False)
        _stand(db_session, email_sequence, test_user)
        assert standing.enroll_new_leads(db_session, verified_strategy, now=NOW)[
            "enrolled"] == 3

    def test_autopilot_switched_on_later_stops_enrolment(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        _autopilot(db_session, verified_strategy)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert (result["enrolled"], result["reason"]) == (0, "autopilot_on")
        assert _enrollments(db_session, standing_sequence) == []


class TestUnreachableLeads:
    def test_an_excluded_lead_is_not_enrolled(
            self, db_session, verified_strategy, standing_sequence, verified_leads, test_user):
        system_settings.set(db_session, "guardrails_enabled", True)
        guardrails.add_exclusion(db_session, test_user.id, "domain", "co0.com",
                                 reason="customer")
        db_session.commit()

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 2 and result["held_back"] == 0
        assert verified_leads[0].id not in {
            e.lead_id for e in _enrollments(db_session, standing_sequence)}

    def test_a_lead_who_left_the_company_is_not_enrolled(
            self, db_session, verified_strategy, standing_sequence, verified_leads, test_user):
        gone = verified_leads[1]
        db_session.add(m.ChampionMove(user_id=test_user.id, old_lead_id=gone.id,
                                      trigger="refresh", outcome="not_champion",
                                      detected_at=NOW))
        db_session.commit()

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result["enrolled"] == 2
        assert gone.id not in {e.lead_id for e in _enrollments(db_session, standing_sequence)}


    def test_an_excluded_lead_does_not_take_a_capped_place(
            self, db_session, verified_strategy, standing_sequence, verified_leads, test_user):
        """`enroll_leads` would skip an excluded lead anyway, so only the
        caps show whether `_reachable` filtered it first: unfiltered, it
        takes the one place, is skipped, and the run enrols nobody."""
        system_settings.set(db_session, "guardrails_enabled", True)
        system_settings.set(db_session, "outreach_segment_max_recipients", 1)
        excluded = verified_leads[0]
        excluded.fpta_overall = 99                      # ranked first if eligible
        guardrails.add_exclusion(db_session, test_user.id, "domain", "co0.com",
                                 reason="customer")
        db_session.commit()

        assert excluded not in standing._reachable(
            db_session, verified_strategy, standing_sequence, list(verified_leads))
        first = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert (first["enrolled"], first["held_back"]) == (1, 1)
        assert excluded.id not in {
            e.lead_id for e in _enrollments(db_session, standing_sequence)}

    def test_an_imported_customer_is_never_a_candidate(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        """R-L4: a win-back customer record is not a prospect, even when its
        status reads `verified`. `enroll_leads` refuses it too, so the caps
        are what show the candidate filter: unfiltered, the customer takes
        the one place and the run enrols nobody."""
        from app.services import local_business

        system_settings.set(db_session, "outreach_segment_max_recipients", 1)
        customer = verified_leads[0]
        customer.source = local_business.CUSTOMER_SOURCE
        customer.fpta_overall = 99
        db_session.commit()

        assert customer not in standing._candidates(db_session, verified_strategy)
        first = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert (first["enrolled"], first["held_back"]) == (1, 1)
        assert customer.id not in {
            e.lead_id for e in _enrollments(db_session, standing_sequence)}


class TestConcurrentRuns:
    """REQUIREMENT CHANGE (2026-12-03, second verification): the strategy ROW
    lock was replaced by a run lock. `enroll_leads` commits once per lead, so
    the row lock was released after the first lead and deleting it passed
    every test. `test_the_strategy_row_is_locked_before_candidates_are_read`
    asserted that lock's ordering and is replaced by the run-lock tests below;
    `test_a_lost_race_is_already_enrolled_not_a_lost_run` simulated an atomic
    failure production cannot produce and is replaced by the real race."""

    def test_the_run_lock_is_held_from_before_the_first_read_to_the_end(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        order = []
        real_lock = standing._run_lock

        @contextlib.contextmanager
        def lock(db, strategy_id):
            assert strategy_id == verified_strategy.id
            with real_lock(db, strategy_id) as held:
                order.append("locked")
                yield held
            order.append("released")

        def spy(name):
            real = getattr(standing, name)

            def wrapper(*args, **kwargs):
                order.append(name)
                return real(*args, **kwargs)

            monkeypatch.setattr(standing, name, wrapper)

        monkeypatch.setattr(standing, "_run_lock", lock)
        for name in ("_refusal", "_candidates", "_enroll_segment", "_record_run"):
            spy(name)

        assert standing.enroll_new_leads(db_session, verified_strategy, now=NOW)[
            "enrolled"] == 3

        assert order == ["locked", "_refusal", "_candidates", "_enroll_segment",
                         "_record_run", "released"]

    def test_a_run_that_cannot_get_the_lock_does_nothing_and_does_not_wait(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch, mailbox, queued_jobs):
        @contextlib.contextmanager
        def busy(db, strategy_id):
            yield False

        def never(*args, **kwargs):
            raise AssertionError("a run without the lock read or wrote something")

        monkeypatch.setattr(standing, "_run_lock", busy)
        for name in ("_refusal", "_candidates", "_enroll_segment", "_record_run"):
            monkeypatch.setattr(standing, name, never)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert result == _result(sequence_id=str(standing_sequence.id),
                                 reason="run_in_progress")
        assert _enrollments(db_session, standing_sequence) == []
        db_session.refresh(standing_sequence)
        assert standing_sequence.auto_enroll_last_run_at is None      # nothing stored
        assert _audit_rows(db_session, standing.AUDIT_RUN_STARTED) == []
        assert _notices(mailbox, queued_jobs) == ([], [])             # not a refusal

    def test_a_second_run_inside_the_first_is_turned_away(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        """The lock itself, no stand-in: a run that starts for the same
        strategy while one is between its read and its writes gets
        `run_in_progress`; one for ANOTHER strategy is not held up."""
        _, their_strategy, _ = _other_tenant(db_session)
        real_candidates = standing._candidates
        inner = {}

        def candidates(db, strategy):
            if not inner:
                inner["same"] = standing.enroll_new_leads(db, strategy, now=NOW)
                with standing._run_lock(db, their_strategy.id) as held:
                    inner["other"] = held
            return real_candidates(db, strategy)

        monkeypatch.setattr(standing, "_candidates", candidates)

        outer = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert inner["same"] == _result(sequence_id=str(standing_sequence.id),
                                        reason="run_in_progress")
        assert inner["other"] is True
        assert outer["enrolled"] == 3
        assert len(_enrollments(db_session, standing_sequence)) == 3

    def test_the_lock_is_released_when_a_run_raises(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        def boom(db, strategy):
            raise RuntimeError("read failed")

        with monkeypatch.context() as patched:
            patched.setattr(standing, "_candidates", boom)
            with pytest.raises(RuntimeError):
                standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        db_session.rollback()

        assert standing.enroll_new_leads(db_session, verified_strategy, now=NOW)[
            "enrolled"] == 3

    def test_every_refusal_is_rechecked_after_the_lock_is_taken(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        """Another session ends the sequence's campaign and switches
        Autopilot on just before this run gets the lock. The checks are made
        under the lock, from the rows as they are then -- not from what this
        session loaded earlier."""
        real_lock = standing._run_lock

        @contextlib.contextmanager
        def lock(db, strategy_id):
            with real_lock(db, strategy_id) as held:
                with Session(bind=db.get_bind()) as other:
                    other.add(m.AutopilotLaunch(strategy_id=strategy_id, enabled=True,
                                                state="launched"))
                    paused = other.get(m.Sequence, standing_sequence.id)
                    paused.campaign_ends_at = NOW - timedelta(minutes=1)
                    other.commit()
                yield held

        monkeypatch.setattr(standing, "_run_lock", lock)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        # The end date is checked first, and from the row as it is NOW (the
        # session held the sequence from before the lock).
        assert (result["enrolled"], result["reason"]) == (0, "campaign_ended")
        assert _enrollments(db_session, standing_sequence) == []

    def test_the_row_lock_other_callers_use_is_still_a_row_lock(self, verified_strategy):
        """`lock_strategy` is no longer what serialises a run, but
        start_discovery_batch and pipeline_run import it for their own
        one-transaction check-and-insert."""
        from sqlalchemy.dialects import postgresql

        sql = str(standing._lock_statement(verified_strategy.id).compile(
            dialect=postgresql.dialect()))
        assert "FROM strategies" in sql and sql.rstrip().endswith("FOR UPDATE")
        assert standing.lock_strategy is standing._lock_strategy

    def test_a_real_mid_segment_race_still_counts_what_this_run_wrote(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch, test_user):
        """`enroll_leads` commits per lead. A competitor enrols one lead of
        the segment after our first commit: the unique constraint raises on
        that lead, AFTER the leads before it were committed and their emails
        scheduled. The run must report, activate and audit those -- it used
        to return `enrolled: 0, reason: no_new_leads`, write no audit row and
        leave the sequence DRAFT while two real emails were scheduled."""
        standing_sequence.status = m.SequenceStatus.DRAFT
        db_session.commit()
        raced = _race_mid_segment(db_session, standing_sequence, monkeypatch)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        ours = {lead.id for lead in verified_leads} - set(raced)
        assert len(raced) == 1 and len(ours) == 2
        messages = db_session.execute(select(m.Message).where(
            m.Message.sequence_id == standing_sequence.id)).scalars().all()
        assert {msg.lead_id for msg in messages} == ours        # two real emails
        assert result == _result(sequence_id=str(standing_sequence.id), enrolled=2,
                                 already_enrolled=1)
        db_session.refresh(standing_sequence)
        assert standing_sequence.status is m.SequenceStatus.ACTIVE
        assert standing_sequence.auto_enroll_last_enrolled == 2
        assert standing_sequence.auto_enroll_last_reason is None
        started = _audit_rows(db_session, standing.AUDIT_RUN_STARTED)
        finished = _audit_rows(db_session, standing.AUDIT_RUN_FINISHED)
        assert len(started) == 1 and len(finished) == 1
        checks = finished[0].checks_json
        assert checks["run_id"] == started[0].checks_json["run_id"]
        assert (checks["attempted"], checks["enrolled"], checks["messages_scheduled"],
                checks["already_enrolled"], checks["error"]) == (3, 2, 2, 1, None)
        events = db_session.execute(select(m.SecurityAuditEvent).where(
            m.SecurityAuditEvent.action == standing.SECURITY_RUN)).scalars().all()
        assert [e.details_json["enrolled"] for e in events] == [2]

    def test_a_competitors_row_is_never_counted_as_this_runs(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        """Every lead of the segment is taken by someone else before our
        first write: this run wrote nothing and says so."""
        real = engine.enroll_leads

        def late(session, sequence, *args, **kwargs):
            if kwargs.get("lead_ids") and len(kwargs["lead_ids"]) == 3:
                for lead in verified_leads:
                    _competitor_enrols(session, sequence, lead.id)
            return real(session, sequence, *args, **kwargs)

        monkeypatch.setattr(engine, "enroll_leads", late)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert (result["enrolled"], result["already_enrolled"], result["reason"]) == (
            0, 3, "no_new_leads")
        finished = _audit_rows(db_session, standing.AUDIT_RUN_FINISHED)
        assert [(r.checks_json["attempted"], r.checks_json["enrolled"])
                for r in finished] == [(3, 0)]

    def test_a_sequence_stopped_under_the_run_enrols_nothing(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch, mailbox, queued_jobs):
        """The expiry sweep completed the sequence between the check and the
        enrolment: `enroll_leads` raises SequenceStopped."""
        def stopped(session, sequence, *args, **kwargs):
            sequence.status = m.SequenceStatus.COMPLETED
            session.commit()
            raise engine.SequenceStopped(sequence)

        monkeypatch.setattr(engine, "enroll_leads", stopped)

        result = standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert (result["enrolled"], result["reason"]) == (0, "sequence_completed")
        assert _enrollments(db_session, standing_sequence) == []
        db_session.refresh(standing_sequence)
        assert standing_sequence.auto_enroll_last_reason == "sequence_completed"
        # REQUIREMENT CHANGE (2026-12-03): this used to assert NO run row. A
        # run that attempts leads now commits a "started" row before the
        # first enrolment, so it is always completed by a "finished" row --
        # here one that says nobody was enrolled.
        started = _audit_rows(db_session, standing.AUDIT_RUN_STARTED)
        finished = _audit_rows(db_session, standing.AUDIT_RUN_FINISHED)
        assert [r.checks_json["attempted"] for r in started] == [3]
        assert [(r.checks_json["run_id"], r.checks_json["enrolled"])
                for r in finished] == [(started[0].checks_json["run_id"], 0)]
        emails, _events = _notices(mailbox, queued_jobs)
        assert len(emails) == 1


class TestTheRunIsAudited:
    def test_one_audit_row_for_a_run_that_enrolled(
            self, db_session, verified_strategy, standing_sequence, verified_leads, test_user):
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        rows = db_session.execute(select(m.ComplianceAuditLog).where(
            m.ComplianceAuditLog.decision == standing.AUDIT_RUN)).scalars().all()
        assert len(rows) == 1
        row = rows[0]
        assert row.user_id == test_user.id and row.channel == standing.AUDIT_CHANNEL
        assert row.lead_id is None and row.message_id is None
        checks = row.checks_json
        assert checks["sequence_id"] == str(standing_sequence.id)
        assert checks["strategy_id"] == str(verified_strategy.id)
        assert checks["confirmed_by_user_id"] == str(test_user.id)
        assert checks["text_version"] == standing.VERSION
        assert checks["enrolled"] == 3
        assert checks["at"] == NOW.isoformat()
        assert (checks["attempted"], checks["messages_scheduled"],
                checks["already_enrolled"], checks["error"]) == (3, 3, 0, None)
        started = _audit_rows(db_session, standing.AUDIT_RUN_STARTED)
        assert len(started) == 1 and started[0].user_id == test_user.id
        assert started[0].checks_json == {
            "run_id": checks["run_id"], "sequence_id": str(standing_sequence.id),
            "strategy_id": str(verified_strategy.id),
            "confirmed_by_user_id": str(test_user.id),
            "confirmed_at": checks["confirmed_at"], "text_version": standing.VERSION,
            "attempted": 3, "at": NOW.isoformat()}
        uuid.UUID(checks["run_id"])
        # No lead PII: not an id, a name, an address or a company.
        blob = repr(checks)
        blob += repr(_audit_rows(db_session, standing.AUDIT_RUN_STARTED)[0].checks_json)
        for lead in verified_leads:
            assert str(lead.id) not in blob and lead.email not in blob
            assert lead.full_name not in blob and lead.company not in blob
        events = db_session.execute(select(m.SecurityAuditEvent).where(
            m.SecurityAuditEvent.action == standing.SECURITY_RUN)).scalars().all()
        assert len(events) == 1
        assert events[0].owner_user_id == test_user.id
        assert events[0].details_json == {"text_version": standing.VERSION, "enrolled": 3}

    def test_each_enrolling_run_gets_its_own_row_and_an_empty_one_none(
            self, db_session, verified_strategy, standing_sequence, verified_leads):
        system_settings.set(db_session, "outreach_segment_max_recipients", 2)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)   # 2
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)   # 1
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)   # 0

        rows = db_session.execute(select(m.ComplianceAuditLog).where(
            m.ComplianceAuditLog.decision == standing.AUDIT_RUN)).scalars().all()
        assert sorted(r.checks_json["enrolled"] for r in rows) == [1, 2]


    def test_the_started_row_is_committed_before_the_first_enrolment(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        """At the moment the engine is first asked to enrol, the started row
        is already committed and nobody is enrolled yet. (The killed-run test
        below is the other half: the row survives a rollback.)"""
        real = engine.enroll_leads
        seen = {}

        def watching(session, sequence, *args, **kwargs):
            if not seen:
                # Asked first, before this function runs any statement: the
                # session has nothing pending and no open transaction, so
                # what the query below finds has been committed.
                seen["pending"] = bool(session.new or session.dirty)
                seen["open_transaction"] = session.in_transaction()
                seen["started"] = [r.checks_json["attempted"] for r in _audit_rows(
                    session, standing.AUDIT_RUN_STARTED)]
                seen["enrolled"] = len(_enrollments(session, sequence))
            return real(session, sequence, *args, **kwargs)

        monkeypatch.setattr(engine, "enroll_leads", watching)

        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        assert seen == {"pending": False, "open_transaction": False, "started": [3],
                        "enrolled": 0}

    def test_a_run_killed_mid_segment_leaves_its_started_row(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        """The worker dies after the first lead's commit. One real email is
        scheduled; the record of the run that scheduled it must exist."""
        real = engine._schedule_step_message

        def dies(session, seq, enrollment, lead, step, base_time):
            real(session, seq, enrollment, lead, step, base_time=base_time)
            raise _Crash()

        monkeypatch.setattr(engine, "_schedule_step_message", dies)

        with pytest.raises(_Crash):
            standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        db_session.rollback()

        assert len(db_session.execute(select(m.Message)).scalars().all()) == 1
        started = _audit_rows(db_session, standing.AUDIT_RUN_STARTED)
        assert len(started) == 1
        assert started[0].checks_json["attempted"] == 3
        assert started[0].checks_json["text_version"] == standing.VERSION
        assert started[0].checks_json["sequence_id"] == str(standing_sequence.id)
        assert _audit_rows(db_session, standing.AUDIT_RUN_FINISHED) == []
        # The lock did not outlive the run that died.
        monkeypatch.setattr(engine, "_schedule_step_message", real)
        assert standing.enroll_new_leads(db_session, verified_strategy, now=NOW)[
            "enrolled"] == 2

    def test_an_error_mid_segment_is_recorded_with_what_was_written_then_raised(
            self, db_session, verified_strategy, standing_sequence, verified_leads,
            monkeypatch):
        real = engine._schedule_step_message
        calls = []

        def breaks(session, seq, enrollment, lead, step, base_time):
            calls.append(lead.id)
            if len(calls) == 2:
                raise RuntimeError(f"broke on {lead.email}")
            return real(session, seq, enrollment, lead, step, base_time=base_time)

        monkeypatch.setattr(engine, "_schedule_step_message", breaks)

        with pytest.raises(RuntimeError):
            standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        finished = _audit_rows(db_session, standing.AUDIT_RUN_FINISHED)
        assert len(finished) == 1
        checks = finished[0].checks_json
        assert (checks["attempted"], checks["enrolled"], checks["messages_scheduled"],
                checks["error"]) == (3, 1, 1, "RuntimeError")
        assert "broke on" not in repr(checks)             # the class, never the text
        db_session.refresh(standing_sequence)
        assert standing_sequence.auto_enroll_last_enrolled == 1
        assert standing_sequence.auto_enroll_last_reason is None
        assert len(_enrollments(db_session, standing_sequence)) == 1

    def test_the_audit_names_fit_their_columns(self):
        """compliance_audit_log.decision is String(30) and .channel String(20);
        SQLite does not enforce a length, PostgreSQL does."""
        decision = m.ComplianceAuditLog.__table__.c.decision.type.length
        channel = m.ComplianceAuditLog.__table__.c.channel.type.length
        for name in (standing.AUDIT_ON, standing.AUDIT_OFF, standing.AUDIT_RUN_STARTED,
                     standing.AUDIT_RUN_FINISHED):
            assert len(name) <= decision, name
        assert len(standing.AUDIT_CHANNEL) <= channel
        assert standing.AUDIT_RUN_STARTED != standing.AUDIT_RUN_FINISHED


class _FakeConnection:
    def __init__(self, log, *, free=True, close_fails=False):
        self.log, self.free, self.close_fails = log, free, close_fails

    def execute(self, statement):
        from sqlalchemy.dialects import postgresql

        self.log.append(("execute", str(statement.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))))
        return self

    def scalar(self):
        return self.free

    def close(self):
        self.log.append(("close",))
        if self.close_fails:
            raise RuntimeError("connection already gone")

    def invalidate(self):
        self.log.append(("invalidate",))


class _FakePostgres:
    """A stand-in for `db` whose bind is a PostgreSQL engine (offline, R-G6)."""

    def __init__(self, **kwargs):
        self.log = []
        self._kwargs = kwargs

        class _Dialect:
            name = "postgresql"

        self.dialect = _Dialect()

    def get_bind(self):
        return self

    def connect(self):
        self.log.append(("connect",))
        return _FakeConnection(self.log, **self._kwargs)


class TestTheRunLockOnPostgres:
    STRATEGY = uuid.UUID("11111111-2222-3333-4444-555555555555")

    def test_the_key_is_a_stable_signed_64_bit_number(self):
        key = standing._lock_key(self.STRATEGY)
        assert key == standing._lock_key(str(self.STRATEGY)) == standing._lock_key(
            uuid.UUID(str(self.STRATEGY)))
        assert -2**63 <= key < 2**63
        # Pinned: the API and the worker are different processes (and builds
        # across a deploy) and must compute the same key for one strategy.
        import hashlib

        digest = hashlib.sha256(
            f"vectorae.standing_enrollment:{self.STRATEGY}".encode()).digest()
        assert key == int.from_bytes(digest[:8], "big", signed=True)
        assert key != standing._lock_key(uuid.UUID(int=self.STRATEGY.int + 1))

    def test_the_lock_statement_compiles_for_postgresql_and_never_waits(self):
        from sqlalchemy.dialects import postgresql

        key = standing._lock_key(self.STRATEGY)
        sql = str(standing._try_lock_statement(key).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        assert sql == (f"SELECT pg_try_advisory_xact_lock({key}) "
                       "AS pg_try_advisory_xact_lock_1")

    def test_it_is_taken_on_its_own_connection_and_released_by_closing_it(self):
        db = _FakePostgres(free=True)
        key = standing._lock_key(self.STRATEGY)

        with standing._run_lock(db, self.STRATEGY) as held:
            assert held is True
            # Taken, and the connection (its open transaction) is still held.
            assert [step[0] for step in db.log] == ["connect", "execute"]
            assert f"pg_try_advisory_xact_lock({key})" in db.log[1][1]

        assert [step[0] for step in db.log] == ["connect", "execute", "close"]

    def test_a_lock_someone_else_holds_yields_false_and_still_closes(self):
        db = _FakePostgres(free=False)
        with standing._run_lock(db, self.STRATEGY) as held:
            assert held is False
        assert [step[0] for step in db.log] == ["connect", "execute", "close"]

    def test_it_is_released_when_the_run_raises(self):
        db = _FakePostgres(free=True)
        with pytest.raises(RuntimeError):
            with standing._run_lock(db, self.STRATEGY):
                raise RuntimeError("the run broke")
        assert db.log[-1] == ("close",)

    def test_a_connection_that_cannot_be_closed_is_invalidated_not_raised(self):
        db = _FakePostgres(free=True, close_fails=True)
        with standing._run_lock(db, self.STRATEGY) as held:
            assert held is True
        assert [step[0] for step in db.log][-2:] == ["close", "invalidate"]


class TestTheConfirmationSaysWhatTheCodeDoes:
    """LEGAL GUARD: every phrase the code does not guarantee stays out."""

    def test_the_version_was_bumped_with_the_text(self):
        assert standing.VERSION != "standing-lawful-basis-2026-12-03"
        assert len(standing.VERSION) <= 60

    @pytest.mark.parametrize("phrase", [
        "each newly verified", "newly verified", "the sequence ends", "at any time",
        "this sequence's channels"])
    def test_a_phrase_the_code_does_not_guarantee_is_gone(self, phrase):
        assert phrase not in standing.TEXT

    @pytest.mark.parametrize("phrase", [
        "by email", "already verified", "end date", "not every lead",
        "stops new enrolments only", "keep receiving the remaining steps"])
    def test_it_says(self, phrase):
        assert phrase in standing.TEXT


class TestRoutes:
    def _create(self, client, strategy, **extra):
        return client.post(f"/strategies/{strategy.id}/sequences", json={
            "name": "Standing", "channel": "email",
            "steps": [{"step_no": 1, "template": "Hi", "delay_days": 0}], **extra})

    def test_the_text_is_served(self, client):
        r = client.get("/launch/standing-lawful-basis")
        assert r.status_code == 200
        assert r.json() == {"version": standing.VERSION, "text": standing.TEXT,
                            "default_days": 30, "max_days": 365}

    def test_create_defaults_to_off(self, client, verified_strategy):
        r = self._create(client, verified_strategy)
        assert r.status_code == 201, r.text
        assert r.json()["auto_enroll"] is False

    def test_create_with_auto_enroll_and_a_month(
            self, client, db_session, verified_strategy, test_user, verified_leads,
            gmail_account):
        """No duration given: auto-enrol ends 30 days after switch-on, the
        sequence itself gets NO end date, and after the 30 days nothing enrols."""
        before = datetime.now(timezone.utc)
        r = self._create(client, verified_strategy, **_confirm_body())
        after = datetime.now(timezone.utc)
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["auto_enroll"] is True and body["campaign_ends_at"] is None
        seq = db_session.get(m.Sequence, uuid.UUID(body["id"]))
        assert seq.auto_enroll_text_version == standing.VERSION
        assert seq.auto_enroll_confirmed_by_user_id == test_user.id
        ends_at = _utc(seq.auto_enroll_ends_at)
        assert before + timedelta(days=30) <= ends_at <= after + timedelta(days=30)
        assert datetime.fromisoformat(body["auto_enroll_ends_at"]).replace(
            tzinfo=timezone.utc) == ends_at

        late = standing.enroll_new_leads(db_session, verified_strategy,
                                         now=ends_at + timedelta(seconds=1))
        assert (late["enrolled"], late["reason"]) == (0, "auto_enroll_ended")
        assert _enrollments(db_session, seq) == []
        assert standing.enroll_new_leads(
            db_session, verified_strategy, now=ends_at - timedelta(days=1))["enrolled"] == 3

    def test_create_with_a_chosen_duration(self, client, db_session, verified_strategy):
        before = datetime.now(timezone.utc)
        r = self._create(client, verified_strategy, auto_enroll_days=7, **_confirm_body())
        assert r.status_code == 201, r.text
        seq = db_session.get(m.Sequence, uuid.UUID(r.json()["id"]))
        ends_at = _utc(seq.auto_enroll_ends_at)
        assert before + timedelta(days=7) <= ends_at <= before + timedelta(days=7, minutes=5)

    @pytest.mark.parametrize("days", [0, 366])
    def test_a_duration_outside_one_to_365_days_is_422(self, client, db_session,
                                                       verified_strategy, days):
        r = self._create(client, verified_strategy, auto_enroll_days=days, **_confirm_body())
        assert r.status_code == 422, r.text
        assert db_session.execute(select(m.Sequence)).scalars().all() == []

    def test_patch_changes_the_end_date_and_needs_the_confirmation(
            self, client, db_session, standing_sequence):
        bare = client.patch(f"/sequences/{standing_sequence.id}", json={"auto_enroll_days": 60})
        assert bare.status_code == 422, bare.text
        assert bare.json()["detail"]["error"] == "standing_confirmation_required"
        db_session.refresh(standing_sequence)
        assert _utc(standing_sequence.auto_enroll_ends_at) == NOW + timedelta(days=30)

        before = datetime.now(timezone.utc)
        r = client.patch(f"/sequences/{standing_sequence.id}",
                         json={"auto_enroll_days": 60, **_confirm_body()})
        assert r.status_code == 200, r.text
        db_session.refresh(standing_sequence)
        ends_at = _utc(standing_sequence.auto_enroll_ends_at)
        assert before + timedelta(days=60) <= ends_at <= before + timedelta(days=60, minutes=5)

    def test_patch_a_duration_on_a_sequence_that_is_off_is_422(
            self, client, db_session, email_sequence):
        r = client.patch(f"/sequences/{email_sequence.id}", json={"auto_enroll_days": 60})
        assert r.status_code == 422, r.text
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False
        assert email_sequence.auto_enroll_ends_at is None

    def test_the_sequence_shows_its_end_date_and_last_run(
            self, client, db_session, verified_strategy, standing_sequence, verified_leads):
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        r = client.get(f"/sequences/{standing_sequence.id}")
        assert r.status_code == 200, r.text
        seq = r.json()["sequence"]
        assert seq["auto_enroll_ends_at"] is not None
        assert seq["auto_enroll_last_run_at"] is not None
        assert seq["auto_enroll_last_reason"] == "campaign_paused"
        assert seq["auto_enroll_last_enrolled"] == 0

    def test_an_api_key_cannot_switch_it_on(self, client, db_session, test_user,
                                            email_sequence):
        _row, key = api_keys.create(db_session, test_user.id, "zapier")
        db_session.commit()

        r = client.patch(f"/sequences/{email_sequence.id}", json=_confirm_body(),
                         headers={"Authorization": "", "X-API-Key": key})

        assert r.status_code == 403, r.text
        assert r.json()["detail"]["error"] == "standing_enrollment_forbidden"
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False

    def test_a_manager_can_switch_it_on(self, client, db_session, test_user, email_sequence):
        from app.services import workspaces

        ws = workspaces.personal_workspace(db_session, test_user)
        manager = m.User(email="manager@leadpilot.dev", email_verified=True)
        db_session.add(manager)
        db_session.flush()
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=manager.id,
                                         role="manager"))
        db_session.commit()
        headers = {**auth_headers(manager), "X-Workspace-Id": str(ws.id)}

        r = client.patch(f"/sequences/{email_sequence.id}", headers=headers,
                         json=_confirm_body())

        assert r.status_code == 200, r.text
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is True
        # The PERSON who confirmed is the manager, in the owner's account.
        assert email_sequence.auto_enroll_confirmed_by_user_id == manager.id

    def _member(self, db, owner, role, can_manage_sequences=False):
        from app.services import workspaces

        ws = workspaces.personal_workspace(db, owner)
        member = m.User(email=f"{role}-create@leadpilot.dev", email_verified=True)
        db.add(member)
        db.flush()
        db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=member.id, role=role,
                                  can_manage_sequences=can_manage_sequences))
        db.commit()
        return member, {**auth_headers(member), "X-Workspace-Id": str(ws.id)}

    def _create_as(self, client, strategy, headers, **extra):
        return client.post(f"/strategies/{strategy.id}/sequences", headers=headers, json={
            "name": "Standing", "channel": "email",
            "steps": [{"step_no": 1, "template": "Hi", "delay_days": 0}], **extra})

    def test_an_sdr_cannot_create_one_switched_on(
            self, client, db_session, test_user, verified_strategy):
        # REQUIREMENT CHANGED (sequence-permissions): an sdr with no
        # can_manage_sequences grant is now refused ANY sequence creation by
        # _require_sequence_permission (403 sequence_permission_required,
        # tests/test_workspaces.py) before this route ever reaches the
        # standing-enrollment check. Granting it here isolates the gate this
        # test is actually about: _require_standing_actor needs manager or
        # above, which a can_manage_sequences grant does not confer.
        _sdr, headers = self._member(db_session, test_user, "sdr", can_manage_sequences=True)

        r = self._create_as(client, verified_strategy, headers, **_confirm_body())

        assert r.status_code == 403, r.text
        assert r.json()["detail"]["error"] == "standing_enrollment_forbidden"
        assert db_session.execute(select(m.Sequence)).scalars().all() == []
        # The same granted SDR may create the sequence WITHOUT the switch.
        plain = self._create_as(client, verified_strategy, headers)
        assert plain.status_code == 201, plain.text
        assert plain.json()["auto_enroll"] is False

    def test_an_api_key_cannot_create_one_switched_on(
            self, client, db_session, test_user, verified_strategy):
        _row, key = api_keys.create(db_session, test_user.id, "zapier")
        db_session.commit()
        headers = {"Authorization": "", "X-API-Key": key}

        r = self._create_as(client, verified_strategy, headers, **_confirm_body())

        assert r.status_code == 403, r.text
        assert r.json()["detail"]["error"] == "standing_enrollment_forbidden"
        assert db_session.execute(select(m.Sequence)).scalars().all() == []

    def test_a_manager_can_create_one_switched_on(
            self, client, db_session, test_user, verified_strategy):
        manager, headers = self._member(db_session, test_user, "manager")

        r = self._create_as(client, verified_strategy, headers, **_confirm_body())

        assert r.status_code == 201, r.text
        seq = db_session.get(m.Sequence, uuid.UUID(r.json()["id"]))
        assert seq.auto_enroll is True
        assert seq.auto_enroll_confirmed_by_user_id == manager.id

    def test_an_invalid_duration_from_the_service_has_the_coded_shape(self):
        """ERRORS.md section 5 shape. Reached from the service's own check;
        over HTTP the request model refuses the value first (the test above)."""
        from app.api import sequences as sequences_api

        error = sequences_api._standing_http_error(
            standing.DurationInvalid("auto_enroll_days must be between 1 and 365."))

        assert error.status_code == 422
        assert error.detail == {"error": "standing_duration_invalid",
                                "message": "auto_enroll_days must be between 1 and 365."}

    def test_the_sequence_shows_how_many_are_waiting_for_the_next_run(
            self, client, db_session, verified_strategy, standing_sequence, verified_leads):
        system_settings.set(db_session, "outreach_segment_max_recipients", 2)
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)

        seq = client.get(f"/sequences/{standing_sequence.id}").json()["sequence"]
        assert seq["auto_enroll_last_enrolled"] == 2
        assert seq["auto_enroll_last_held_back"] == 1

        verified_strategy.campaign_state = "paused_manual"      # refused before pacing
        db_session.commit()
        standing.enroll_new_leads(db_session, verified_strategy, now=NOW)
        seq = client.get(f"/sequences/{standing_sequence.id}").json()["sequence"]
        assert seq["auto_enroll_last_held_back"] is None

    def test_a_non_email_sequence_is_409_and_creates_nothing(
            self, client, db_session, verified_strategy):
        r = client.post(f"/strategies/{verified_strategy.id}/sequences", json={
            "name": "Standing", "channel": "linkedin",
            "steps": [{"step_no": 1, "template": "Hi", "delay_days": 0}], **_confirm_body()})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "standing_email_only"
        assert db_session.execute(select(m.Sequence)).scalars().all() == []

    def test_a_non_email_step_is_409_and_creates_nothing(
            self, client, db_session, verified_strategy):
        r = client.post(f"/strategies/{verified_strategy.id}/sequences", json={
            "name": "Standing", "channel": "email",
            "steps": [{"step_no": 1, "template": "Hi", "delay_days": 0},
                      {"step_no": 2, "template": "Hi", "delay_days": 2,
                       "channel": "linkedin"}], **_confirm_body()})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "standing_email_only"
        assert db_session.execute(select(m.Sequence)).scalars().all() == []

    def test_switching_on_while_autopilot_is_on_is_409(
            self, client, db_session, verified_strategy, email_sequence):
        _autopilot(db_session, verified_strategy)
        r = client.patch(f"/sequences/{email_sequence.id}", json=_confirm_body())
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "standing_autopilot_on"
        assert "Autopilot off" in detail["message"]
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False

    def test_creating_one_while_autopilot_is_on_is_409_and_creates_nothing(
            self, client, db_session, verified_strategy):
        _autopilot(db_session, verified_strategy)
        r = self._create(client, verified_strategy, **_confirm_body())
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "standing_autopilot_on"
        assert db_session.execute(select(m.Sequence)).scalars().all() == []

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
        # The hook runs on the wall clock, and the fixture's end date is 30
        # days after the fixed NOW (M-69): pin the end date it is compared to.
        standing_sequence.auto_enroll_ends_at = datetime.now(timezone.utc) + timedelta(days=30)
        db_session.commit()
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
            self, db_session, batch, standing_sequence, verified_leads, monkeypatch):
        """A stage the spend cap skipped returns without finalizing.

        This test used to pass with the hook's FINALIZED check removed: the
        hook runs on the wall clock and the fixture's end date (30 days after
        the fixed NOW) had passed, so nothing would have been enrolled either
        way. The end date is pinned as in the first test of this class (M-69),
        and the second half shows the stage is the ONLY thing in the way."""
        standing_sequence.auto_enroll_ends_at = datetime.now(timezone.utc) + timedelta(days=30)
        db_session.commit()
        monkeypatch.setattr(lead_tasks, "_run_stage", lambda impl, batch_id, task: {
            "skipped": "spend cap"})

        lead_tasks.finalize_lead_batch(None, batch_id=str(batch.id))

        db_session.refresh(batch)
        assert batch.stage is not m.BatchStage.FINALIZED
        assert _enrollments(db_session, standing_sequence) == []

        batch.stage = m.BatchStage.FINALIZED
        db_session.commit()
        lead_tasks.finalize_lead_batch(None, batch_id=str(batch.id))
        assert {e.lead_id for e in _enrollments(db_session, standing_sequence)} == {
            lead.id for lead in verified_leads}
