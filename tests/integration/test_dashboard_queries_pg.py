"""The dashboard's grouped queries on REAL PostgreSQL.

They read JSON by path, group by labelled CASE expressions and stream rows with
a server-side cursor; SQLite accepts forms of each that PostgreSQL refuses.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.db import models as m
from app.services import (
    analytics_overview,
    autopilot,
    doctor,
    lead_recovery,
    send_diagnostics,
    standing_enrollment,
)
from tests.test_account_erasure import _user

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


def _world(db):
    owner = _user(db, "dash@erasure-pg.test")
    product = m.Product(user_id=owner.id, name="Synthetic", description="Synthetic product",
                        type=m.ProductType.PRODUCT)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS,
                          status=m.StrategyStatus.VERIFIED)
    db.add(strategy)
    db.flush()
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=9, icp_criteria_json={},
                        source_provider="dataset", verifier_provider="synthetic",
                        stage=m.BatchStage.FINALIZED, updated_at=NOW - timedelta(days=2))
    seq = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name="Live",
                     status=m.SequenceStatus.ACTIVE)
    db.add_all([batch, seq])
    db.flush()

    def lead(ext, status, **enrichment):
        row = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="dataset",
                     external_id=ext, full_name="Sam Sample", company=f"Co {ext}",
                     email=f"{ext}@example.com", status=status, enrichment_json=enrichment)
        db.add(row)
        db.flush()
        return row

    gone = m.LeadStatus.DROPPED
    lead("d1", gone, dropped_reason="no_email_found")
    lead("d2", gone, dropped_reason="suppressed")
    lead("d3", gone, gdpr_deleted=True)
    lead("d4", gone, dropped_reason="no_email_found", recovered_from="no_email_found",
         recovered_at="2026-12-20T00:00:00Z")
    lead("v1", m.LeadStatus.VERIFIED, company_domain="co.example.com")
    lead("v2", m.LeadStatus.VERIFIED, champion={"from": "Co x"})
    waits = (("q1", -30 * 60, None), ("q2", -5, None), ("q3", 600, "outside send window until x"),
             ("q4", 900, None), ("q5", -5, "daily_send_approval: no decision yet"))
    for ext, minutes, error in waits:
        person = lead(ext, m.LeadStatus.CONTACTED, timezone="America/Chicago")
        db.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=person.id, planned_steps=1))
        db.add(m.Message(sequence_id=seq.id, lead_id=person.id, step_no=1, template="t",
                         channel=m.ChannelType.EMAIL, status=m.MessageStatus.SCHEDULED,
                         error=error, scheduled_at=NOW + timedelta(minutes=minutes)))
    db.commit()
    return SimpleNamespace(owner=owner.id, strategy=strategy, batch=str(batch.id))


def test_both_panels_count_the_queue_the_same_way(db_session):
    w = _world(db_session)
    user = SimpleNamespace(id=w.owner, plan="free")
    campaign, = analytics_overview.sending_now(db_session, user, now=NOW)["campaigns"]
    channel, = send_diagnostics.diagnose(db_session, w.strategy, now=NOW)["channels"]
    for key, value in {"due_now": 2, "overdue": 1, "held": 1, "put_off": 1,
                       "planned": 1}.items():
        assert (campaign[key], channel[key]) == (value, value), key
    totals = analytics_overview.overview(db_session, user, days=30, now=NOW)
    assert totals["metrics"]["overdue_scheduled"] == 1


def test_recovery_and_enrolment_pick_the_same_leads_as_before(db_session):
    w = _world(db_session)
    found = lead_recovery.survey(db_session, w.strategy, now=NOW)
    assert (found["dropped_total"], found["recoverable_total"], found["erased"],
            found["retried_recently"]) == (4, 1, 1, 1)
    out = lead_recovery.recover(db_session, w.strategy, dry_run=False, now=NOW,
                                start_chain=lambda batch_id: None)
    assert (out["recovered"], out["by_reason"]) == (1, {"no_email_found": 1})
    row = m.AutopilotLaunch(eligible_json=None, batch_ids_json=[w.batch])
    picked, = autopilot._snapshot(db_session, row)          # never a champion move
    assert db_session.get(m.Lead, picked).email == "v1@example.com"
    waiting = standing_enrollment.unenrolled_verified_leads(db_session, w.strategy)
    assert {lead.email for lead in waiting} == {"v1@example.com", "v2@example.com"}


def test_the_doctor_runs(db_session):
    w = _world(db_session)
    codes = {f["code"] for f in doctor.examine_account(db_session, w.owner, now=NOW)["findings"]}
    assert "leads_recoverable" in codes
