"""Click-to-first-meeting-booked: the stage stamp, the report, the claim.

Spec: docs/features/time-to-first-meeting.md. Offline, deterministic, every
clock pinned (MEMORY M-69: a test that fixes `now` must fix every timestamp
it compares against, never let the database supply one).

Covered here:
  * `leads.first_verified_at` is stamped by the ATTRIBUTE, so every writer
    of `leads.status` stamps it -- including the five pipeline stages, the
    approval path and a raw string assignment -- and it is stamped ONCE;
  * each stage's duration comes from both ends being on record, a lead that
    has not got there yet is absent rather than zero, and `n` says so;
  * nearest-rank quantiles return a duration a real lead actually took;
  * a negative span (timestamps written out of order) is dropped, never
    averaged in as speed;
  * tenancy: another account's leads are not in the sample (R-C4);
  * the claim verdict is `insufficient_evidence` until MIN_CLAIM_SAMPLE
    meetings exist, and the report emits no claim text at all.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import funnel_timing

NOW = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)
CLICK = NOW - timedelta(days=12)


def _seed(db, strategy, *, offsets: dict, batch_at: datetime | None = CLICK) -> m.Lead:
    """One lead whose stage timestamps are all written explicitly.

    `offsets` carries hours from CLICK for whichever of lead / verified /
    sent / replied / booked the case needs; anything absent stays NULL.
    """
    batch = None
    if batch_at is not None:
        batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=10,
                            created_at=batch_at)
        db.add(batch)
        db.flush()
    lead = m.Lead(
        strategy_id=strategy.id, batch_id=batch.id if batch else None,
        source="dataset", external_id=uuid.uuid4().hex,
        full_name="Pat Synthetic", title="Owner", company="Synthetic HVAC",
        email=f"{uuid.uuid4().hex}@example.com", status=m.LeadStatus.SOURCED,
        created_at=CLICK + timedelta(hours=offsets.get("lead", 0)),
    )
    db.add(lead)
    db.flush()
    # The stamp is set by the event listener on assignment; the cases need a
    # KNOWN moment, so they overwrite it the way the pipeline's own clock
    # would have (M-69: never compare against a timestamp the DB supplied).
    if "verified" in offsets:
        lead.status = m.LeadStatus.VERIFIED
        lead.first_verified_at = CLICK + timedelta(hours=offsets["verified"])
    if "sent" in offsets:
        seq = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                         name="Intro", status=m.SequenceStatus.ACTIVE)
        db.add(seq)
        db.flush()
        db.add(m.Message(sequence_id=seq.id, lead_id=lead.id,
                         channel=m.ChannelType.EMAIL, step_no=1, template="t",
                         status=m.MessageStatus.SENT,
                         sent_at=CLICK + timedelta(hours=offsets["sent"])))
    for key, event in (("replied", m.OutcomeEvent.REPLIED),
                       ("booked", m.OutcomeEvent.BOOKED)):
        if key in offsets:
            db.add(m.Outcome(lead_id=lead.id, strategy_id=strategy.id, event=event,
                             ts=CLICK + timedelta(hours=offsets[key])))
    db.commit()
    return lead


def _stage(report: dict, name: str) -> dict:
    if name == "total":
        return report["total"]
    return next(s for s in report["stages"] if s["stage"] == name)


# --------------------------------------------------------------------------
# The missing timestamp
# --------------------------------------------------------------------------


class TestFirstVerifiedStamp:
    def test_it_is_stamped_on_the_move_to_verified(self, db_session, verified_strategy):
        lead = _seed(db_session, verified_strategy, offsets={})
        assert lead.first_verified_at is None
        lead.status = m.LeadStatus.VERIFIED
        assert lead.first_verified_at is not None

    def test_a_raw_string_assignment_stamps_too(self):
        # models._enum is VARCHAR-backed and stores the enum VALUES, so a
        # writer may legitimately assign the string.
        lead = m.Lead(source="t", external_id="x")
        lead.status = "verified"
        assert lead.first_verified_at is not None

    def test_it_is_stamped_once_and_survives_a_reflag(self):
        lead = m.Lead(source="t", external_id="x", status=m.LeadStatus.EMAIL_FOUND)
        lead.status = m.LeadStatus.VERIFIED
        first = lead.first_verified_at
        lead.status = m.LeadStatus.FLAGGED
        lead.status = m.LeadStatus.VERIFIED
        assert lead.first_verified_at == first

    def test_the_pipelines_own_gate_stamps_it(self, db_session, verified_strategy):
        # gate_automatic_verification is what app/workers/lead_tasks.py assigns
        # at both verify sites; nothing there mentions the stamp, which is the
        # point of attaching it to the attribute.
        from app.services import lead_status

        lead = _seed(db_session, verified_strategy, offsets={})
        lead.status = lead_status.gate_automatic_verification(
            m.LeadStatus.VERIFIED, lead)
        assert lead.status is m.LeadStatus.VERIFIED
        assert lead.first_verified_at is not None

    def test_another_status_does_not_stamp(self):
        lead = m.Lead(source="t", external_id="x")
        for status in (m.LeadStatus.ENRICHED, m.LeadStatus.EMAIL_FOUND,
                       m.LeadStatus.FLAGGED, m.LeadStatus.DROPPED):
            lead.status = status
            assert lead.first_verified_at is None


# --------------------------------------------------------------------------
# Quantiles
# --------------------------------------------------------------------------


class TestQuantiles:
    def test_nearest_rank_returns_a_real_observation(self):
        sample = [1.0, 2.0, 3.0, 4.0]
        assert funnel_timing.quantile(sample, 50) == 2.0
        assert funnel_timing.quantile(sample, 75) == 3.0
        assert funnel_timing.quantile(sample, 90) == 4.0
        # Never an interpolated value that nobody measured.
        assert all(funnel_timing.quantile(sample, q) in sample for q in (50, 75, 90))

    def test_an_empty_sample_has_no_quantile(self):
        assert funnel_timing.quantile([], 50) is None

    def test_one_value_is_every_quantile(self):
        assert funnel_timing.quantile([7.0], 50) == 7.0
        assert funnel_timing.quantile([7.0], 90) == 7.0


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------


class TestReport:
    def test_a_full_journey_measures_every_stage(self, db_session, test_user,
                                                  verified_strategy):
        _seed(db_session, verified_strategy,
              offsets={"lead": 2, "verified": 26, "sent": 30, "replied": 54,
                       "booked": 60})
        report = funnel_timing.report(db_session, test_user, now=NOW)
        assert _stage(report, "sourcing")["p50_hours"] == 2.0
        assert _stage(report, "verification")["p50_hours"] == 24.0
        assert _stage(report, "first_send")["p50_hours"] == 4.0
        assert _stage(report, "reply")["p50_hours"] == 24.0
        assert _stage(report, "booking")["p50_hours"] == 6.0
        total = _stage(report, "total")
        assert total["n"] == 1 and total["p50_hours"] == 60.0
        assert total["p50_days"] == 2.5

    def test_a_stage_not_reached_is_absent_not_zero(self, db_session, test_user,
                                                    verified_strategy):
        # The lead is verified and never written to: `first_send` has no
        # sample at all, and saying "0 hours" would read as instant.
        _seed(db_session, verified_strategy, offsets={"lead": 1, "verified": 25})
        report = funnel_timing.report(db_session, test_user, now=NOW)
        assert _stage(report, "verification")["n"] == 1
        first_send = _stage(report, "first_send")
        assert first_send["n"] == 0 and first_send["p50_hours"] is None
        assert _stage(report, "total")["n"] == 0

    def test_a_lead_with_no_batch_is_counted_and_reported(self, db_session, test_user,
                                                           verified_strategy):
        _seed(db_session, verified_strategy, offsets={"verified": 5},
              batch_at=None)
        report = funnel_timing.report(db_session, test_user, now=NOW)
        assert report["leads_without_a_batch"] == 1
        # Its click is its own created_at, so sourcing is a real zero.
        assert _stage(report, "sourcing")["p50_hours"] == 0.0

    def test_a_negative_span_is_dropped(self, db_session, test_user,
                                         verified_strategy):
        # Verified BEFORE the lead row: an import wrote the two out of order.
        # A negative duration in a median would be read as speed.
        _seed(db_session, verified_strategy, offsets={"lead": 10, "verified": 4})
        report = funnel_timing.report(db_session, test_user, now=NOW)
        assert _stage(report, "verification")["n"] == 0

    def test_the_slowest_stage_is_named(self, db_session, test_user,
                                        verified_strategy):
        _seed(db_session, verified_strategy,
              offsets={"lead": 1, "verified": 200, "sent": 202})
        report = funnel_timing.report(db_session, test_user, now=NOW)
        assert report["slowest_stage"] == "verification"

    def test_nothing_measured_names_no_slowest_stage(self, db_session, test_user,
                                                      verified_strategy):
        report = funnel_timing.report(db_session, test_user, now=NOW)
        assert report["leads_scanned"] == 0
        assert report["slowest_stage"] is None
        assert _stage(report, "total")["n"] == 0

    def test_only_dispatched_messages_count_as_a_first_send(self, db_session,
                                                             test_user,
                                                             verified_strategy):
        lead = _seed(db_session, verified_strategy,
                     offsets={"lead": 1, "verified": 2, "sent": 10})
        seq = db_session.query(m.Sequence).first()
        # A scheduled step dated EARLIER is not a send: it has not left.
        db_session.add(m.Message(sequence_id=seq.id, lead_id=lead.id,
                                 channel=m.ChannelType.EMAIL, step_no=1,
                                 template="t", status=m.MessageStatus.SCHEDULED,
                                 sent_at=None,
                                 scheduled_at=CLICK + timedelta(hours=3)))
        db_session.commit()
        assert _stage(funnel_timing.report(db_session, test_user, now=NOW),
                      "first_send")["p50_hours"] == 8.0

    def test_leads_outside_the_window_are_not_scanned(self, db_session, test_user,
                                                      verified_strategy):
        old = _seed(db_session, verified_strategy, offsets={"verified": 1})
        old.created_at = NOW - timedelta(days=200)
        db_session.commit()
        assert funnel_timing.report(db_session, test_user, days=30,
                                    now=NOW)["leads_scanned"] == 0
        assert funnel_timing.report(db_session, test_user, days=365,
                                    now=NOW)["leads_scanned"] == 1


class TestTenancy:
    def test_another_accounts_leads_are_not_in_the_sample(self, db_session, test_user,
                                                           verified_strategy):
        _seed(db_session, verified_strategy, offsets={"lead": 1, "verified": 2})
        other = m.User(email="someone.else@example.com", email_verified=True)
        db_session.add(other)
        db_session.flush()
        product = m.Product(user_id=other.id, name="Theirs",
                            type=m.ProductType.SKILL, description="Theirs")
        db_session.add(product)
        db_session.flush()
        theirs = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS,
                            status=m.StrategyStatus.VERIFIED)
        db_session.add(theirs)
        db_session.commit()
        _seed(db_session, theirs, offsets={"lead": 1, "verified": 90})

        mine = funnel_timing.report(db_session, test_user, now=NOW)
        assert mine["leads_scanned"] == 1
        assert _stage(mine, "verification")["p50_hours"] == 1.0

    def test_another_accounts_strategy_id_is_not_found(self, db_session, test_user):
        with pytest.raises(funnel_timing.StrategyNotFound):
            funnel_timing.report(db_session, test_user, strategy_id=uuid.uuid4(),
                                 now=NOW)


class TestTheClaim:
    def test_no_meetings_is_insufficient_evidence(self, db_session, test_user,
                                                  verified_strategy):
        _seed(db_session, verified_strategy, offsets={"lead": 1, "verified": 2})
        claim = funnel_timing.report(db_session, test_user, now=NOW)["claim"]
        assert claim["verdict"] == "insufficient_evidence"
        assert claim["meetings_booked"] == 0 and claim["measured"] == 0
        assert claim["median_days"] is None
        assert claim["minimum_sample"] == funnel_timing.MIN_CLAIM_SAMPLE

    def test_one_fast_meeting_is_still_insufficient_evidence(self, db_session,
                                                              test_user,
                                                              verified_strategy):
        # The whole point of the floor: a single booking inside the window is
        # not a substantiated claim about a duration.
        _seed(db_session, verified_strategy,
              offsets={"lead": 1, "verified": 2, "sent": 3, "replied": 20,
                       "booked": 24})
        claim = funnel_timing.report(db_session, test_user, now=NOW)["claim"]
        assert claim["verdict"] == "insufficient_evidence"
        assert claim["within_window"] == 1 and claim["share_within_window"] == 1.0

    def test_a_sample_inside_the_window_is_supported(self):
        hours = [5 * 24.0] * funnel_timing.MIN_CLAIM_SAMPLE
        claim = funnel_timing._claim(hours, 10, len(hours))
        assert claim["verdict"] == "supported"
        assert claim["median_days"] == 5.0 and claim["share_within_window"] == 1.0

    def test_a_sample_outside_the_window_is_not_supported(self):
        hours = [21 * 24.0] * funnel_timing.MIN_CLAIM_SAMPLE
        claim = funnel_timing._claim(hours, 10, len(hours))
        assert claim["verdict"] == "not_supported"
        assert claim["share_within_window"] == 0.0

    def test_the_median_decides_not_the_best_case(self):
        # Nine fast meetings and twenty-one slow ones: most prospects do not
        # see a meeting in ten days, so the claim is not supported even though
        # a flattering sub-sample exists.
        hours = [2 * 24.0] * 9 + [30 * 24.0] * 21
        claim = funnel_timing._claim(hours, 10, len(hours))
        assert claim["verdict"] == "not_supported"
        assert claim["within_window"] == 9

    def test_the_report_states_no_claim_text(self, db_session, test_user,
                                             verified_strategy):
        # D1/D4: copy describes what the code does, and an unsubstantiated
        # duration claim is an FTC problem. The report returns a verdict and a
        # sample; the sentence is a person's decision.
        import json

        blob = json.dumps(funnel_timing.report(db_session, test_user, now=NOW))
        for phrase in ("in 10 days", "10 days", "guarantee", "first meeting in"):
            assert phrase not in blob


class TestRoute:
    def test_it_answers_the_account(self, client, db_session, test_user,
                                    verified_strategy):
        _seed(db_session, verified_strategy, offsets={"lead": 1, "verified": 2})
        body = client.get("/analytics/time-to-meeting").json()
        assert [s["stage"] for s in body["stages"]] == list(funnel_timing.STAGES)
        assert body["claim"]["window_days"] == 10
        assert body["claim"]["verdict"] == "insufficient_evidence"

    def test_the_claim_window_is_a_parameter(self, client):
        assert client.get("/analytics/time-to-meeting?window_days=30"
                          ).json()["claim"]["window_days"] == 30

    def test_an_unknown_strategy_is_404(self, client):
        assert client.get(
            f"/analytics/time-to-meeting?strategy_id={uuid.uuid4()}"
        ).status_code == 404
