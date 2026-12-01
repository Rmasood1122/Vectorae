"""The verify stage survives verifier errors and long batches, and a stopped
batch can be run again (docs/features/lead-verify-resume.md).

BEFORE: one Hunter 202/222 or quota error raised out of verify_emails_impl,
the stage retried three times and the chain ended -- finalize (the only
automatic scoring call) never ran. A large import could not finish inside the
task time limit either. Nothing ever started a stopped batch again.

Offline: SQLite, FakeVerifier, a fake clock (no waiting), no broker.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.integrations.hunter import VerificationPending
from app.integrations.plumbing import ExternalAPIError
from app.services import lead_batch_resume, system_settings
from app.workers import lead_tasks
from tests.conftest import FakeVerifier, auth_headers


def add_leads(db, batch, n, status=m.LeadStatus.EMAIL_FOUND, prefix="p"):
    leads = []
    for i in range(n):
        lead = m.Lead(strategy_id=batch.strategy_id, batch_id=batch.id,
                      full_name=f"Person {prefix}{i}", email=f"{prefix}{i}@example.com",
                      company="Example Co", title="Owner", source="fakesource",
                      external_id=f"{prefix}{i}-{uuid.uuid4().hex[:6]}", status=status)
        db.add(lead)
        leads.append(lead)
    db.commit()
    return leads


def statuses(db, batch):
    return sorted(s.value for s in db.execute(
        select(m.Lead.status).where(m.Lead.batch_id == batch.id)).scalars())


class Scripted(FakeVerifier):
    """Raises the scripted exception for an address, else deliverable."""

    def __init__(self, errors=None, always=None):
        super().__init__()
        self.errors = errors or {}
        self.always = always

    def verify(self, email):
        if self.always is not None:
            self.verify_calls += 1
            raise self.always
        if email in self.errors:
            self.verify_calls += 1
            raise self.errors[email]
        return super().verify(email)


def pending():
    return VerificationPending("hunter", "/email-verifier", "HTTP 202: not a final answer",
                               status=202)


def quota():
    return ExternalAPIError("hunter", "/email-verifier", "HTTP 429", status=429)


class TestVerifierErrors:
    #: The LEGACY single-provider stage. GAP-OUT-04 / #332 made the provider
    #: chain the default, so the flag is set here, not leaned on (M-81). The
    #: OnTheDefaultPath subclass below runs every test again with it on.
    WATERFALL = False

    @pytest.fixture(autouse=True)
    def _verify_path(self, db_session):
        system_settings.set(db_session, "waterfall_enrichment_enabled", self.WATERFALL)

    def test_a_pending_answer_skips_that_lead_only(self, db_session, lead_batch):
        add_leads(db_session, lead_batch, 3)
        verifier = Scripted(errors={"p1@example.com": pending()})
        counts = lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)
        assert counts["verified"] == 2 and counts["pending"] == 1
        assert statuses(db_session, lead_batch) == ["email_found", "verified", "verified"]

    def test_repeated_provider_errors_stop_asking_and_keep_the_leads(
            self, db_session, lead_batch):
        add_leads(db_session, lead_batch, 10)
        verifier = Scripted(always=quota())
        counts = lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)
        assert counts["stopped"] == "verifier_errors"
        assert verifier.verify_calls == lead_tasks.VERIFY_PROVIDER_FAILURE_LIMIT
        assert statuses(db_session, lead_batch) == ["email_found"] * 10
        db_session.refresh(lead_batch)
        assert "email verification stopped" in lead_batch.error
        assert "429" in lead_batch.error

    def test_one_error_between_good_answers_does_not_stop(self, db_session, lead_batch):
        add_leads(db_session, lead_batch, 4)
        verifier = Scripted(errors={"p1@example.com": quota()})
        counts = lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)
        assert counts["verified"] == 3 and counts["unverified"] == 1
        assert "stopped" not in counts

    def test_the_chain_still_finalizes_and_scores_after_a_stop(
            self, db_session, lead_batch, fake_claude):
        add_leads(db_session, lead_batch, 4)
        lead_tasks.verify_emails_impl(db_session, lead_batch.id, Scripted(always=quota()))
        lead_tasks.finalize_lead_batch_impl(db_session, lead_batch.id)
        db_session.refresh(lead_batch)
        assert lead_batch.stage is m.BatchStage.FINALIZED
        scored = db_session.execute(
            select(m.Lead).where(m.Lead.batch_id == lead_batch.id,
                                 m.Lead.ai_scored_at.is_not(None))).scalars().all()
        assert len(scored) == 4, "unverified leads are still scored"

    def test_an_unexpected_error_still_propagates(self, db_session, lead_batch):
        add_leads(db_session, lead_batch, 1)
        with pytest.raises(RuntimeError):
            lead_tasks.verify_emails_impl(db_session, lead_batch.id,
                                          Scripted(always=RuntimeError("bug")))


class TestLongBatches:
    #: The LEGACY single-provider stage. GAP-OUT-04 / #332 made the provider
    #: chain the default, so the flag is set here, not leaned on (M-81). The
    #: OnTheDefaultPath subclass below runs every test again with it on.
    WATERFALL = False

    @pytest.fixture(autouse=True)
    def _verify_path(self, db_session):
        system_settings.set(db_session, "waterfall_enrichment_enabled", self.WATERFALL)

    def test_the_time_share_hands_over_and_the_next_run_continues(
            self, db_session, lead_batch, monkeypatch):
        add_leads(db_session, lead_batch, 5)
        ticks = iter([0.0, 0.0, 10_000.0])  # start, lead 2 check, lead 3 check
        monkeypatch.setattr(lead_tasks, "_clock", lambda: next(ticks))
        verifier = FakeVerifier()
        with pytest.raises(lead_tasks.StageIncomplete) as stop:
            lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)
        assert verifier.verify_calls == 2
        assert stop.value.after is not None

        monkeypatch.setattr(lead_tasks, "_clock", lambda: 0.0)
        counts = lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier,
                                               after=stop.value.after)
        assert counts["verified"] == 3
        assert verifier.verify_calls == 5, "no lead was verified twice"
        assert statuses(db_session, lead_batch) == ["verified"] * 5

    def test_the_first_lead_is_always_processed(self, db_session, lead_batch, monkeypatch):
        add_leads(db_session, lead_batch, 2)
        monkeypatch.setattr(lead_tasks, "_clock", iter([0.0, 10_000.0]).__next__)
        verifier = FakeVerifier()
        with pytest.raises(lead_tasks.StageIncomplete):
            lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)
        assert verifier.verify_calls == 1, "every run makes progress"

    def test_a_chunk_boundary_hands_over(self, db_session, lead_batch, monkeypatch):
        monkeypatch.setattr(lead_tasks, "VERIFY_CHUNK", 2)
        add_leads(db_session, lead_batch, 5)
        verifier = FakeVerifier()
        after, runs = None, 0
        while True:
            runs += 1
            try:
                lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier,
                                              after=after)
                break
            except lead_tasks.StageIncomplete as stop:
                after = stop.after
        assert runs == 3 and verifier.verify_calls == 5
        assert statuses(db_session, lead_batch) == ["verified"] * 5

    def test_pending_leads_do_not_loop_forever(self, db_session, lead_batch, monkeypatch):
        monkeypatch.setattr(lead_tasks, "VERIFY_CHUNK", 2)
        leads = add_leads(db_session, lead_batch, 4)
        verifier = Scripted(errors={lead.email: pending() for lead in leads})
        after, runs = None, 0
        while runs < 10:
            runs += 1
            try:
                lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier,
                                              after=after)
                break
            except lead_tasks.StageIncomplete as stop:
                after = stop.after
        assert runs == 2 and verifier.verify_calls == 4

    def test_the_task_replaces_itself_and_keeps_the_chain(self, db_session, lead_batch,
                                                           monkeypatch):
        add_leads(db_session, lead_batch, 1)
        marker = uuid.uuid4()

        def stage(impl, batch_id, task):
            raise lead_tasks.StageIncomplete(marker, {})

        replaced = {}

        class Replaced(Exception):
            pass

        def replace(sig):
            replaced["kwargs"] = dict(sig.kwargs)
            return Replaced()

        monkeypatch.setattr(lead_tasks, "_run_stage", stage)
        monkeypatch.setattr(lead_tasks.verify_emails, "replace", replace)
        with pytest.raises(Replaced):
            lead_tasks.verify_emails.run(batch_id=str(lead_batch.id))
        assert replaced["kwargs"] == {"batch_id": str(lead_batch.id), "after": str(marker)}


class TestVerifierErrorsOnTheDefaultPath(TestVerifierErrors):
    """The same behaviours with the provider chain on, which is what production
    runs since GAP-OUT-04 / #332. These leads carry no stored verdict (an
    import, a resume, a flag switched mid-batch), so the verify stage itself
    asks the provider -- and a 202 or a used-up quota must cost what it costs
    on the legacy path: one lead, or a clean stop, never the batch."""

    WATERFALL = True

    def test_a_failed_call_is_ledgered_as_an_error(self, db_session, lead_batch):
        add_leads(db_session, lead_batch, 2)
        lead_tasks.verify_emails_impl(db_session, lead_batch.id,
                                      Scripted(errors={"p0@example.com": quota()}))
        outcomes = sorted(a.outcome for a in db_session.query(m.EnrichmentAttempt).all())
        assert outcomes == ["error", "valid"]

    def test_a_stored_verdict_is_mapped_without_asking_again(self, db_session, lead_batch):
        from app.services import waterfall_enrichment as wf

        leads = add_leads(db_session, lead_batch, 3)
        for lead in leads[:2]:
            wf.store_verdict(lead, verdict=wf.VALID, email=lead.email, provider="fakesource",
                             verifier="fakeverifier", score=90, legacy_status="deliverable")
        db_session.commit()
        verifier = Scripted(always=quota())
        counts = lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)
        assert counts["verified"] == 2 and counts["unverified"] == 1
        assert verifier.verify_calls == 1, "only the lead with no verdict is asked about"
        assert statuses(db_session, lead_batch) == ["email_found", "verified", "verified"]


class TestLongBatchesOnTheDefaultPath(TestLongBatches):
    """A large import has no stored verdicts, so with the chain on the verify
    stage pays for every one of them and needs the same handover."""

    WATERFALL = True


class TestResumeScoring:
    """A resumed batch scores only the leads that have no score yet and does
    not announce the batch again (review finding: a resume re-scored every
    scorable lead and re-sent the lead_sourced webhook)."""

    def test_resume_scores_only_new_leads_and_does_not_re_emit(
            self, db_session, lead_batch, fake_claude, monkeypatch):
        emitted: list = []
        monkeypatch.setattr(lead_tasks, "_emit_lead_sourced",
                            lambda session, batch: emitted.append(batch.id))

        first = add_leads(db_session, lead_batch, 2, status=m.LeadStatus.VERIFIED, prefix="a")
        lead_tasks.finalize_lead_batch_impl(db_session, lead_batch.id)
        assert emitted == [lead_batch.id], "the first finalize announces the batch once"
        for lead in first:
            db_session.refresh(lead)  # read back as SQLite stores it
        before = {lead.id: lead.ai_scored_at for lead in first}
        assert all(before.values()), "first run scored the verified leads"
        emitted.clear()

        new = add_leads(db_session, lead_batch, 2, prefix="b")
        lead_batch.stage = m.BatchStage.FAILED
        db_session.commit()
        lead_tasks.verify_emails_impl(db_session, lead_batch.id, FakeVerifier())
        lead_tasks.finalize_lead_batch_impl(db_session, lead_batch.id, resume=True)

        for lead in first:
            db_session.refresh(lead)
            assert lead.ai_scored_at == before[lead.id], "already-scored lead was not re-scored"
        for lead in new:
            db_session.refresh(lead)
            assert lead.ai_scored_at is not None, "new lead was scored"
        assert emitted == [], "resume does not send lead_sourced again"

    def test_score_batch_only_unscored_skips_scored_leads(self, db_session, lead_batch,
                                                          fake_claude):
        from app.services import lead_scoring

        scored = add_leads(db_session, lead_batch, 1, status=m.LeadStatus.VERIFIED, prefix="s")
        lead_scoring.score_batch(db_session, lead_batch.id, only_unscored=False)
        db_session.refresh(scored[0])
        stamp = scored[0].ai_scored_at
        add_leads(db_session, lead_batch, 1, status=m.LeadStatus.VERIFIED, prefix="u")
        assert lead_scoring.score_batch(db_session, lead_batch.id, only_unscored=True) == 1
        db_session.refresh(scored[0])
        assert scored[0].ai_scored_at == stamp


class TestResume:
    @pytest.fixture()
    def started(self):
        return []

    def test_a_stopped_batch_is_run_again(self, db_session, lead_batch,
                                          verified_strategy, started):
        add_leads(db_session, lead_batch, 3)
        lead_batch.stage = m.BatchStage.FAILED
        lead_batch.error = "monthly spend cap reached: $3.00 this month"
        db_session.commit()
        out = lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                                dry_run=False, start_chain=started.append)
        assert out == {"resumed": [str(lead_batch.id)], "skipped_running": [],
                       "leads_to_verify": 3, "dry_run": False}
        assert started == [str(lead_batch.id)]
        db_session.refresh(lead_batch)
        assert lead_batch.stage is m.BatchStage.VERIFYING and lead_batch.error is None

    def test_a_finalized_batch_with_unverified_leads_is_run_again(
            self, db_session, lead_batch, verified_strategy, started):
        add_leads(db_session, lead_batch, 2)
        add_leads(db_session, lead_batch, 2, status=m.LeadStatus.VERIFIED, prefix="v")
        lead_batch.stage = m.BatchStage.FINALIZED
        db_session.commit()
        out = lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                                dry_run=False, start_chain=started.append)
        assert out["leads_to_verify"] == 2 and started == [str(lead_batch.id)]

    def test_a_batch_that_is_still_running_is_left_alone(
            self, db_session, lead_batch, verified_strategy, started):
        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.VERIFYING
        db_session.commit()
        out = lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                                dry_run=False, start_chain=started.append)
        assert out["resumed"] == [] and out["skipped_running"] == [str(lead_batch.id)]
        assert started == []

    def test_the_heartbeat_not_the_leads_decides_whether_a_run_is_alive(
            self, db_session, lead_batch, verified_strategy, started):
        # Leads that keep getting pending answers are never written, so the
        # batch's own heartbeat is what shows a run is still going.
        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.VERIFYING
        lead_batch.updated_at = datetime.now(timezone.utc) - timedelta(days=2)
        db_session.commit()
        out = lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                                dry_run=False, start_chain=started.append)
        assert out["resumed"] == [str(lead_batch.id)], "an old heartbeat means not running"

    def test_a_verifying_batch_that_went_quiet_is_run_again(
            self, db_session, lead_batch, verified_strategy, started):
        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.VERIFYING
        db_session.commit()
        later = datetime.now(timezone.utc) + timedelta(hours=2)
        out = lead_batch_resume.resume_strategy(db_session, verified_strategy, now=later,
                                                dry_run=False, start_chain=started.append)
        assert out["resumed"] == [str(lead_batch.id)]

    def test_nothing_waiting_resumes_nothing(self, db_session, lead_batch,
                                             verified_strategy, started):
        add_leads(db_session, lead_batch, 2, status=m.LeadStatus.VERIFIED)
        out = lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                                dry_run=False, start_chain=started.append)
        assert out == {"resumed": [], "skipped_running": [], "leads_to_verify": 0,
                       "dry_run": False}


class TestResumeDryRun:
    """PR2 of 4 (docs/features/pipeline-health-checks.md): resume_strategy's
    own default changed to dry_run=True, mirroring lead_recovery.recover, so
    the new Doctor-fix caller can preview before spending a verifier credit."""

    @pytest.fixture()
    def started(self):
        return []

    def test_the_default_previews_and_writes_nothing(
            self, db_session, lead_batch, verified_strategy, started):
        add_leads(db_session, lead_batch, 3)
        lead_batch.stage = m.BatchStage.FAILED
        lead_batch.error = "monthly spend cap reached: $3.00 this month"
        db_session.commit()

        out = lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                                 start_chain=started.append)

        assert out == {"resumed": [str(lead_batch.id)], "skipped_running": [],
                       "leads_to_verify": 3, "dry_run": True}
        assert started == [], "a dry run must never start the verify chain"
        db_session.refresh(lead_batch)
        assert lead_batch.stage is m.BatchStage.FAILED, "dry run moved the batch's stage"
        assert lead_batch.error == "monthly spend cap reached: $3.00 this month"

    def test_the_default_does_not_repoint_the_verifier(
            self, db_session, lead_batch, verified_strategy, monkeypatch, started):
        """No commit, no provider call: proven here by the verifier pin,
        which only an apply (dry_run=False) is allowed to touch."""
        from app.config import settings

        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.FAILED
        lead_batch.verifier_provider = "hunter"
        db_session.commit()
        monkeypatch.setattr(settings, "email_verifier_provider", "apollo")

        lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                          start_chain=started.append)

        db_session.refresh(lead_batch)
        assert lead_batch.verifier_provider == "hunter"
        assert started == []

    def test_a_still_running_batch_is_reported_skipped_under_dry_run_too(
            self, db_session, lead_batch, verified_strategy, started):
        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.VERIFYING
        db_session.commit()

        out = lead_batch_resume.resume_strategy(db_session, verified_strategy,
                                                 start_chain=started.append)

        assert out["resumed"] == [] and out["skipped_running"] == [str(lead_batch.id)]
        assert started == []


class TestRouteResumeUnchanged:
    """TestResume's own route tests, proving the route's behavior stays
    "actually resume" -- it now passes dry_run=False explicitly to
    lead_batch_resume.resume_strategy, whose own default flipped to True in
    this PR."""

    @pytest.fixture()
    def started(self):
        return []

    def test_route_resumes_own_strategy(self, client, db_session, lead_batch,
                                        verified_strategy, monkeypatch, started):
        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.FAILED
        db_session.commit()
        monkeypatch.setattr(lead_tasks, "start_resume_chain", started.append)
        response = client.post(f"/strategies/{verified_strategy.id}/leads/verify/resume")
        assert response.status_code == 202, response.text
        assert response.json()["resumed"] == [str(lead_batch.id)]
        assert started == [str(lead_batch.id)]

    def test_route_answers_409_when_nothing_waits(self, client, verified_strategy):
        response = client.post(f"/strategies/{verified_strategy.id}/leads/verify/resume")
        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "nothing_to_resume"

    def test_another_accounts_strategy_is_404(self, client, db_session, lead_batch,
                                              verified_strategy, monkeypatch, started):
        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.FAILED
        other = m.User(email="tenant-b-resume@example.com", email_verified=True)
        db_session.add(other)
        db_session.commit()
        monkeypatch.setattr(lead_tasks, "start_resume_chain", started.append)
        response = client.post(f"/strategies/{verified_strategy.id}/leads/verify/resume",
                               headers=auth_headers(other))
        assert response.status_code == 404
        assert started == []


class TestResumeUsesTodaysVerifier:
    """A batch stores the verifier it was created with, and `_get_verifier`
    reads `batch.verifier_provider or settings...`. So a batch created while
    Hunter was configured stays pinned to Hunter for ever -- and when
    Hunter's quota ran out (HTTP 429 on every call, breaker open) that pin
    made the batch permanently unverifiable with no way to move it short of
    writing to the database. A resume is an operator saying "run this now",
    so it runs under today's configuration.
    """

    def test_a_resume_repoints_a_batch_pinned_to_a_dead_provider(
            self, db_session, lead_batch, verified_strategy, monkeypatch):
        from app.config import settings

        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.FAILED
        lead_batch.verifier_provider = "hunter"
        db_session.commit()
        monkeypatch.setattr(settings, "email_verifier_provider", "apollo")

        lead_batch_resume.resume_strategy(db_session, verified_strategy, dry_run=False,
                                          start_chain=lambda _bid: None)
        db_session.refresh(lead_batch)
        assert lead_batch.verifier_provider == "apollo"

    def test_a_batch_left_alone_keeps_its_provider(
            self, db_session, lead_batch, verified_strategy, monkeypatch):
        """A batch that is still running is not touched at all -- including
        its verifier, which would otherwise change under a live run."""
        from datetime import datetime, timezone

        from app.config import settings

        add_leads(db_session, lead_batch, 2)
        lead_batch.stage = m.BatchStage.VERIFYING
        lead_batch.verifier_provider = "hunter"
        lead_batch.updated_at = datetime.now(timezone.utc)
        db_session.commit()
        monkeypatch.setattr(settings, "email_verifier_provider", "apollo")

        out = lead_batch_resume.resume_strategy(db_session, verified_strategy, dry_run=False,
                                                start_chain=lambda _bid: None)
        assert out["skipped_running"] == [str(lead_batch.id)]
        db_session.refresh(lead_batch)
        assert lead_batch.verifier_provider == "hunter"
