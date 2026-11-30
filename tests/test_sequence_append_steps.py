"""POST /sequences/{id}/steps: append steps to the END of a live cadence
(docs/features/sequence-append-steps.md). The last class pins who receives a
new step and who does not. Offline and deterministic (R-G6)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.config import settings
from app.core.plans import PLANS, SEQUENCE_STEP_CAP
from app.db import models as m
from app.services import adversarial_review, autopilot, sequence_admin, sequence_completion
from app.services import sequence_engine as engine
from app.workers import outreach_tasks
from tests.conftest import auth_headers

NOW = datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc)
BRIEF = "Share one short customer story and ask whether a call next week suits."
BLOCKED = "Tell them results are guaranteed, act now."
SENT, SCHEDULED = m.MessageStatus.SENT, m.MessageStatus.SCHEDULED
ACTIVE, COMPLETED, STOPPED = (m.EnrollmentStatus.ACTIVE, m.EnrollmentStatus.COMPLETED,
                              m.EnrollmentStatus.STOPPED)


def _post(client, seq, *steps, **kwargs):
    return client.post(f"/sequences/{seq.id}/steps", json={"steps": list(steps)}, **kwargs)


def _steps(db, seq) -> list[m.SequenceStep]:
    db.expire_all()
    return sorted(db.get(m.Sequence, seq.id).steps, key=lambda s: s.step_no)


def _grow(db, seq, total: int, plan: str, user) -> None:
    user.plan = plan
    db.add_all(m.SequenceStep(sequence_id=seq.id, step_no=n, template="b", delay_days=3)
               for n in range(4, total + 1))
    db.commit()


def _message(db, seq, lead, step_no: int, status=SENT) -> m.Message:
    row = m.Message(sequence_id=seq.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                    step_no=step_no, template="brief", subject="Hi", body="body",
                    status=status, sent_at=NOW if status is SENT else None)
    db.add(row)
    db.commit()
    return row


def _enrollment(db, seq, lead, status, current_step: int) -> m.SequenceEnrollment:
    row = m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead.id, status=status,
                               current_step=current_step, planned_steps=3)
    db.add(row)
    db.commit()
    return row


class TestAppend:
    def test_new_steps_land_after_the_last_one_and_nothing_else_moves(
            self, client, db_session, email_sequence, verified_leads):
        """On an ACTIVE sequence that has already SENT: the frozen case."""
        _message(db_session, email_sequence, verified_leads[0], 1)
        before = [(s.step_no, s.template, s.delay_days) for s in _steps(db_session, email_sequence)]
        old_hash = adversarial_review.content_hash(email_sequence)

        r = _post(client, email_sequence, {"template": BRIEF, "delay_days": 5},
                  {"template": BRIEF + " Second angle."})
        assert r.status_code == 201, r.text
        after = _steps(db_session, email_sequence)
        assert [(s.step_no, s.template, s.delay_days) for s in after[:3]] == before
        assert [(s.step_no, s.delay_days) for s in after[3:]] == [(4, 5), (5, 3)]
        assert after[3].template == BRIEF
        assert r.json()["added_step_nos"] == [4, 5] and r.json()["step_count"] == 5
        # The launch review is keyed on content: the next enrolment is reviewed
        # again, and an earlier override no longer applies.
        assert adversarial_review.content_hash(
            db_session.get(m.Sequence, email_sequence.id)) != old_hash

    def test_another_accounts_sequence_is_404(self, client, db_session, email_sequence):
        other = m.User(email="other@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.commit()
        assert _post(client, email_sequence, {"template": BRIEF},
                     headers=auth_headers(other)).status_code == 404
        assert len(_steps(db_session, email_sequence)) == 3

    @pytest.mark.parametrize("step, needle", [
        # Append-only by construction: the caller cannot choose a step number.
        ({"template": BRIEF, "step_no": 2}, "unexpected_keyword_argument"),
        # ...and a new step is held to the rules step creation uses.
        ({"template": BRIEF, "linkedin_action": "connect"}, "only valid on LinkedIn steps"),
        ({"template": BRIEF, "channel": "whatsapp"}, "must reference a whatsapp_template_id"),
        ({"template": BRIEF, "whatsapp_kind": "text"}, "only valid on WhatsApp steps"),
    ])
    def test_a_malformed_step_is_refused_and_adds_nothing(
            self, client, db_session, email_sequence, step, needle):
        r = _post(client, email_sequence, {"template": BRIEF}, step)
        assert r.status_code == 422 and needle in r.text, r.text
        assert len(_steps(db_session, email_sequence)) == 3

    def test_a_win_back_sequence_is_refused_not_half_guarded(
            self, client, db_session, email_sequence):
        email_sequence.audience = "customers"
        db_session.commit()
        assert _post(client, email_sequence, {"template": BRIEF}).status_code == 422
        assert len(_steps(db_session, email_sequence)) == 3


class TestLimits:
    def test_the_plans_own_limit_refuses_with_plan_limit_exceeded(
            self, client, db_session, email_sequence, test_user):
        assert PLANS[test_user.plan or "free"]["max_sequence_steps"] == 5
        r = _post(client, email_sequence, *[{"template": BRIEF}] * 3)
        assert r.status_code == 402, r.text
        assert r.json()["detail"]["error"] == "plan_limit_exceeded"
        assert r.json()["detail"]["limit"] == "max_sequence_steps"
        assert len(_steps(db_session, email_sequence)) == 3, "all or nothing"

    def test_autopilots_ceiling_does_not_clamp_what_the_plan_sells(
            self, client, db_session, email_sequence, test_user):
        """M-73: `autopilot.MAX_STEPS` bounds what AUTOPILOT writes. Clamping
        a person's append to it would make a 10-step plan buy 7."""
        assert PLANS["starter"]["max_sequence_steps"] > autopilot.MAX_STEPS
        _grow(db_session, email_sequence, autopilot.MAX_STEPS, "starter", test_user)
        r = _post(client, email_sequence, {"template": BRIEF})
        assert r.status_code == 201, r.text
        assert r.json()["step_count"] == autopilot.MAX_STEPS + 1

    def test_the_absolute_cap_holds_whatever_the_plan(
            self, client, db_session, email_sequence, test_user):
        _grow(db_session, email_sequence, SEQUENCE_STEP_CAP - 1, "scale", test_user)
        r = _post(client, email_sequence, *[{"template": BRIEF}] * 2)
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "sequence_step_cap_exceeded"
        assert len(_steps(db_session, email_sequence)) == SEQUENCE_STEP_CAP - 1


class TestTheLaunchReviewIsNotBypassed:
    """That review runs at ENROLMENT, so a step added later would reach
    in-flight enrollments unreviewed. Its blocking rules run on the new steps."""

    def test_a_brief_the_review_would_block_is_refused(self, client, db_session, email_sequence):
        r = _post(client, email_sequence, {"template": BRIEF}, {"template": BLOCKED})
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "sequence_step_review_blocked"
        assert {f["step_no"] for f in detail["findings"]} == {5}
        assert all(f["severity"] == "block" for f in detail["findings"])
        assert len(_steps(db_session, email_sequence)) == 3, "the clean step is not kept either"

    def test_an_existing_steps_finding_does_not_freeze_the_cadence_again(
            self, client, db_session, email_sequence):
        _steps(db_session, email_sequence)[0].template = BLOCKED
        db_session.commit()
        assert _post(client, email_sequence, {"template": BRIEF}).status_code == 201


class TestWhoReceivesTheNewStep:
    def test_an_active_enrollment_picks_it_up_when_its_last_step_sends(
            self, db_session, email_sequence, verified_leads, test_user):
        """schedule_next_step reads the steps LIVE: nothing is migrated."""
        row = _enrollment(db_session, email_sequence, verified_leads[0], ACTIVE, 2)
        last = _message(db_session, email_sequence, verified_leads[0], 3)
        out = sequence_admin.append_steps(
            db_session, email_sequence, [sequence_admin.NewStep(template=BRIEF)], owner=test_user)
        assert out["enrollments"]["continuing"] == 1
        queued = engine.schedule_next_step(db_session, last, now=NOW)
        assert queued is not None and (queued.step_no, queued.template) == (4, BRIEF)
        assert queued.status is SCHEDULED and queued.scheduled_at > NOW
        db_session.refresh(row)
        assert row.status is ACTIVE and row.current_step == 3
        # It is now enrolled into 4 steps: left at 3, a stop before step 4
        # would be reported by sequence_completion as "received every step".
        assert row.planned_steps == 4
        row.steps_sent, row.status = 3, STOPPED
        assert sequence_completion.outcome_of(row) == "dropped"

    def test_without_the_append_that_same_send_completes_the_enrollment(
            self, db_session, email_sequence, verified_leads):
        """The control: the state the next test starts from."""
        row = _enrollment(db_session, email_sequence, verified_leads[0], ACTIVE, 2)
        last = _message(db_session, email_sequence, verified_leads[0], 3)
        assert engine.schedule_next_step(db_session, last, now=NOW) is None
        db_session.refresh(row)
        assert row.status is COMPLETED

    def test_a_completed_enrollment_is_counted_and_left_exactly_as_it_was(
            self, db_session, email_sequence, verified_leads, test_user):
        """Its cadence ENDED. Mailing it again is a product and compliance
        decision, so the append reports it and touches nothing."""
        done, stopped, live = verified_leads
        rows = [_enrollment(db_session, email_sequence, done, COMPLETED, 3),
                _enrollment(db_session, email_sequence, stopped, STOPPED, 1),
                _enrollment(db_session, email_sequence, live, ACTIVE, 1)]
        _message(db_session, email_sequence, done, 3)
        _message(db_session, email_sequence, live, 2, status=SCHEDULED)
        messages_before = len(db_session.execute(select(m.Message.id)).all())
        out = sequence_admin.append_steps(
            db_session, email_sequence, [sequence_admin.NewStep(template=BRIEF)], owner=test_user)
        assert out["enrollments"] == {"continuing": 1, "completed_not_resumed": 1, "stopped": 1}
        for row in rows:
            db_session.refresh(row)
        assert [r.status for r in rows] == [COMPLETED, STOPPED, ACTIVE]
        assert [r.planned_steps for r in rows] == [3, 3, 4]
        assert len(db_session.execute(select(m.Message.id)).all()) == messages_before, (
            "appending schedules nothing by itself")
        # The follow-up sweep, the only other creator of a step's message,
        # reads ACTIVE enrollments only -- however long ago step 3 went.
        due = outreach_tasks.check_followup_due_impl(
            db_session, now=datetime(2027, 3, 1, tzinfo=timezone.utc), enqueue=lambda *a: None)
        assert str(rows[0].id) not in {enrollment_id for enrollment_id, _ in due}


class TestAbuseAndRaces:
    """Review round 2 (S-7, S-9, Minor 1). Deterministic: the limiter runs
    on the suite's fakeredis and the race is forced, not timed (R-G6)."""

    def test_a_brief_is_capped_at_the_connectors_own_length(
            self, client, db_session, email_sequence):
        cap = sequence_admin.STEP_BRIEF_MAX_CHARS
        assert _post(client, email_sequence, {"template": "x" * (cap + 1)}).status_code == 422
        assert len(_steps(db_session, email_sequence)) == 3
        assert _post(client, email_sequence, {"template": "x" * cap}).status_code == 201

    def test_the_route_is_rate_limited_and_a_malformed_body_costs_nothing(
            self, client, db_session, email_sequence, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_CRM_WRITE", 1)
        assert _post(client, email_sequence, {"template": ""}).status_code == 422
        assert _post(client, email_sequence, {"template": BRIEF}).status_code == 201
        r = _post(client, email_sequence, {"template": BRIEF})
        assert r.status_code == 429, r.text
        assert r.json()["detail"]["error"] == "rate_limit_exceeded"
        assert len(_steps(db_session, email_sequence)) == 4

    def test_losing_a_race_for_the_step_number_is_a_409_and_a_retry_works(
            self, client, db_session, email_sequence, monkeypatch):
        """Two appends read the same last step. The unique constraint stops
        the duplicate; the loser must be told so, not handed a 500."""
        real = sequence_admin.validate_step_channels

        def a_rival_takes_step_4_first(db, steps, **kwargs):
            real(db, steps, **kwargs)
            db.add(m.SequenceStep(sequence_id=email_sequence.id, step_no=4,
                                  template="the rival's step", delay_days=3))
            db.flush()

        monkeypatch.setattr(sequence_admin, "validate_step_channels", a_rival_takes_step_4_first)
        r = _post(client, email_sequence, {"template": BRIEF})
        assert r.status_code == 409, r.text
        assert r.json()["detail"]["error"] == "sequence_step_conflict"
        monkeypatch.setattr(sequence_admin, "validate_step_channels", real)
        assert _post(client, email_sequence, {"template": BRIEF}).status_code == 201

    def test_another_accounts_sequence_answers_exactly_like_a_missing_one(
            self, client, db_session, email_sequence):
        """S-9: a different 404 message told a caller which ids exist."""
        other = m.User(email="other@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.commit()
        theirs = _post(client, email_sequence, {"template": BRIEF}, headers=auth_headers(other))
        missing = client.post(f"/sequences/{uuid.uuid4()}/steps",
                              json={"steps": [{"template": BRIEF}]})
        assert theirs.status_code == missing.status_code == 404
        assert theirs.json() == missing.json()
