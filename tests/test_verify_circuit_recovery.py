"""The verify stage survives an OPEN circuit breaker, not just a provider error
(docs/features/verify-circuit-recovery.md).

WHY THIS FILE EXISTS
    The verify stage already has a graceful path for a provider that is
    failing: keep the leads EMAIL_FOUND, write the reason on the batch, return
    counts so the chain reaches `finalize_lead_batch` and the leads are still
    scored (`app/workers/lead_tasks.py` verify_emails_impl, `except
    ExternalAPIError`). That path was unreachable for the condition that
    actually stopped production on 2026-11-22.

    `plumbing.CircuitOpenError` subclasses plain `Exception`, NOT
    `ExternalAPIError`, so once Hunter's 429s opened the breaker every
    `verifier.verify` raised straight past the handler. `_run_stage` then set
    `batch.error`, retried three times at 30 s against a breaker open for
    300 s -- a retry that cannot succeed -- and the task died. The chain
    (`start_lead_chain`) carries no `link_error`, so `finalize_lead_batch`
    never ran and the batch stayed at stage VERIFYING for ever.

    The damage is downstream and silent: `auto_discover_leads_impl` skips any
    strategy holding a batch that is not in a terminal stage, so one provider
    outage ended daily sourcing for that strategy permanently and the customer
    saw no new leads and no error.

WHAT MUST NOT REGRESS (R-G2)
    The verification gate itself is correct and is not relaxed here: a lead
    with no verdict stays EMAIL_FOUND. `ENROLLABLE_STATUSES` is exactly
    {VERIFIED}, so nothing unverified can be mailed. The only claim is that
    the BATCH finalizes instead of hanging.

Offline and deterministic (R-G6): SQLite session fixture, a scripted fake
verifier, no broker, no network, no sleeps.
"""

from __future__ import annotations

import pytest

from app.db import models as m
from app.integrations.plumbing import CircuitOpenError
from app.services import doctor, sequence_engine
from app.workers import lead_tasks
from tests.test_lead_verify_resume import Scripted, add_leads, statuses


def breaker_open() -> CircuitOpenError:
    """What `plumbing.CircuitBreaker.check()` raises while a provider is
    paused -- 300 s is this repo's configured cooldown."""
    return CircuitOpenError("hunter", 300)


class TestAnOpenBreakerIsAProviderFailure:
    def test_an_open_breaker_keeps_the_leads_and_records_the_reason(
            self, db_session, lead_batch):
        add_leads(db_session, lead_batch, 10)
        verifier = Scripted(always=breaker_open())

        counts = lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)

        assert counts["stopped"] == "verifier_circuit_open"
        assert statuses(db_session, lead_batch) == ["email_found"] * 10
        db_session.refresh(lead_batch)
        assert "circuit open" in lead_batch.error

    def test_the_stage_stops_asking_at_once(self, db_session, lead_batch):
        """An open breaker is a batch-wide condition, not one bad address:
        every further call fails instantly, so there is nothing to learn from
        asking again."""
        add_leads(db_session, lead_batch, 10)
        verifier = Scripted(always=breaker_open())

        lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)

        assert verifier.verify_calls == 1

    def test_a_breaker_that_opens_mid_batch_keeps_the_verdicts_already_won(
            self, db_session, lead_batch):
        # The stage reads leads in id order (its handover cursor), so "mid
        # batch" is the second lead by id, not the second one inserted.
        leads = sorted(add_leads(db_session, lead_batch, 3), key=lambda lead: lead.id)
        verifier = Scripted(errors={leads[1].email: breaker_open(),
                                    leads[2].email: breaker_open()})

        counts = lead_tasks.verify_emails_impl(db_session, lead_batch.id, verifier)

        assert counts["verified"] == 1 and counts["stopped"] == "verifier_circuit_open"
        assert statuses(db_session, lead_batch) == ["email_found", "email_found", "verified"]

    def test_no_lead_becomes_verified_without_a_verdict(self, db_session, lead_batch):
        """R-G2: the fix is about the batch finalizing, never about widening
        what counts as VERIFIED."""
        add_leads(db_session, lead_batch, 4)

        lead_tasks.verify_emails_impl(db_session, lead_batch.id,
                                      Scripted(always=breaker_open()))

        assert m.LeadStatus.VERIFIED.value not in statuses(db_session, lead_batch)

    def test_the_reason_is_classified_for_the_owner_report(self, db_session, lead_batch):
        """`doctor.classify_error` reads `batch.error`; the stored text must
        reach the 'provider_paused' cause, whose advice is that the provider
        resumes by itself -- otherwise the outage surfaces nowhere."""
        add_leads(db_session, lead_batch, 2)

        lead_tasks.verify_emails_impl(db_session, lead_batch.id,
                                      Scripted(always=breaker_open()))

        db_session.refresh(lead_batch)
        assert doctor.classify_error(lead_batch.error)[0] == "provider_paused"


class TestTheBatchIsNotStranded:
    class _Task:
        """The Celery task's retry seam. Retrying 3x at 30 s into a breaker
        that stays open 300 s cannot succeed and burns the batch's retries."""

        def retry(self, exc=None, countdown=None):
            raise AssertionError(f"an open breaker must not be retried: {exc!r}")

    def test_the_stage_returns_instead_of_retrying(self, db_session, lead_batch,
                                                   monkeypatch):
        add_leads(db_session, lead_batch, 3)
        monkeypatch.setattr(lead_tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None)
        verifier = Scripted(always=breaker_open())

        out = lead_tasks._run_stage(
            lambda session, bid: lead_tasks.verify_emails_impl(session, bid, verifier),
            str(lead_batch.id), self._Task())

        assert out["stopped"] == "verifier_circuit_open"

    def test_the_chain_reaches_a_terminal_stage_and_scores_the_leads(
            self, db_session, lead_batch, fake_claude):
        add_leads(db_session, lead_batch, 4)

        lead_tasks.verify_emails_impl(db_session, lead_batch.id,
                                      Scripted(always=breaker_open()))
        lead_tasks.finalize_lead_batch_impl(db_session, lead_batch.id)

        db_session.refresh(lead_batch)
        assert lead_batch.stage is m.BatchStage.FINALIZED
        assert lead_batch.summary_json["counts"]["email_found"] == 4

    def test_daily_sourcing_is_not_dead_ended_for_the_strategy(
            self, db_session, lead_batch, verified_strategy, fake_claude, monkeypatch):
        """The customer-visible damage: a batch left at VERIFYING makes
        `auto_discover_leads_impl` skip this strategy on every future run."""
        started: list[str] = []
        monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
        from app.services import business_dataset as _bd
        monkeypatch.setattr(_bd, "can_filter", lambda _c: True)
        verified_strategy.campaign_state = sequence_engine.CAMPAIGN_ACTIVE
        add_leads(db_session, lead_batch, 2)
        db_session.commit()

        lead_tasks.verify_emails_impl(db_session, lead_batch.id,
                                      Scripted(always=breaker_open()))
        lead_tasks.finalize_lead_batch_impl(db_session, lead_batch.id)

        out = lead_tasks.auto_discover_leads_impl(db_session)
        assert out["started"] == 1 and len(started) == 1


class TestUnexpectedErrorsStillFail:
    def test_a_bug_still_propagates(self, db_session, lead_batch):
        add_leads(db_session, lead_batch, 1)
        with pytest.raises(RuntimeError):
            lead_tasks.verify_emails_impl(db_session, lead_batch.id,
                                          Scripted(always=RuntimeError("bug")))
