"""The stage runner and a cleared lead search
(docs/features/stuck-lead-search.md, "A late stage task does nothing" and
"A stage that has started always shows it").

Two defects in how `lead_tasks._run_stage` met `lead_search_recovery`:

  * every stage begins with an unconditional `_set_stage`, so a stage task
    still in the queue when its batch was cleared brought the batch back in
    flight and paid providers beside the new search the clear allowed;
  * only find-emails and verify wrote a heartbeat, so a LIVE batch retrying
    its source, enrich or qualify stage went silent and read as stalled.

Offline and deterministic (R-G6): SQLite, a fake lead source, and every
clock pinned -- the heartbeat's, the clear's and each compared timestamp
(M-69).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.db import models as m
from app.services import lead_batch_resume, lead_recovery, lead_search_recovery, pipeline_run
from app.workers import celery_app as celery_module
from app.workers import lead_tasks

NOW = datetime(2026, 12, 2, 10, 17, tzinfo=timezone.utc)
WINDOW = lead_batch_resume._active_window()
STALE = NOW - WINDOW - timedelta(minutes=1)
TEN_DAYS = NOW - timedelta(days=10)
#: When the queued stage task is finally delivered.
LATER = NOW + timedelta(minutes=5)
ICP = {"titles": ["Owner"], "industries": ["fire protection"], "locations": ["Texas"]}


class _Task:
    max_retries = 3

    def __init__(self, retries=0):
        self.request = type("Request", (), {"retries": retries})()

    def retry(self, exc=None, countdown=None):
        if self.request.retries >= self.max_retries:
            raise exc
        return RuntimeError("retry scheduled")


class _PaidSource:
    """A lead source that records every (paid) call."""

    provider = "fakesource"

    def __init__(self):
        self.searches = 0

    def search(self, criteria, limit):
        self.searches += 1
        return []


@pytest.fixture(autouse=True)
def _wiring(db_session, monkeypatch):
    monkeypatch.setattr(lead_tasks, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(lead_tasks, "_heartbeat_now", lambda: LATER, raising=False)
    monkeypatch.setattr(pipeline_run, "_now", lambda: NOW, raising=False)
    monkeypatch.setattr(lead_search_recovery, "_now", lambda: NOW, raising=False)


@pytest.fixture
def source(monkeypatch) -> _PaidSource:
    paid = _PaidSource()
    monkeypatch.setattr(lead_tasks, "_get_source", lambda batch: paid)
    return paid


def _batch(db, strategy, stage, *, touched) -> m.LeadBatch:
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=50, stage=stage,
                        icp_criteria_json=ICP, source_provider="fakesource",
                        verifier_provider="fakeverifier", created_at=touched,
                        updated_at=touched)
    db.add(batch)
    db.commit()
    return batch


def _lead(db, strategy, batch, status, n, *, email=None) -> m.Lead:
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="fakesource",
                  external_id=f"X{n}", full_name=f"Lead {n}", title="Owner",
                  company=f"Co {n}", email=email, status=status)
    db.add(lead)
    db.commit()
    return lead


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _row(db, batch_id) -> m.LeadBatch:
    db.expire_all()
    return db.get(m.LeadBatch, batch_id)


def _cleared(db, strategy, user, stage, *, touched=TEN_DAYS) -> m.LeadBatch:
    batch = _batch(db, strategy, stage, touched=touched)
    report = lead_search_recovery.clear_stalled(db, strategy, actor=user, now=NOW,
                                                dry_run=False)
    assert [entry["batch_id"] for entry in report["cleared"]] == [str(batch.id)]
    return batch


class TestAQueuedStageForAClearedSearchDoesNothing:
    def test_it_calls_no_provider_and_leaves_the_batch_cleared(
            self, db_session, test_user, verified_strategy, source):
        batch = _cleared(db_session, verified_strategy, test_user, m.BatchStage.SOURCING)
        batch_id, strategy_id = batch.id, verified_strategy.id
        before = _row(db_session, batch_id)
        error, moved = before.error, before.updated_at

        out = lead_tasks._run_stage(lead_tasks.source_leads_impl, str(batch_id), _Task())

        assert out == {"skipped": lead_tasks.SKIPPED_CLEARED}
        assert source.searches == 0, "a cleared search must not pay the provider"
        after = _row(db_session, batch_id)
        assert after.stage is m.BatchStage.FAILED and after.error == error
        assert after.updated_at == moved, "a refused stage writes no heartbeat"
        assert lead_tasks.batch_in_flight(db_session, strategy_id) is None

    @pytest.mark.parametrize("impl", [
        "source_leads_impl", "enrich_leads_impl", "qualify_leads_impl",
        "find_missing_emails_impl", "verify_emails_impl", "finalize_lead_batch_impl"])
    def test_every_stage_of_the_chain_is_refused(
            self, db_session, test_user, verified_strategy, source, impl):
        batch = _cleared(db_session, verified_strategy, test_user, m.BatchStage.ENRICHING)
        batch_id = batch.id

        out = lead_tasks._run_stage(getattr(lead_tasks, impl), str(batch_id), _Task())

        assert out == {"skipped": lead_tasks.SKIPPED_CLEARED}
        assert _row(db_session, batch_id).stage is m.BatchStage.FAILED

    def test_a_batch_that_failed_by_itself_is_not_a_cleared_one(
            self, db_session, verified_strategy):
        """Only a person's clear is refused: a batch FAILED by a broken stage
        runs a queued stage exactly as it did before."""
        batch = _batch(db_session, verified_strategy, m.BatchStage.FAILED, touched=STALE)
        batch.error = "CircuitOpenError: [hunter] circuit open"
        db_session.commit()

        assert lead_tasks._run_stage(lambda s, b: "ran", str(batch.id), _Task()) == "ran"

    def test_a_failed_batch_with_no_error_text_still_runs(self, db_session,
                                                          verified_strategy):
        """NULL error: `NOT (FAILED AND error LIKE ...)` must not become NULL."""
        batch = _batch(db_session, verified_strategy, m.BatchStage.FAILED, touched=STALE)

        assert lead_tasks._run_stage(lambda s, b: "ran", str(batch.id), _Task()) == "ran"


class TestADeliberateRevivalStillRuns:
    def test_resume_verification_after_a_clear_runs_its_chain(
            self, db_session, test_user, verified_strategy):
        batch = _cleared(db_session, verified_strategy, test_user, m.BatchStage.VERIFYING)
        batch_id = batch.id
        _lead(db_session, verified_strategy, batch, m.LeadStatus.EMAIL_FOUND, 1,
              email="lead1@example.com")
        ran: list[str] = []

        def chain(bid):
            # Not run inline: _run_stage closes the session the caller is using.
            ran.append(str(bid))

        out = lead_batch_resume.resume_strategy(db_session, verified_strategy, now=NOW,
                                                dry_run=False, start_chain=chain)

        assert out["resumed"] == [str(batch_id)]
        assert ran == [str(batch_id)]
        row = _row(db_session, batch_id)
        assert row.stage is m.BatchStage.VERIFYING and row.error is None
        assert lead_tasks._run_stage(lambda s, b: "verified", str(batch_id),
                                     _Task()) == "verified", "the resumed stage must run"

    def test_lead_recovery_after_a_clear_runs_its_chain(
            self, db_session, test_user, verified_strategy):
        batch = _cleared(db_session, verified_strategy, test_user,
                         m.BatchStage.FINDING_EMAILS)
        batch_id = batch.id
        _lead(db_session, verified_strategy, batch, m.LeadStatus.ENRICHED, 1)
        ran: list[str] = []

        def chain(bid):
            # Not run inline: _run_stage closes the session recover() is using.
            ran.append(str(bid))

        out = lead_recovery.recover(db_session, verified_strategy, now=NOW, dry_run=False,
                                    start_chain=chain)

        assert out["batches"] == [str(batch_id)] and out["stranded"] == 1
        assert ran == [str(batch_id)]
        row = _row(db_session, batch_id)
        assert row.stage is m.BatchStage.QUALIFYING and row.error is None
        assert lead_tasks._run_stage(lambda s, b: "found", str(batch_id), _Task()) == "found"


class TestAStageThatHasStartedAlwaysShowsIt:
    def test_a_stage_writes_a_heartbeat_before_its_first_provider_call(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)
        seen: list[datetime] = []

        def impl(session, batch_id):
            seen.append(_aware(session.get(m.LeadBatch, batch_id).updated_at))
            return "ran"

        assert lead_tasks._run_stage(impl, str(batch.id), _Task()) == "ran"
        assert seen == [LATER]

    def test_a_started_stage_no_longer_reads_as_stalled(
            self, db_session, test_user, verified_strategy, source):
        """Silent since STALE, then its source stage starts: a clear asked for
        at that moment must leave it alone."""
        batch = _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)
        batch_id, strategy_id, user_id = batch.id, verified_strategy.id, test_user.id
        lead_tasks._run_stage(lead_tasks.source_leads_impl, str(batch_id), _Task())

        report = lead_search_recovery.clear_stalled(
            db_session, db_session.get(m.Strategy, strategy_id),
            actor=db_session.get(m.User, user_id), now=LATER, dry_run=False)

        assert report["cleared"] == []
        assert [b["batch_id"] for b in report["skipped_running"]] == [str(batch_id)]
        assert _row(db_session, batch_id).stage is m.BatchStage.SOURCING

    def test_a_retry_that_fails_with_the_same_error_still_moves_the_heartbeat(
            self, db_session, verified_strategy, monkeypatch):
        """The same error text twice changes no column, so `onupdate` alone
        left the batch silent across its retries."""
        batch = _batch(db_session, verified_strategy, m.BatchStage.ENRICHING, touched=STALE)
        batch_id = batch.id
        batch.error = "RuntimeError: provider down"
        batch.updated_at = STALE
        db_session.commit()

        def boom(session, bid):
            # The attempt took four minutes and then failed.
            monkeypatch.setattr(lead_tasks, "_heartbeat_now",
                                lambda: LATER + timedelta(minutes=4))
            raise RuntimeError("provider down")

        with pytest.raises(RuntimeError, match="retry scheduled"):
            lead_tasks._run_stage(boom, str(batch_id), _Task(retries=1))

        row = _row(db_session, batch_id)
        assert row.stage is m.BatchStage.ENRICHING
        assert row.error == "RuntimeError: provider down"
        assert _aware(row.updated_at) == LATER + timedelta(minutes=4)

    def test_the_window_exceeds_every_silent_gap_of_a_started_stage(self):
        """The arithmetic in the spec, from the settings (no magic number).
        A started stage is silent for at most ONE attempt (the hard task
        limit; provider backoff sleeps inside it), and between a failed
        attempt and its retry for the countdown. The window must cover the
        longest of these with a whole further attempt of queue wait to
        spare."""
        hard_limit = celery_module.celery_app.conf.task_time_limit
        assert hard_limit == settings.pipeline_step_timeout_seconds + 60
        longest_started_gap = max(hard_limit, lead_tasks.STAGE_RETRY_COUNTDOWN_SECONDS)
        window = pipeline_run.stalled_after().total_seconds()

        assert window >= longest_started_gap + hard_limit
        assert settings.external_backoff_base_seconds >= 0
        assert 120 < settings.pipeline_step_timeout_seconds, (
            "one provider backoff sleep (capped at 120 s) must fit inside an attempt")


class TestThePreviewWarnsWhenTheQueueCannotBeRuledOut:
    def test_a_search_silent_for_less_than_the_redelivery_window_carries_a_caution(
            self, db_session, test_user, verified_strategy):
        _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=STALE)

        preview = lead_search_recovery.clear_stalled(db_session, verified_strategy,
                                                     actor=test_user, now=NOW)

        caution = preview["cleared"][0]["caution"]
        assert caution and "13 minutes ago" in caution
        assert "worker" in caution and "waiting its turn" in caution
        assert "2 hours" in caution

    def test_a_search_silent_for_days_carries_none(self, db_session, test_user,
                                                   verified_strategy):
        _batch(db_session, verified_strategy, m.BatchStage.SOURCING, touched=TEN_DAYS)

        preview = lead_search_recovery.clear_stalled(db_session, verified_strategy,
                                                     actor=test_user, now=NOW)

        assert preview["cleared"][0]["caution"] is None

    def test_the_bound_is_the_brokers_own_redelivery_timeout(self):
        configured = celery_module.celery_app.conf.broker_transport_options
        assert (lead_search_recovery.queue_window().total_seconds()
                == configured["visibility_timeout"])
