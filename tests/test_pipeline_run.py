"""Run Pipeline (docs/features/run-pipeline.md).

Founder requirement: "Every morning I open each client account's Pipeline
page and click Run Pipeline. It finds new leads and enrols them in my one
sequence. No more silent nothing."

What the button did before (measured on the base commit, kept as the RED run):
  * it answered `advance_queued: true` when nothing was queued -- a strategy
    without Autopilot enqueues nothing;
  * it dispatched EVERY tenant's due messages and counted them as this
    strategy's;
  * it started no sourcing and enrolled nobody unless Autopilot was on, and
    Autopilot sources one batch per strategy, ever (M-46);
  * it had no rate limit.

Pinned here, offline and deterministic (R-G6: SQLite session, fakeredis, an
explicit `now`, the Celery publish points stubbed and recorded):

  * one click starts ONE sourcing batch, with the strategy's known ICP;
  * a second click while that batch is in flight starts nothing (M-46);
  * a refused sourcing names its reason (plan room, spend cap, no ICP);
  * the standing-enrolment result is passed through unchanged;
  * Autopilot is reported as it is: queued or off;
  * dispatch touches ONLY this strategy's messages (R-C4);
  * another account's strategy answers 404;
  * the route is rate limited per strategy;
  * the connector tools return what the route returns;
  * the beat's unfiltered dispatch is unchanged.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import sequence_engine as engine
from app.services import spend_guard, system_settings
from app.services import standing_enrollment as standing
from app.workers import autopilot_tasks, lead_tasks, outreach_tasks

ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"]}


# --------------------------------------------------------------------------
# Seams: every publish point is recorded, none reaches a broker
# --------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def chains(monkeypatch) -> list[str]:
    """The sourcing chains a run would publish."""
    started: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
    return started


@pytest.fixture()
def advances(queued_jobs) -> list[str]:
    """The Autopilot advances a run enqueued. conftest's autouse `queued_jobs`
    stands in for `autopilot_tasks.enqueue_advance` with the real rule (an
    enabled Autopilot row, else nothing) and records instead of publishing."""
    return queued_jobs["autopilot"]


@pytest.fixture(autouse=True)
def sends(monkeypatch) -> list[str]:
    """The message ids a dispatch would hand to the send task."""
    queued: list[str] = []
    monkeypatch.setattr(outreach_tasks.send_message, "apply_async",
                        lambda args=None, **kw: queued.append(args[0]), raising=False)
    return queued


# --------------------------------------------------------------------------
# Builders
# --------------------------------------------------------------------------


def _batch(db, strategy, stage, *, icp=None) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50, stage=stage,
                        icp_criteria_json=icp, source_provider="fakesource",
                        verifier_provider="fakeverifier")
    db.add(batch)
    db.commit()
    return batch


def _batches(db, strategy) -> list[m.LeadBatch]:
    return list(db.execute(select(m.LeadBatch).where(
        m.LeadBatch.strategy_id == strategy.id).order_by(m.LeadBatch.created_at)
    ).scalars().all())


@pytest.fixture()
def with_icp(db_session, verified_strategy) -> m.LeadBatch:
    """An earlier, finished batch: where the strategy's ICP is on record."""
    return _batch(db_session, verified_strategy, m.BatchStage.FINALIZED, icp=ICP)


def _due_message(db, sequence, lead, *, minutes_ago=5, step_no=1) -> m.Message:
    row = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                    step_no=step_no, template="brief", subject="Hello", body="body",
                    status=m.MessageStatus.SCHEDULED,
                    scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago))
    db.add(row)
    db.commit()
    return row


def _other_tenant(db):
    """Another account: a verified, active strategy with one due message."""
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
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                          name="Theirs", status=m.SequenceStatus.ACTIVE)
    db.add(sequence)
    db.flush()
    lead = m.Lead(strategy_id=strategy.id, source="apollo", full_name="Their Lead",
                  title="Owner", company="Their Co", email="lead@theirs.example",
                  status=m.LeadStatus.VERIFIED)
    db.add(lead)
    db.commit()
    message = _due_message(db, sequence, lead)
    return other, strategy, message


def _run(client, strategy):
    return client.post(f"/strategies/{strategy.id}/run-outbound")


def _stand(db, sequence, user):
    """Switch auto-enrol on today: the route enrols at the real clock, and a
    confirmation given at a fixed past instant can have run out by then."""
    return standing.set_auto_enroll(
        db, sequence, enabled=True, confirmed=True, text_version=standing.VERSION,
        actor_id=user.id, owner_id=user.id, now=datetime.now(timezone.utc))


@pytest.fixture()
def standing_calls(monkeypatch) -> list[dict]:
    """Every dict the REAL enroll_new_leads returned during the test."""
    returned: list[dict] = []
    real = standing.enroll_new_leads

    def spy(db, strategy, **kwargs):
        out = real(db, strategy, **kwargs)
        returned.append(dict(out))
        return out

    monkeypatch.setattr(standing, "enroll_new_leads", spy)
    return returned


# --------------------------------------------------------------------------
# Sourcing
# --------------------------------------------------------------------------


class TestSourcing:
    def test_a_click_starts_one_batch_with_the_strategys_icp(
            self, client, db_session, verified_strategy, with_icp, chains):
        r = _run(client, verified_strategy)

        assert r.status_code == 202, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["nothing_happened"] is False
        assert body["sourcing"] == "started"
        assert body["sourcing_reason"] is None
        fresh = [b for b in _batches(db_session, verified_strategy) if b.id != with_icp.id]
        assert len(fresh) == 1, "exactly one new batch"
        batch = fresh[0]
        assert body["sourcing_batch_id"] == str(batch.id)
        assert batch.stage is m.BatchStage.SOURCING
        # The daily job's own size: one number, not a second one (M-64).
        assert batch.requested_leads == lead_tasks.AUTO_DISCOVERY_LEADS_PER_RUN
        assert body["sourcing_requested_leads"] == batch.requested_leads
        # Never an unfiltered search: the batch carries the ICP on record.
        assert batch.icp_criteria_json == ICP
        assert chains == [str(batch.id)], "the chain must actually be published"
        assert "lead" in body["summary"].lower()

    def test_a_second_click_while_a_batch_is_in_flight_starts_nothing(
            self, client, db_session, verified_strategy, with_icp, chains):
        first = _run(client, verified_strategy).json()
        second = _run(client, verified_strategy).json()

        assert first["sourcing"] == "started"
        assert second["sourcing"] == "in_flight"
        assert second["sourcing_batch_id"] == first["sourcing_batch_id"]
        assert second["sourcing_reason"] == "batch_in_flight"
        assert len(_batches(db_session, verified_strategy)) == 2      # with_icp + one
        assert len(chains) == 1, "a double start pays the providers twice (M-46)"

    @pytest.mark.parametrize("stage", [m.BatchStage.ENRICHING, m.BatchStage.FINDING_EMAILS,
                                       m.BatchStage.VERIFYING])
    def test_any_live_stage_blocks_a_new_batch(
            self, client, db_session, verified_strategy, with_icp, chains, stage):
        _batch(db_session, verified_strategy, stage, icp=ICP)

        assert _run(client, verified_strategy).json()["sourcing"] == "in_flight"
        assert chains == []

    def test_a_failed_batch_does_not_block_the_next_click(
            self, client, db_session, verified_strategy, chains):
        _batch(db_session, verified_strategy, m.BatchStage.FAILED, icp=ICP)

        assert _run(client, verified_strategy).json()["sourcing"] == "started"
        assert len(chains) == 1

    def test_no_plan_room_is_refused_with_its_reason(
            self, client, db_session, verified_strategy, with_icp, chains, monkeypatch):
        monkeypatch.setattr(lead_tasks, "strategy_lead_room", lambda db, sid: 0)

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "refused"
        assert body["sourcing_reason"] == "plan_lead_room"
        assert chains == [] and len(_batches(db_session, verified_strategy)) == 1
        assert body["nothing_happened"] is True
        assert "lead limit" in body["nothing_happened_reason"]
        assert "lead limit" in body["summary"]

    def test_the_spend_cap_is_refused_with_its_reason(
            self, client, db_session, test_user, verified_strategy, with_icp, chains):
        system_settings.set(db_session, spend_guard.FLAG, True)
        spend_guard.set_cap(db_session, test_user.id, cap_usd=1.0, email_alerts=False)
        db_session.add(m.ApiUsage(
            user_id=test_user.id, provider="anthropic", model="fake", purpose="pipeline",
            calls=1, input_tokens=0, output_tokens=0, cost_micros=2_000_000,
            ts=datetime.now(timezone.utc)))
        db_session.commit()

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "refused"
        assert body["sourcing_reason"] == "monthly_spend_cap_reached"
        assert chains == [] and len(_batches(db_session, verified_strategy)) == 1
        assert "spend cap" in body["summary"]

    def test_no_icp_on_record_is_refused_and_never_searches_unfiltered(
            self, client, db_session, verified_strategy, chains):
        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "refused"
        assert body["sourcing_reason"] == "no_icp"
        assert chains == [] and _batches(db_session, verified_strategy) == []
        assert body["nothing_happened"] is True
        assert "Find leads" in body["nothing_happened_reason"]

    def test_autopilots_cached_icp_wins_over_an_older_batch(
            self, client, db_session, verified_strategy, with_icp):
        """update_icp writes the Autopilot row; its text promises the next
        run-outbound uses it."""
        newer = {"titles": ["Facilities Manager"], "locations": ["Ohio"]}
        db_session.add(m.AutopilotLaunch(strategy_id=verified_strategy.id, enabled=False,
                                         icp_json=newer))
        db_session.commit()

        body = _run(client, verified_strategy).json()

        batch = db_session.get(m.LeadBatch, uuid.UUID(body["sourcing_batch_id"]))
        assert batch.icp_criteria_json == newer


# --------------------------------------------------------------------------
# Enrolment
# --------------------------------------------------------------------------


class TestEnrolment:
    def test_the_standing_result_is_passed_through_as_is(
            self, client, db_session, test_user, verified_strategy, with_icp,
            email_sequence, verified_leads, gmail_account, standing_calls):
        _stand(db_session, email_sequence, test_user)

        body = _run(client, verified_strategy).json()

        assert body["standing_sequence"] is True
        assert len(standing_calls) == 1, "enrolment runs once per click"
        # Whatever the service returned, key for key: nothing added, dropped
        # or reworded on the way out.
        assert body["enrollment"] == standing_calls[0]
        assert body["enrollment"]["sequence_id"] == str(email_sequence.id)
        assert body["enrollment"]["enrolled"] == 3
        assert body["enrollment"]["held_back"] == 0
        assert body["enrollment"]["reason"] is None
        rows = db_session.execute(select(m.SequenceEnrollment).where(
            m.SequenceEnrollment.sequence_id == email_sequence.id)).scalars().all()
        assert {e.lead_id for e in rows} == {lead.id for lead in verified_leads}
        assert "3" in body["summary"]

    def test_a_standing_refusal_keeps_its_reason(
            self, client, db_session, test_user, verified_strategy, with_icp,
            email_sequence, verified_leads, gmail_account, standing_calls):
        _stand(db_session, email_sequence, test_user)
        email_sequence.auto_enroll_text_version = "an-older-text"
        db_session.commit()

        body = _run(client, verified_strategy).json()

        assert body["enrollment"] == standing_calls[0]
        assert body["enrollment"]["enrolled"] == 0
        assert body["enrollment"]["reason"] == standing.CONFIRMATION_STALE
        assert "confirm" in body["summary"]

    def test_no_standing_sequence_enrols_nobody_and_says_so(
            self, client, db_session, verified_strategy, with_icp, email_sequence,
            verified_leads, gmail_account):
        body = _run(client, verified_strategy).json()

        assert body["standing_sequence"] is False
        assert body["enrollment"] is None
        assert db_session.execute(select(m.SequenceEnrollment)).scalars().all() == []


# --------------------------------------------------------------------------
# Autopilot: the true result
# --------------------------------------------------------------------------


class TestAutopilot:
    def test_off_is_reported_as_off(self, client, verified_strategy, with_icp, advances):
        body = _run(client, verified_strategy).json()

        assert advances == []
        assert body["autopilot"] == "off"
        assert body["advance_queued"] is False, (
            "the route answered advance_queued: true while enqueuing nothing")

    def test_on_is_queued(self, client, db_session, verified_strategy, with_icp, advances):
        db_session.add(m.AutopilotLaunch(strategy_id=verified_strategy.id, enabled=True))
        db_session.commit()

        body = _run(client, verified_strategy).json()

        assert advances == [str(verified_strategy.id)]
        assert body["autopilot"] == "queued" and body["advance_queued"] is True


# --------------------------------------------------------------------------
# Dispatch: this strategy only (R-C4)
# --------------------------------------------------------------------------


class TestDispatch:
    def test_only_this_strategys_due_messages_are_dispatched(
            self, client, db_session, verified_strategy, with_icp, email_sequence,
            verified_leads, sends):
        mine = _due_message(db_session, email_sequence, verified_leads[0])
        _other, _their_strategy, theirs = _other_tenant(db_session)

        body = _run(client, verified_strategy).json()

        assert sends == [str(mine.id)], "another tenant's message was dispatched"
        assert body["messages_dispatched_now"] == 1
        db_session.refresh(theirs)
        assert theirs.status is m.MessageStatus.SCHEDULED

    def test_another_tenants_paused_enrollment_is_not_resumed_by_my_click(
            self, client, db_session, verified_strategy, with_icp):
        _other, their_strategy, theirs = _other_tenant(db_session)
        enrollment = m.SequenceEnrollment(
            sequence_id=theirs.sequence_id, lead_id=theirs.lead_id,
            status=m.EnrollmentStatus.PAUSED,
            paused_until=datetime.now(timezone.utc) - timedelta(hours=1))
        db_session.add(enrollment)
        db_session.commit()

        _run(client, verified_strategy)

        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.PAUSED

    def test_nothing_due_and_nothing_else_is_nothing_happened(
            self, client, db_session, verified_strategy, sends):
        """No ICP, no standing sequence, Autopilot off, nothing due."""
        body = _run(client, verified_strategy).json()

        assert body["ok"] is True                # nothing FAILED
        assert body["nothing_happened"] is True
        assert body["messages_dispatched_now"] == 0
        assert body["nothing_happened_reason"]
        assert body["summary"].startswith("Nothing happened")

    def test_the_beats_unfiltered_dispatch_is_unchanged(
            self, db_session, verified_strategy, email_sequence, verified_leads):
        """No strategy filter: every tenant's due message, and due paused
        enrollments resumed -- exactly as before."""
        mine = _due_message(db_session, email_sequence, verified_leads[0])
        _other, _their_strategy, theirs = _other_tenant(db_session)
        enrollment = m.SequenceEnrollment(
            sequence_id=theirs.sequence_id, lead_id=theirs.lead_id,
            status=m.EnrollmentStatus.PAUSED,
            paused_until=datetime.now(timezone.utc) - timedelta(hours=1))
        db_session.add(enrollment)
        db_session.commit()
        queued: list[str] = []

        out = outreach_tasks.dispatch_due_messages_impl(
            db_session, enqueue=lambda mid, countdown: queued.append(mid))

        assert set(out) == {str(mine.id), str(theirs.id)} == set(queued)
        db_session.refresh(enrollment)
        assert enrollment.status is m.EnrollmentStatus.ACTIVE

    def test_the_filter_follows_the_sequence_not_only_the_lead(
            self, db_session, verified_strategy, email_sequence, verified_leads):
        """A message has no strategy_id (M-88): the strategy is the one its
        SEQUENCE belongs to."""
        mine = _due_message(db_session, email_sequence, verified_leads[0])
        _other, their_strategy, theirs = _other_tenant(db_session)
        queued: list[str] = []

        def record(mid, countdown):
            queued.append(mid)

        out = outreach_tasks.dispatch_due_messages_impl(
            db_session, enqueue=record, strategy_id=their_strategy.id)
        assert out == [str(theirs.id)] == queued

        queued.clear()
        out = outreach_tasks.dispatch_due_messages_impl(
            db_session, enqueue=record, strategy_id=verified_strategy.id)
        assert out == [str(mine.id)]

    def test_a_paused_campaign_still_dispatches_nothing_when_scoped(
            self, db_session, verified_strategy, email_sequence, verified_leads):
        _due_message(db_session, email_sequence, verified_leads[0])
        verified_strategy.campaign_state = engine.CAMPAIGN_PAUSED_BOUNCE
        db_session.commit()

        out = outreach_tasks.dispatch_due_messages_impl(
            db_session, enqueue=lambda mid, countdown: None,
            strategy_id=verified_strategy.id)

        assert out == []


# --------------------------------------------------------------------------
# The route: tenancy, preconditions, rate limit
# --------------------------------------------------------------------------


class TestRoute:
    def test_another_tenants_strategy_is_404_and_untouched(
            self, client, db_session, chains, sends):
        _other, their_strategy, theirs = _other_tenant(db_session)
        _batch(db_session, their_strategy, m.BatchStage.FINALIZED, icp=ICP)

        r = _run(client, their_strategy)

        assert r.status_code == 404, r.text
        assert chains == [] and sends == []
        assert len(_batches(db_session, their_strategy)) == 1

    def test_an_unverified_strategy_is_still_409(self, client, db_session, verified_strategy,
                                                 chains):
        verified_strategy.status = m.StrategyStatus.RESEARCHING
        db_session.commit()

        r = _run(client, verified_strategy)

        assert r.status_code == 409, r.text
        assert "requires a verified strategy" in r.json()["detail"]
        assert chains == []

    def test_a_paused_campaign_is_still_409(self, client, db_session, verified_strategy,
                                            with_icp, chains):
        verified_strategy.campaign_state = engine.CAMPAIGN_PAUSED_BOUNCE
        db_session.commit()

        r = _run(client, verified_strategy)

        assert r.status_code == 409, r.text
        assert "campaign is paused" in r.json()["detail"]
        assert chains == []

    def test_the_route_is_rate_limited_per_strategy(
            self, client, db_session, test_user, verified_strategy, with_icp, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_LEADS_SOURCE", 2)
        second = m.Strategy(product_id=verified_strategy.product_id,
                            flow_type=m.FlowType.WITH_CLIENTS,
                            status=m.StrategyStatus.VERIFIED)
        db_session.add(second)
        db_session.commit()

        assert _run(client, verified_strategy).status_code == 202
        assert _run(client, verified_strategy).status_code == 202
        r = _run(client, verified_strategy)
        assert r.status_code == 429, r.text
        assert r.json()["detail"]["error"] == "rate_limit_exceeded"
        # One click per strategy per morning: a second strategy has its own bucket.
        assert _run(client, second).status_code == 202

    def test_a_stopped_loop_starts_no_second_batch(
            self, client, db_session, verified_strategy, with_icp, chains, monkeypatch):
        monkeypatch.setattr(settings, "RATE_LIMIT_LEADS_SOURCE", 1)

        assert _run(client, verified_strategy).status_code == 202
        for _ in range(5):
            assert _run(client, verified_strategy).status_code == 429
        assert len(chains) == 1

    def test_the_route_is_in_the_rate_limit_ordering_guard(self):
        from tests.test_rate_limit_ordering import RATE_LIMITED_ROUTES

        assert ("/strategies/{strategy_id}/run-outbound", "POST") in RATE_LIMITED_ROUTES


# --------------------------------------------------------------------------
# The service itself (what the route and both connector tools call)
# --------------------------------------------------------------------------


class TestService:
    def test_run_reports_every_step_for_one_strategy(
            self, db_session, test_user, verified_strategy, with_icp, email_sequence,
            verified_leads, gmail_account, fake_claude, chains, advances, sends):
        from app.services import pipeline_run

        _stand(db_session, email_sequence, test_user)

        result = pipeline_run.run(db_session, verified_strategy, test_user)

        assert set(result) >= {"strategy_id", "ok", "summary", "nothing_happened",
                               "nothing_happened_reason", "sourcing", "sourcing_reason",
                               "sourcing_batch_id", "standing_sequence", "enrollment",
                               "autopilot", "messages_dispatched_now", "advance_queued"}
        assert result["strategy_id"] == str(verified_strategy.id)
        assert result["ok"] is True and result["nothing_happened"] is False
        assert result["sourcing"] == "started" and len(chains) == 1
        assert result["enrollment"]["enrolled"] == 3
        assert result["autopilot"] == "off" and advances == []

    def test_enrolment_does_not_depend_on_the_hour_the_button_is_pressed(
            self, db_session, test_user, verified_strategy, with_icp, email_sequence,
            verified_leads, gmail_account, fake_claude):
        """A weekend night is outside every send window. Enrolment still
        happens -- the step is scheduled for the next window, not refused --
        and `now` reaches the standing service."""
        from app.services import pipeline_run

        _stand(db_session, email_sequence, test_user)
        today = datetime.now(timezone.utc)
        saturday_night = (today + timedelta(days=(5 - today.weekday()) % 7 + 7)).replace(
            hour=23, minute=30, second=0, microsecond=0)

        result = pipeline_run.run(db_session, verified_strategy, test_user,
                                  now=saturday_night, enqueue=lambda mid, countdown: None)

        assert result["enrollment"]["enrolled"] == 3
        scheduled = db_session.execute(select(m.Message.scheduled_at)).scalars().all()
        assert len(scheduled) == 3
        assert all(at.replace(tzinfo=timezone.utc) > saturday_night for at in scheduled)
        assert result["messages_dispatched_now"] == 0

    def test_a_failing_step_is_reported_not_hidden_and_the_rest_still_run(
            self, db_session, test_user, verified_strategy, with_icp, email_sequence,
            verified_leads, sends, monkeypatch):
        from app.services import pipeline_run

        mine = _due_message(db_session, email_sequence, verified_leads[0])

        def boom(db, strategy_id):
            raise RuntimeError("broker down")

        monkeypatch.setattr(autopilot_tasks, "enqueue_advance", boom)

        result = pipeline_run.run(db_session, verified_strategy, test_user)

        assert result["ok"] is False
        assert result["errors"] == ["autopilot"]
        assert result["autopilot"] == "error"
        assert "broker down" not in str(result), "exception text must not reach a response"
        assert result["sourcing"] == "started"
        assert sends == [str(mine.id)]
