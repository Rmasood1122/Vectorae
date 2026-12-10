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
from app.services import lead_batch_resume, pipeline_run, spend_guard, system_settings
from app.services import sequence_engine as engine
from app.services import standing_enrollment as standing
from app.workers import autopilot_tasks, lead_tasks, outreach_tasks

ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"]}

#: THE clock of every test in this file (M-69): a Wednesday, 10:17 UTC. The
#: service reads the time once (`pipeline_run._now`, pinned by the autouse
#: `clock` fixture) and hands it to enrolment and dispatch, and every
#: timestamp a test compares against is built from this constant -- never
#: from the wall clock. Minute :17 leaves the stagger window open; the tests
#: that need a closed one (:03) or a weekend night pass their own `now`.
NOW = datetime(2026, 12, 2, 10, 17, tzinfo=timezone.utc)
#: Three minutes past the hour: `_stagger_window_seconds` is 0 there, so only
#: the first first-touch message of a dispatch goes out.
STAGGER_CLOSED = datetime(2026, 12, 2, 10, 3, 10, tzinfo=timezone.utc)
SATURDAY_NIGHT = datetime(2026, 12, 5, 23, 30, tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Seams: every publish point is recorded, none reaches a broker
# --------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def clock(monkeypatch) -> datetime:
    """The route and the connector tools have no `now` argument: they run at
    `pipeline_run._now()`. Pinned here, so no test depends on the minute, the
    hour or the weekday it happens to run at."""
    monkeypatch.setattr(pipeline_run, "_now", lambda: NOW, raising=False)
    return NOW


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


def _batch(db, strategy, stage, *, icp=None, touched=NOW) -> m.LeadBatch:
    """`touched` pins created_at/updated_at: left to the database they are the
    wall clock, which the stalled-batch report would then be compared with."""
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50, stage=stage,
                        icp_criteria_json=icp, source_provider="fakesource",
                        verifier_provider="fakeverifier", created_at=touched,
                        updated_at=touched)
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
                    scheduled_at=NOW - timedelta(minutes=minutes_ago))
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
    """Switch auto-enrol on at NOW; its period ends DEFAULT_DAYS after NOW,
    and every run in this file enrols at a pinned time inside it."""
    return standing.set_auto_enroll(
        db, sequence, enabled=True, confirmed=True, text_version=standing.VERSION,
        actor_id=user.id, owner_id=user.id, now=NOW)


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
        # Uses the admin-configurable per-run setting, not the daily job's constant (7c5e0a4).
        from app.services import lead_target
        assert batch.requested_leads == lead_target.per_run(db_session)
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
            # The one wall-clock timestamp in this file, on purpose: the Spend
            # Guard reads month-to-date usage at ITS own clock, which has no
            # seam, so the usage row must be in that clock's month.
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

    @pytest.mark.parametrize("criteria, expected_sourcing, error_msg_contains", [
        ({"titles": ["Owner"]}, "refused", "industries"),  # Apollo removed, titles alone invalid
        ({"company_size_ranges": ["11,50"]}, "refused", "industries"),  # Apollo removed, size alone invalid
        ({"titles": ["Owner"], "industries": ["fire protection"]}, "started", None),  # Valid dataset criteria
    ])
    def test_criteria_the_dataset_cannot_filter_on_go_to_the_provider(
            self, client, db_session, verified_strategy, criteria, expected_sourcing, error_msg_contains):
        """Apollo has been removed (open sources only). The system now requires
        industries, keywords, or locations to source from the dataset. Titles or
        company sizes alone are not supported."""
        from app.services import business_dataset

        dataset = m.BusinessDataset(name="Registry", source_url="https://example.com/x.json")
        db_session.add(dataset)
        db_session.commit()
        business_dataset.import_rows(db_session, dataset, iter([
            {"license_type": "Fire Protection", "license_number": "FP1",
             "business_name": "Example Fire Co", "business_phone_number": "(512) 555-0101",
             "business_address_city_state_zip": "AUSTIN TX 78701"},
            {"license_type": "Barber", "license_number": "B2",
             "business_name": "Example Cuts", "business_phone_number": "(512) 555-0102",
             "business_address_city_state_zip": "AUSTIN TX 78702"}]))
        _batch(db_session, verified_strategy, m.BatchStage.FINALIZED, icp=criteria)

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == expected_sourcing, body

        if expected_sourcing == "started":
            # Valid criteria with dataset sourcing
            batch = db_session.get(m.LeadBatch, uuid.UUID(body["sourcing_batch_id"]))
            assert batch.icp_criteria_json == criteria
            assert batch.source_provider == "dataset"
        elif error_msg_contains:
            # Invalid criteria without industries/keywords/locations
            # The error is NO_ICP because criteria without industries/keywords/locations is invalid
            assert error_msg_contains in body.get("sourcing_message", "").lower() or "no lead-search criteria" in body.get("sourcing_message", "").lower()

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

    def test_requested_leads_uses_the_configurable_per_run_setting(
            self, client, db_session, verified_strategy, with_icp):
        """pipeline_run uses lead_target.per_run(db), not the hardcoded
        AUTO_DISCOVERY_LEADS_PER_RUN constant, so an admin can raise the
        per-run size via /admin/settings without a code deploy."""
        from app.services import lead_target
        system_settings.set(db_session, lead_target.PER_RUN, 200)
        db_session.commit()

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "started", body
        batch = db_session.get(m.LeadBatch, uuid.UUID(body["sourcing_batch_id"]))
        assert batch.requested_leads == 200, (
            "run-pipeline must respect the per-run setting, not the hardcoded constant"
        )
        assert body["sourcing_requested_leads"] == 200


#: Every way a batch can carry "no criteria": the column never set (SQL NULL,
#: every daily batch before this branch), set to None (JSON null), an empty
#: dict, and keys holding nothing.
NO_CRITERIA = (..., None, {}, {"titles": [], "industries": []})


def _criteria_less(db, strategy, n, *, newest=NOW):
    """`n` finished batches without criteria, each a day older than the last,
    the newest at `newest`."""
    for i in range(n):
        icp = NO_CRITERIA[i % len(NO_CRITERIA)]
        batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50,
                            stage=m.BatchStage.FINALIZED, source_provider="fakesource",
                            verifier_provider="fakeverifier",
                            created_at=newest - timedelta(days=i),
                            updated_at=newest - timedelta(days=i))
        if icp is not ...:
            batch.icp_criteria_json = icp
        db.add(batch)
    db.commit()


class TestCriteriaOlderThanManyDailyBatches:
    """GAP-OUT-18. Every daily batch made before this branch has no criteria,
    and `known_icp` read only the strategy's last 20 batches -- so a strategy
    whose last 20 were daily ones had "no criteria on record" and the daily
    job, which now skips such a strategy, would stop sourcing for it on
    deploy with only a log line."""

    def test_the_newest_batch_with_criteria_is_found_behind_25_without(
            self, db_session, verified_strategy):
        _batch(db_session, verified_strategy, m.BatchStage.FINALIZED,
               icp={"titles": ["Older"]}, touched=NOW - timedelta(days=90))
        _batch(db_session, verified_strategy, m.BatchStage.FINALIZED, icp=ICP,
               touched=NOW - timedelta(days=60))
        _criteria_less(db_session, verified_strategy, 25)

        assert pipeline_run.known_icp(db_session, verified_strategy.id) == ICP

    def test_the_button_then_sources_with_them(self, client, db_session, verified_strategy):
        _batch(db_session, verified_strategy, m.BatchStage.FINALIZED, icp=ICP,
               touched=NOW - timedelta(days=60))
        _criteria_less(db_session, verified_strategy, 25)

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "started", body
        batch = db_session.get(m.LeadBatch, uuid.UUID(body["sourcing_batch_id"]))
        assert batch.icp_criteria_json == ICP

    def test_another_strategys_criteria_are_never_borrowed(
            self, db_session, verified_strategy):
        _, theirs, _ = _other_tenant(db_session)
        _batch(db_session, theirs, m.BatchStage.FINALIZED, icp=ICP)
        _criteria_less(db_session, verified_strategy, 3)

        assert pipeline_run.known_icp(db_session, verified_strategy.id) is None

    def test_the_strategys_own_stored_icp_is_the_last_fallback(
            self, db_session, verified_strategy, fake_claude):
        """`ensure_pattern_key` stored the ICP of the first lead search on the
        strategy row (pattern_inputs_json). Read with no model call."""
        from app.services import icp_extraction

        verified_strategy.pattern_inputs_json = icp_extraction.canonical_pattern_payload(
            ICP, {"channels": ["email"]})
        db_session.commit()
        _criteria_less(db_session, verified_strategy, 3)
        calls_before = fake_claude.completions

        found = pipeline_run.known_icp(db_session, verified_strategy.id)

        assert found["industries"] == ["fire protection"] and found["titles"] == ["owner"]
        assert fake_claude.completions == calls_before, "no model call"

    def test_a_batch_with_criteria_wins_over_the_stored_icp(
            self, db_session, verified_strategy):
        from app.services import icp_extraction

        verified_strategy.pattern_inputs_json = icp_extraction.canonical_pattern_payload(
            {"titles": ["First Ever"]}, {})
        db_session.commit()
        _batch(db_session, verified_strategy, m.BatchStage.FINALIZED, icp=ICP)

        assert pipeline_run.known_icp(db_session, verified_strategy.id) == ICP

    def test_a_stored_icp_that_holds_nothing_is_still_no_criteria(
            self, db_session, verified_strategy):
        from app.services import icp_extraction

        verified_strategy.pattern_inputs_json = icp_extraction.canonical_pattern_payload({}, {})
        db_session.commit()

        assert pipeline_run.known_icp(db_session, verified_strategy.id) is None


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
# Verified leads first: contact who is waiting before searching for more
# --------------------------------------------------------------------------


def _run_first(client, strategy):
    return client.post(f"/strategies/{strategy.id}/run-outbound",
                       json={"verified_leads_first": True})


class TestVerifiedLeadsFirst:
    def test_waiting_leads_hold_off_the_search_and_say_how_to_enrol_them(
            self, client, db_session, verified_strategy, with_icp, email_sequence,
            verified_leads, chains):
        body = _run_first(client, verified_strategy).json()

        assert body["verified_leads_first"] is True
        assert body["verified_waiting"] == 3
        assert body["sourcing"] == "skipped"
        assert body["sourcing_reason"] == "verified_leads_waiting"
        assert chains == [] and len(_batches(db_session, verified_strategy)) == 1
        # Standing sequence off: nobody is enrolled by the click, and it says so.
        assert body["enrollment"] is None
        assert body["nothing_happened"] is True
        assert "3 verified lead(s)" in body["summary"]
        assert "Enroll leads" in body["summary"]
        assert body["summary"].count("automatic enrolment") == 1, "said once, not twice"

    def test_with_a_standing_sequence_they_are_enrolled_and_nothing_is_searched(
            self, client, db_session, test_user, verified_strategy, with_icp,
            email_sequence, verified_leads, gmail_account, chains):
        _stand(db_session, email_sequence, test_user)

        body = _run_first(client, verified_strategy).json()

        assert body["sourcing"] == "skipped"
        assert body["enrollment"]["enrolled"] == 3
        assert chains == []
        assert body["nothing_happened"] is False
        assert "Enroll leads" not in body["summary"]

    def test_with_every_verified_lead_enrolled_the_search_runs(
            self, client, db_session, verified_strategy, with_icp, email_sequence,
            verified_leads, chains):
        for lead in verified_leads:
            db_session.add(m.SequenceEnrollment(sequence_id=email_sequence.id,
                                                lead_id=lead.id))
        db_session.commit()

        body = _run_first(client, verified_strategy).json()

        assert body["verified_waiting"] == 0
        assert body["sourcing"] == "started"
        assert len(chains) == 1

    def test_a_lead_enrolment_could_never_reach_does_not_hold_off_the_search(
            self, client, db_session, verified_strategy, with_icp, verified_leads, chains):
        """Otherwise one suppressed lead would stop every future search."""
        for lead in verified_leads:
            db_session.add(m.SuppressionEntry(email=lead.email, reason="unsubscribed"))
        db_session.commit()

        body = _run_first(client, verified_strategy).json()

        assert body["verified_waiting"] == 0
        assert body["sourcing"] == "started"

    def test_without_the_option_the_click_is_unchanged(
            self, client, db_session, verified_strategy, with_icp, verified_leads, chains):
        body = _run(client, verified_strategy).json()

        assert body["verified_leads_first"] is False
        assert body["verified_waiting"] is None
        assert body["sourcing"] == "started"
        assert len(chains) == 1

    def test_the_preview_counts_the_waiting_leads(
            self, client, verified_strategy, verified_leads):
        r = client.get(f"/strategies/{verified_strategy.id}/run-outbound/preview")

        assert r.status_code == 200, r.text
        assert r.json() == {"strategy_id": str(verified_strategy.id),
                            "verified_waiting": 3, "standing_sequence": False}

    def test_another_tenants_preview_is_404(self, client, db_session):
        _, theirs, _ = _other_tenant(db_session)

        r = client.get(f"/strategies/{theirs.id}/run-outbound/preview")

        assert r.status_code == 404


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
            paused_until=NOW - timedelta(hours=1))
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
            paused_until=NOW - timedelta(hours=1))
        db_session.add(enrollment)
        db_session.commit()
        queued: list[str] = []

        # `now` is pinned: with the wall clock this failed at minutes :02-:03
        # and :32-:33 of every hour, when the stagger window is too short for
        # a second first-touch message and it is held for the next sweep.
        out = outreach_tasks.dispatch_due_messages_impl(
            db_session, NOW, enqueue=lambda mid, countdown: queued.append(mid))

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
            db_session, NOW, enqueue=record, strategy_id=their_strategy.id)
        assert out == [str(theirs.id)] == queued

        queued.clear()
        out = outreach_tasks.dispatch_due_messages_impl(
            db_session, NOW, enqueue=record, strategy_id=verified_strategy.id)
        assert out == [str(mine.id)]

    def test_a_paused_campaign_still_dispatches_nothing_when_scoped(
            self, db_session, verified_strategy, email_sequence, verified_leads):
        _due_message(db_session, email_sequence, verified_leads[0])
        verified_strategy.campaign_state = engine.CAMPAIGN_PAUSED_BOUNCE
        db_session.commit()

        out = outreach_tasks.dispatch_due_messages_impl(
            db_session, NOW, enqueue=lambda mid, countdown: None,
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
        _stand(db_session, email_sequence, test_user)

        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)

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
        _stand(db_session, email_sequence, test_user)
        saturday_night = SATURDAY_NIGHT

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
        mine = _due_message(db_session, email_sequence, verified_leads[0])

        def boom(db, strategy_id):
            raise RuntimeError("broker down")

        monkeypatch.setattr(autopilot_tasks, "enqueue_advance", boom)

        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)

        assert result["ok"] is False
        assert result["errors"] == ["autopilot"]
        assert result["autopilot"] == "error"
        assert "broker down" not in str(result), "exception text must not reach a response"
        assert result["sourcing"] == "started"
        assert sends == [str(mine.id)]


    def test_a_raising_enrolment_still_says_there_is_a_standing_sequence(
            self, db_session, test_user, verified_strategy, with_icp, email_sequence,
            monkeypatch):
        """It answered `standing_sequence: false` -- "you have none" -- for a
        strategy that has one whose run had just failed."""
        _stand(db_session, email_sequence, test_user)

        def boom(db, strategy, **kw):
            raise RuntimeError("enrol exploded")

        monkeypatch.setattr(standing, "enroll_new_leads", boom)

        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)

        assert result["standing_sequence"] is True
        assert result["enrollment"] is None
        assert result["errors"] == ["enrollment"] and result["ok"] is False
        assert "Failed: enrollment" in result["summary"]
        assert "no standing sequence" not in result["summary"]
        assert "enrol exploded" not in str(result)
        assert result["sourcing"] == "started", "the other steps still ran"


class TestTheStrategyLockIsNotHeldPastSourcing:
    """`_source` returned a refusal still holding SELECT ... FOR UPDATE on the
    strategy, through the enrolment step (launch gate, model calls) until
    something committed, so the worker's daily job for that strategy waited.
    SQLite ignores FOR UPDATE, so the ORDER is what is asserted: the
    transaction that took the lock ends before the enrolment step starts."""

    @pytest.fixture()
    def order(self, db_session, monkeypatch) -> list[str]:
        from sqlalchemy import event

        seen: list[str] = []
        real_lock = standing.lock_strategy
        real_has = standing.has_standing_sequence

        def lock(db, strategy_id):
            seen.append("lock")
            return real_lock(db, strategy_id)

        def has(db, strategy_id):
            seen.append("enrolment")
            return real_has(db, strategy_id)

        def ended(session, transaction):
            if transaction.parent is None and "lock" in seen:
                seen.append("transaction_end")

        monkeypatch.setattr(standing, "lock_strategy", lock)
        monkeypatch.setattr(standing, "has_standing_sequence", has)
        event.listen(db_session, "after_transaction_end", ended)
        yield seen
        event.remove(db_session, "after_transaction_end", ended)

    def _check(self, order):
        assert order[0] == "lock"
        assert "transaction_end" in order[:order.index("enrolment")], order

    def test_no_criteria(self, db_session, test_user, verified_strategy, order):
        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)
        assert result["sourcing_reason"] == "no_icp"
        self._check(order)

    def test_a_batch_in_flight(self, db_session, test_user, verified_strategy, order):
        _batch(db_session, verified_strategy, m.BatchStage.SOURCING, icp=ICP)
        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)
        assert result["sourcing"] == "in_flight"
        self._check(order)

    def test_autopilot_sources(self, db_session, test_user, verified_strategy, with_icp,
                               order):
        db_session.add(m.AutopilotLaunch(strategy_id=verified_strategy.id, enabled=True))
        db_session.commit()
        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)
        assert result["sourcing_reason"] == "autopilot_sources"
        self._check(order)

    def test_nothing_unflushed_is_lost_by_releasing(
            self, db_session, test_user, verified_strategy, order):
        """Released by COMMIT, not rollback: a change the caller's session
        held when the button was pressed is still there."""
        verified_strategy.campaign_pause_reason = "set before the run"   # not flushed

        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)

        assert result["sourcing"] == "refused"
        db_session.rollback()
        db_session.refresh(verified_strategy)
        assert verified_strategy.campaign_pause_reason == "set before the run"


# --------------------------------------------------------------------------
# The clock (B2): one reading, handed to every step
# --------------------------------------------------------------------------


class TestTheClock:
    def test_the_route_runs_every_step_at_the_services_one_clock(
            self, client, db_session, test_user, verified_strategy, with_icp,
            email_sequence, verified_leads, gmail_account, fake_claude, monkeypatch):
        """The route passes no `now`. The service reads `_now()` ONCE and
        hands that instant to enrolment and to dispatch, so a click is judged
        at one moment -- and a test can pin it."""
        seen: dict = {}
        real_enroll = standing.enroll_new_leads
        real_dispatch = outreach_tasks.dispatch_due_messages_impl

        def enroll(db, strategy, **kw):
            seen["enroll"] = kw.get("now")
            return real_enroll(db, strategy, **kw)

        def dispatch(db, now=None, enqueue=None, **kw):
            seen["dispatch"] = now
            return real_dispatch(db, now, enqueue, **kw)

        monkeypatch.setattr(standing, "enroll_new_leads", enroll)
        monkeypatch.setattr(outreach_tasks, "dispatch_due_messages_impl", dispatch)
        _stand(db_session, email_sequence, test_user)

        assert _run(client, verified_strategy).status_code == 202

        assert seen == {"enroll": NOW, "dispatch": NOW}

    def test_a_weekend_night_click_through_the_route_still_enrols(
            self, client, db_session, test_user, verified_strategy, with_icp,
            email_sequence, verified_leads, gmail_account, fake_claude, monkeypatch):
        monkeypatch.setattr(pipeline_run, "_now", lambda: SATURDAY_NIGHT)
        _stand(db_session, email_sequence, test_user)

        body = _run(client, verified_strategy).json()

        assert body["enrollment"]["enrolled"] == 3
        assert body["messages_dispatched_now"] == 0, "first steps wait for a send window"


# --------------------------------------------------------------------------
# M1: a batch that could not be published; a batch that looks stuck
# --------------------------------------------------------------------------


class TestABatchThatDidNotStart:
    def test_a_failed_publish_is_reported_truthfully_and_does_not_block(
            self, client, db_session, verified_strategy, with_icp, monkeypatch):
        published: list[str] = []

        def broker_down(batch_id):
            raise ConnectionError("broker down at amqp://secret-host")

        monkeypatch.setattr(lead_tasks, "start_lead_chain", broker_down)

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "error" and body["sourcing_reason"] == "publish_failed"
        assert body["ok"] is False and body["errors"] == ["sourcing"]
        assert "secret-host" not in str(body), "exception text must not reach a response"
        batch = db_session.get(m.LeadBatch, uuid.UUID(body["sourcing_batch_id"]))
        assert batch.stage is m.BatchStage.FAILED, "left at SOURCING it blocks for ever"
        assert batch.error == lead_tasks.PUBLISH_FAILED_ERROR
        # A batch row exists, so "could not be started" would be untrue.
        assert "could not be started" not in body["summary"]
        assert "marked failed" in body["summary"]

        monkeypatch.setattr(lead_tasks, "start_lead_chain", published.append)
        again = _run(client, verified_strategy).json()
        assert again["sourcing"] == "started" and len(published) == 1

    def test_a_forecast_that_cannot_be_linked_does_not_hide_a_running_batch(
            self, client, db_session, verified_strategy, with_icp, chains, monkeypatch):
        from app.api import spend_guard as spend_guard_api

        def boom(db, row, **kw):
            raise RuntimeError("link failed")

        monkeypatch.setattr(spend_guard_api, "link", boom)

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "started" and len(chains) == 1
        assert body["sourcing_batch_id"] == chains[0]
        assert body["ok"] is False and body["errors"] == ["sourcing"]
        assert "could not be started" not in body["summary"]
        assert "link failed" not in str(body)

    def test_an_error_before_any_batch_exists_still_says_not_started(
            self, client, db_session, verified_strategy, with_icp, chains, monkeypatch):
        def boom(db, strategy_id):
            raise RuntimeError("db down")

        monkeypatch.setattr(lead_tasks, "strategy_lead_room", boom)

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "error" and body["errors"] == ["sourcing"]
        assert "could not be started" in body["summary"]
        assert chains == [] and len(_batches(db_session, verified_strategy)) == 1


class TestAStalledBatchIsReported:
    def _window(self) -> timedelta:
        return lead_batch_resume._active_window()

    def test_a_batch_untouched_for_longer_than_the_window_is_called_stuck(
            self, client, db_session, verified_strategy, with_icp, chains):
        last_moved = NOW - self._window() - timedelta(minutes=1)
        stuck = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, icp=ICP,
                       touched=last_moved)

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "in_flight"
        assert body["sourcing_reason"] == "batch_in_flight"
        assert body["sourcing_batch_id"] == str(stuck.id)
        assert body["sourcing_stalled_since"] == last_moved.isoformat()
        # Was `"stuck" in summary and "Stuck leads" in summary`. Requirement
        # changed (docs/features/stuck-lead-search.md): that sentence sent the
        # owner to the Stuck leads card and then to "your administrator", and
        # neither could clear a search that died holding no `email_found`
        # lead. It now says what happened and names the action that clears it.
        assert "stopped and never finished" in body["summary"]
        assert "Clear it" in body["summary"]
        assert "administrator" not in body["summary"]
        assert body["sourcing_action"] == "clear_stalled"
        # Reported, never auto-failed: it may still be running (M-46).
        db_session.refresh(stuck)
        assert stuck.stage is m.BatchStage.SOURCING and stuck.error is None
        assert chains == []

    def test_a_batch_that_moved_inside_the_window_is_just_running(
            self, client, db_session, verified_strategy, with_icp):
        _batch(db_session, verified_strategy, m.BatchStage.ENRICHING, icp=ICP,
               touched=NOW - self._window() + timedelta(minutes=1))

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "in_flight"
        assert body["sourcing_stalled_since"] is None
        assert "stuck" not in body["summary"]

    def test_the_key_is_always_present(self, client, verified_strategy, with_icp):
        assert _run(client, verified_strategy).json()["sourcing_stalled_since"] is None


# --------------------------------------------------------------------------
# M2: no double spend
# --------------------------------------------------------------------------


class TestNoDoubleSpend:
    def test_the_strategy_row_is_locked_before_the_in_flight_check(
            self, client, db_session, verified_strategy, with_icp, monkeypatch):
        order: list[str] = []
        real_check = lead_tasks.batch_in_flight
        real_lock = getattr(standing, "lock_strategy", lambda db, sid: None)

        def lock(db, strategy_id):
            assert strategy_id == verified_strategy.id
            order.append("lock")
            return real_lock(db, strategy_id)

        def check(db, strategy_id):
            order.append("in_flight")
            return real_check(db, strategy_id)

        monkeypatch.setattr(standing, "lock_strategy", lock, raising=False)
        monkeypatch.setattr(lead_tasks, "batch_in_flight", check)

        assert _run(client, verified_strategy).json()["sourcing"] == "started"

        assert order[:2] == ["lock", "in_flight"], order
        # ...and locked again right before the insert: the spend forecast in
        # between may commit, which releases the first lock.
        last = max(i for i, step in enumerate(order) if step == "in_flight")
        assert order[last - 1] == "lock", order

    def test_a_batch_that_appears_after_the_first_check_is_not_doubled(
            self, client, db_session, verified_strategy, with_icp, chains, monkeypatch):
        """The race, replayed: another caller (the daily job) commits its
        batch between this click's in-flight check and its insert."""
        from app.api import spend_guard as spend_guard_api

        real_guard = spend_guard_api.guard_enrichment_run
        theirs: list[m.LeadBatch] = []

        def guard_then_lose_the_race(db, user, strategy, requested):
            forecast = real_guard(db, user, strategy, requested)
            theirs.append(_batch(db, strategy, m.BatchStage.SOURCING, icp=ICP))
            return forecast

        monkeypatch.setattr(spend_guard_api, "guard_enrichment_run",
                            guard_then_lose_the_race)

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "in_flight"
        assert body["sourcing_batch_id"] == str(theirs[0].id)
        assert chains == [], "a second batch pays the providers twice (M-46)"
        assert len(_batches(db_session, verified_strategy)) == 2      # with_icp + theirs

    def test_with_autopilot_enabled_the_button_does_not_source_itself(
            self, client, db_session, verified_strategy, with_icp, chains, advances):
        """Autopilot sources its own batch when it advances and never asks
        whether one is in flight, so one click would start two."""
        db_session.add(m.AutopilotLaunch(strategy_id=verified_strategy.id, enabled=True))
        db_session.commit()

        body = _run(client, verified_strategy).json()

        assert body["sourcing"] == "refused"
        assert body["sourcing_reason"] == "autopilot_sources"
        assert "Autopilot" in body["sourcing_message"]
        assert chains == [] and len(_batches(db_session, verified_strategy)) == 1
        assert advances == [str(verified_strategy.id)], "Autopilot is still nudged"
        assert body["autopilot"] == "queued"
        assert "Autopilot does the lead search" in body["summary"]

    def test_a_disabled_autopilot_row_does_not_stop_the_button(
            self, client, db_session, verified_strategy, with_icp, chains):
        db_session.add(m.AutopilotLaunch(strategy_id=verified_strategy.id, enabled=False))
        db_session.commit()

        assert _run(client, verified_strategy).json()["sourcing"] == "started"
        assert len(chains) == 1


# --------------------------------------------------------------------------
# M3: every reason enrolment can give has a sentence a person can act on
# --------------------------------------------------------------------------


def _standing_reasons() -> set[str]:
    """Every reason code `standing_enrollment` can put in a result, found in
    its SOURCE rather than listed here -- a hand-kept list is the thing that
    went stale (`auto_enroll_ended`, `autopilot_on` and `channel_not_email`
    were added there and read "Nobody was enrolled (auto enroll ended)").

    The module-level reason constants (the block from NO_STANDING_SEQUENCE to
    `_QUIET_REASONS`), the keys of its owner notices, and the
    `sequence_<status>` code of every stopped status."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(standing))
    assigned = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)):
            assigned[node.targets[0].id] = node
    first = assigned["NO_STANDING_SEQUENCE"].lineno
    last = assigned["_QUIET_REASONS"].lineno
    reasons = {node.value.value for node in assigned.values()
               if first <= node.lineno < last and isinstance(node.value, ast.Constant)
               and isinstance(node.value.value, str)}
    reasons |= set(standing._NOTICE) | set(standing._QUIET_REASONS)
    reasons |= {f"sequence_{status.value}" for status in engine.STOPPED_SEQUENCE_STATUSES}
    return reasons


class TestEveryEnrolmentReasonHasASentence:
    def test_the_reasons_are_really_found(self):
        found = _standing_reasons()
        assert {standing.NO_NEW_LEADS, standing.AUTO_ENROLL_ENDED, standing.AUTOPILOT_ON,
                standing.CHANNEL_NOT_EMAIL, standing.LAUNCH_REFUSED,
                standing.CONFIRMATION_STALE, "sequence_paused",
                "sequence_completed"} <= found
        assert len(found) >= 14

    @pytest.mark.parametrize("reason", sorted(_standing_reasons()))
    def test_a_reason_reads_as_a_sentence_not_as_its_code(self, reason):
        outcome = {"sequence_id": "x", "enrolled": 0, "held_back": 0, "reason": reason,
                   "already_enrolled": 0, "detail": None}
        if reason == standing.LAUNCH_REFUSED:
            outcome["reason"] = f"{reason}: Connect a sending mailbox first."
            outcome["detail"] = "Connect a sending mailbox first."

        text = pipeline_run._enrollment_text(outcome)

        assert text and text[0].isupper() and text.rstrip().endswith(".")
        assert reason not in text, "the raw code is not a sentence"
        assert not text.startswith("Nobody was enrolled ("), (
            f"{reason!r} fell through to the generic fallback: {text!r}")

    def test_the_three_that_were_missing_say_what_to_do(self):
        def say(reason):
            return pipeline_run._enrollment_text({"enrolled": 0, "reason": reason})

        assert "end date" in say(standing.AUTO_ENROLL_ENDED)
        # Was "Switch it on again". Requirement changed: in the ended state the
        # switch is still ON, and the control that continues it is "Change end
        # date" -- the web app's sentence and this one now say the same thing.
        assert "Set a new end date" in say(standing.AUTO_ENROLL_ENDED)
        assert say(standing.AUTO_ENROLL_ENDED).endswith(
            standing.NOTICE[standing.AUTO_ENROLL_ENDED].split(". ")[-1])
        assert "Turn Autopilot off" in say(standing.AUTOPILOT_ON)
        assert "email only" in say(standing.CHANNEL_NOT_EMAIL)

    def test_an_ended_auto_enrol_period_reads_properly_in_the_summary(
            self, client, db_session, test_user, verified_strategy, with_icp,
            email_sequence, verified_leads, gmail_account):
        _stand(db_session, email_sequence, test_user)
        email_sequence.auto_enroll_ends_at = NOW - timedelta(days=1)
        db_session.commit()

        body = _run(client, verified_strategy).json()

        assert body["enrollment"]["reason"] == standing.AUTO_ENROLL_ENDED
        assert "auto enroll ended" not in body["summary"]
        assert "end date" in body["summary"]

    def test_no_enrolment_sentence_sends_the_owner_to_an_administrator(self):
        """The owner usually IS the administrator: every sentence must name
        something they can do themselves."""
        for reason in sorted(pipeline_run._ENROLLMENT_TEXT):
            text = pipeline_run._enrollment_text({"enrolled": 0, "reason": reason})
            assert "administrator" not in text.lower(), reason
        failed = pipeline_run._enrollment_text({"enrolled": 0, "reason": standing.RUN_ERROR})
        assert "Run the pipeline again" in failed
        assert "Doctor" in failed and "Enroll leads" in failed

    def test_an_unknown_reason_still_never_breaks_the_summary(self):
        text = pipeline_run._enrollment_text({"enrolled": 0, "reason": "something_new"})
        assert text == "Nobody was enrolled (something new)."


# --------------------------------------------------------------------------
# The summary says when first messages are being spaced out
# --------------------------------------------------------------------------


class TestStaggeredFirstMessages:
    def test_the_held_first_messages_are_counted_and_explained(
            self, db_session, test_user, verified_strategy, with_icp, email_sequence,
            verified_leads, sends):
        for lead in verified_leads:
            m_row = _due_message(db_session, email_sequence, lead)
            m_row.scheduled_at = STAGGER_CLOSED - timedelta(minutes=5)
        db_session.commit()

        result = pipeline_run.run(db_session, verified_strategy, test_user,
                                  now=STAGGER_CLOSED)

        assert result["messages_dispatched_now"] == 1 and len(sends) == 1
        assert result["messages_held_for_next_sweep"] == 2
        assert "1 due message(s) handed to sending" in result["summary"]
        assert "2 more" in result["summary"] and "next" in result["summary"]

    def test_a_large_backlog_is_not_promised_for_the_next_round(self, monkeypatch):
        """396 held (the founder's Run Pipeline result) is 14 rounds at the
        defaults, not "within about 30 minutes"."""
        monkeypatch.setattr(settings, "beat_sweep_minutes", 30)
        monkeypatch.setattr(settings, "send_stagger_seconds", 60)

        text = pipeline_run.held_messages_text(396)

        assert text.startswith("396 more first message(s) are due")
        assert "About 30 first message(s) per account go out in each sending round" in text
        assert "(every 30 minutes)" in text
        assert "about 14 more rounds (roughly 7 hours)" in text
        assert "if sending stays approved" in text and "daily limits" in text
        assert "within about" not in text and "next sending sweep" not in text

    @pytest.mark.parametrize("held,sweep,stagger,expected", [
        (30, 30, 60, "should go out in the next round (in about 30 minutes)"),
        (31, 30, 60, "about 2 more rounds (roughly 60 minutes)"),
        (396, 30, 120, "About 15 first message(s)"),      # 1740 // 120 + 1
        (396, 30, 120, "about 27 more rounds (roughly 14 hours)"),
        (100, 5, 60, "About 5 first message(s)"),         # 240 // 60 + 1
        (5000, 30, 60, "about 167 more rounds (roughly 3 days)"),
    ])
    def test_the_estimate_follows_the_settings(self, monkeypatch, held, sweep, stagger,
                                               expected):
        monkeypatch.setattr(settings, "beat_sweep_minutes", sweep)
        monkeypatch.setattr(settings, "send_stagger_seconds", stagger)

        assert expected in pipeline_run.held_messages_text(held)

    def test_stagger_off_divides_by_nothing_and_promises_nothing(self, monkeypatch):
        monkeypatch.setattr(settings, "send_stagger_seconds", 0)

        text = pipeline_run.held_messages_text(396)

        assert "tried again at the next sending round" in text and "rounds (" not in text

    def test_the_per_round_figure_is_the_dispatchs_own(self, monkeypatch):
        """Counted by running the dispatch loop's rule on a sweep that starts
        on its mark, not by trusting the formula."""
        from app.workers import outreach_tasks

        for sweep, stagger in ((30, 60), (30, 45), (15, 60), (5, 60), (30, 600), (60, 7)):
            monkeypatch.setattr(settings, "beat_sweep_minutes", sweep)
            monkeypatch.setattr(settings, "send_stagger_seconds", stagger)
            on_the_mark = datetime(2026, 12, 2, 10, 4, 0, tzinfo=timezone.utc)
            window = outreach_tasks._stagger_window_seconds(on_the_mark)
            fits = 0
            while fits * stagger <= window:
                fits += 1
            assert outreach_tasks.first_touches_per_sweep() == fits, (sweep, stagger)

    def test_nothing_held_says_nothing_about_spacing(
            self, db_session, test_user, verified_strategy, with_icp, email_sequence,
            verified_leads, sends):
        for lead in verified_leads:
            _due_message(db_session, email_sequence, lead)

        result = pipeline_run.run(db_session, verified_strategy, test_user, now=NOW)

        assert result["messages_dispatched_now"] == 3
        assert result["messages_held_for_next_sweep"] == 0
        assert "more" not in result["summary"]
