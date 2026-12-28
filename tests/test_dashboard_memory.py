"""The pages a dashboard opens must not load whole messages or leads.

The API has 512 MB and runs at about 430 MB. On 2026-12-28 it was killed four
times; the last request before one of them was the dashboard, whose sending
diagnosis loaded every queued message with its body and every lead with its
enrichment: 227 MB for 2,500 of them.

Two checks per path, because either alone can be passed by loading everything:
how many whole rows became objects, and how much memory it took at the peak.
Spec: docs/features/dashboard-queue-truth.md section 5.
"""

from __future__ import annotations

import gc
import tracemalloc
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import event as sa_event

from app.db import models as m
from app.services import (
    analytics_overview,
    autopilot,
    doctor,
    lead_recovery,
    send_diagnostics,
    standing_enrollment,
)

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
ROWS = 300                    # of each kind
#: Whole rows of this data are about 9 MB per kind (30 KB of enrichment, as live
#: dataset leads carry). Reading columns stays far under this.
PEAK_BYTES = 3_000_000
#: The next prospect, and a mailbox or two: never one per queued message.
WHOLE_ROWS = 5


@pytest.fixture()
def account(db_session, verified_strategy, test_user, gmail_account):
    db, sid = db_session, verified_strategy.id
    verified_strategy.strategy_document = "d" * 400_000
    seq = m.Sequence(strategy_id=sid, channel=m.ChannelType.EMAIL, name="Live",
                     status=m.SequenceStatus.ACTIVE)
    batch = m.LeadBatch(strategy_id=sid, requested_leads=ROWS, icp_criteria_json={},
                        source_provider="dataset", verifier_provider="synthetic",
                        stage=m.BatchStage.FINALIZED)
    db.add_all([seq, batch])
    db.flush()
    db.add(m.SequenceStep(sequence_id=seq.id, step_no=1, template="t" * 3000, delay_days=0))
    heavy = {f"k{i}": "v" * 300 for i in range(100)}
    for i in range(ROWS):
        for kind, status, extra in (
                ("queued", m.LeadStatus.CONTACTED, {}),
                ("dropped", m.LeadStatus.DROPPED, {"dropped_reason": "no_email_found"}),
                ("verified", m.LeadStatus.VERIFIED, {})):
            lead = m.Lead(id=uuid.uuid4(), strategy_id=sid, batch_id=batch.id, source="dataset",
                          external_id=f"{kind}-{i}", full_name="Sam Sample", company=f"Co {i}",
                          email=f"{kind}{i}@example.com", status=status,
                          enrichment_json={"raw": heavy, **extra})
            db.add(lead)
            if kind == "queued":
                db.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead.id, planned_steps=1))
                db.add(m.Message(sequence_id=seq.id, lead_id=lead.id, step_no=1, body="b" * 4000,
                                 channel=m.ChannelType.EMAIL, template="t" * 3000,
                                 status=m.MessageStatus.SCHEDULED,
                                 scheduled_at=NOW - timedelta(hours=30)))
    ids = SimpleNamespace(user=test_user.id, strategy=sid, batch=str(batch.id))
    db.commit()
    db.expunge_all()
    return ids


READS = {
    "sending now": lambda db, a: analytics_overview.sending_now(
        db, SimpleNamespace(id=a.user), now=NOW),
    "overview": lambda db, a: analytics_overview.overview(
        db, SimpleNamespace(id=a.user, plan="free"), days=30, now=NOW),
    "sending diagnosis": lambda db, a: send_diagnostics.diagnose(
        db, db.get(m.Strategy, a.strategy), now=NOW),
    "recovery survey": lambda db, a: lead_recovery.survey(
        db, db.get(m.Strategy, a.strategy), now=NOW),
    "recovery dry run": lambda db, a: lead_recovery.recover(
        db, db.get(m.Strategy, a.strategy), dry_run=True, now=NOW),
    "autopilot's own leads": lambda db, a: autopilot._snapshot(
        db, m.AutopilotLaunch(eligible_json=None, batch_ids_json=[a.batch])),
    "leads waiting to be enrolled": lambda db, a: standing_enrollment.unenrolled_verified_leads(
        db, db.get(m.Strategy, a.strategy)),
    "doctor": lambda db, a: doctor.examine_account(db, a.user, now=NOW),
}


@pytest.mark.parametrize("read", READS.values(), ids=READS.keys())
def test_it_reads_columns_and_not_whole_rows(db_session, account, read):
    loaded = []

    def _loaded(target, _context):
        loaded.append(type(target).__name__)

    read(db_session, account)             # first use imports modules; not what is measured
    db_session.expunge_all()
    for model in (m.Message, m.Lead):
        sa_event.listen(model, "load", _loaded)
    gc.collect()
    tracemalloc.start()
    try:
        read(db_session, account)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        for model in (m.Message, m.Lead):
            sa_event.remove(model, "load", _loaded)
    assert len(loaded) <= WHOLE_ROWS
    assert peak < PEAK_BYTES


def test_the_answers_are_still_right(db_session, account):
    strategy = db_session.get(m.Strategy, account.strategy)
    channel, = send_diagnostics.diagnose(db_session, strategy, now=NOW)["channels"]
    assert (channel["scheduled"], channel["due_now"]) == (ROWS, ROWS)
    assert lead_recovery.survey(db_session, strategy, now=NOW)["recoverable_total"] == ROWS
    row = m.AutopilotLaunch(eligible_json=None, batch_ids_json=[account.batch])
    assert len(autopilot._snapshot(db_session, row)) == ROWS
    waiting = standing_enrollment.unenrolled_verified_leads(db_session, strategy)
    assert len({lead.id for lead in waiting}) == ROWS
