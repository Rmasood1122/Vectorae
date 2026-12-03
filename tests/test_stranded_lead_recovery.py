"""A provider outage must not strand leads, kill a stage for one lead, or
block a strategy's sourcing for ever.

Spec: docs/features/stranded-lead-recovery.md (GAP-LV-18). A: a stranded lead
(enriched, no email, batch not running) is recoverable. B: one lead's 4xx drops
THAT lead; an open breaker or a 429 stops the stage cleanly. C: a stage that
has used its last retry leaves the batch FAILED.

Offline and deterministic (R-G6): SQLite, fakes, injected clock and chain, and
every timestamp a test compares against is pinned (M-69).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.integrations.plumbing import CircuitOpenError, ExternalAPIError, RateLimitExceeded
from app.services import lead_recovery, sequence_engine, system_settings
from app.workers import lead_tasks

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
STALE = NOW - timedelta(days=6)        # the incident: chains died 2026-11-23
FRESH = NOW - timedelta(seconds=30)    # inside lead_recovery._active_window()


class Chain:
    def __init__(self):
        self.started: list[str] = []

    def __call__(self, batch_id):
        self.started.append(batch_id)


def _batch(db, strategy, *, stage=m.BatchStage.FINDING_EMAILS, updated=STALE,
           error="CircuitOpenError: [hunter] circuit open — retry in ~174s"):
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=10, stage=stage,
                        source_provider="dataset", verifier_provider="fakeverifier",
                        error=error)
    db.add(batch)
    db.commit()
    batch.updated_at = updated          # pinned: never the DB's wall clock
    db.commit()
    return batch


def _lead(db, strategy, batch, *, ext, status=LeadStatus.ENRICHED, email=None,
          enrichment=None):
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id if batch else None,
                  source="dataset", external_id=ext, full_name="John A Smith",
                  company="Cool Air LLC", status=status, email=email,
                  enrichment_json=(enrichment if enrichment is not None
                                   else {"company_domain": "coolair.example.com"}))
    db.add(lead)
    db.commit()
    return lead



class TestTheSurveySeesStrandedLeads:
    def test_enriched_leads_with_no_email_in_a_dead_batch_are_counted(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="S1")
        _lead(db_session, verified_strategy, batch, ext="S2")
        _lead(db_session, verified_strategy, batch, ext="S3", status=LeadStatus.DROPPED,
              enrichment={"dropped_reason": "no_domain"})

        out = lead_recovery.survey(db_session, verified_strategy, now=NOW)

        assert out["stranded"] == 2
        assert out["dropped_total"] == 1, "stranded leads are not dropped leads"

    def test_a_running_batch_an_email_or_no_batch_is_not_stranded(
            self, db_session, verified_strategy):
        running = _batch(db_session, verified_strategy, updated=FRESH, error=None)
        _lead(db_session, verified_strategy, running, ext="S4")
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="S5", email="a@example.com")
        _lead(db_session, verified_strategy, None, ext="S6")

        assert lead_recovery.survey(db_session, verified_strategy, now=NOW)["stranded"] == 0


class TestRecoveringStrandedLeads:
    def test_a_dry_run_reports_them_and_writes_nothing(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="R1")
        _lead(db_session, verified_strategy, batch, ext="R2")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, now=NOW,
                                    start_chain=chain)

        assert out["dry_run"] is True
        assert out["stranded"] == 2
        assert out["recovered"] == 0
        db_session.refresh(batch)
        assert batch.stage is m.BatchStage.FINDING_EMAILS and batch.error
        assert chain.started == []

    @pytest.mark.parametrize("stage", [m.BatchStage.FINDING_EMAILS, m.BatchStage.FAILED,
                                       m.BatchStage.FINALIZED])
    def test_applying_it_resets_the_batch_and_starts_the_chain(
            self, db_session, verified_strategy, stage):
        batch = _batch(db_session, verified_strategy, stage=stage)
        lead = _lead(db_session, verified_strategy, batch, ext="R3")
        before = dict(lead.enrichment_json)
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        db_session.refresh(batch)
        db_session.refresh(lead)
        assert out["stranded"] == 1 and out["recovered"] == 0
        assert out["batches"] == [str(batch.id)]
        assert chain.started == [str(batch.id)]
        assert batch.stage is m.BatchStage.QUALIFYING and batch.error is None
        # Already `enriched`: no drop reason to move, no trail to write.
        assert lead.status is LeadStatus.ENRICHED
        assert lead.enrichment_json == before

    def test_a_lead_inside_a_still_running_batch_is_not_touched(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy, updated=FRESH, error=None)
        _lead(db_session, verified_strategy, batch, ext="R4")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        db_session.refresh(batch)
        assert out["stranded"] == 0
        assert out["skipped_running"] == [str(batch.id)]
        assert batch.stage is m.BatchStage.FINDING_EMAILS
        assert chain.started == []

    def test_recovering_again_at_once_does_not_dispatch_a_second_chain(
            self, db_session, verified_strategy):
        """A stranded lead does not change status, so the batch heartbeat is
        the ONLY thing stopping a second chain paying the finder twice."""
        batch = _batch(db_session, verified_strategy, stage=m.BatchStage.QUALIFYING,
                       error=None)
        _lead(db_session, verified_strategy, batch, ext="R5")
        chain = Chain()

        lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                              now=NOW, start_chain=chain)
        again = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                      now=NOW + timedelta(seconds=5), start_chain=chain)
        assert chain.started == [str(batch.id)]
        assert again["stranded"] == 0 and again["skipped_running"] == [str(batch.id)]

    def test_one_batch_one_chain_and_a_decision_drop_stays_dropped(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="R6")
        dropped = _lead(db_session, verified_strategy, batch, ext="R7",
                        status=LeadStatus.DROPPED,
                        enrichment={"dropped_reason": "no_email_found"})
        suppressed = _lead(db_session, verified_strategy, batch, ext="R9",
                           status=LeadStatus.DROPPED,
                           enrichment={"dropped_reason": "suppressed"})
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        db_session.refresh(dropped)
        db_session.refresh(suppressed)
        assert (out["recovered"], out["stranded"]) == (1, 1)
        assert dropped.status is LeadStatus.ENRICHED
        assert chain.started == [str(batch.id)]
        assert suppressed.status is LeadStatus.DROPPED
        assert suppressed.enrichment_json == {"dropped_reason": "suppressed"}

    def test_the_limit_is_not_spent_twice_on_a_stranded_only_batch(
            self, db_session, verified_strategy):
        """Once dropped leads have used `limit`, a stranded-only batch waits."""
        first = _batch(db_session, verified_strategy, stage=m.BatchStage.FINALIZED)
        _lead(db_session, verified_strategy, first, ext="L1", status=LeadStatus.DROPPED,
              enrichment={"dropped_reason": "no_domain"})
        second = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, second, ext="L2")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, limit=1,
                                    dry_run=False, now=NOW, start_chain=chain)

        assert chain.started == [str(first.id)]
        assert (out["recovered"], out["stranded"]) == (1, 0)

    def test_another_strategys_stranded_leads_are_never_touched(
            self, db_session, verified_strategy, product_with_strategy):
        """R-C4: every query is scoped to the strategy passed in."""
        _, other = product_with_strategy(m.FlowType.WITH_CLIENTS)
        theirs = _batch(db_session, other)
        _lead(db_session, other, theirs, ext="O1")
        chain = Chain()

        out = lead_recovery.recover(db_session, verified_strategy, dry_run=False,
                                    now=NOW, start_chain=chain)

        db_session.refresh(theirs)
        assert out["stranded"] == 0 and chain.started == []
        assert theirs.stage is m.BatchStage.FINDING_EMAILS


class TestTheRoutesShowStrandedLeads:
    @pytest.fixture(autouse=True)
    def _no_chain(self, monkeypatch):
        started: list[str] = []
        monkeypatch.setattr(lead_tasks, "start_recovery_chain", started.append)
        return started

    def test_both_routes_carry_the_count(self, client, db_session, verified_strategy,
                                         test_user, _no_chain):
        from tests.conftest import auth_headers

        # Stale against the REAL clock too: the routes do not take `now`.
        batch = _batch(db_session, verified_strategy, updated=NOW - timedelta(days=300))
        _lead(db_session, verified_strategy, batch, ext="H1")
        url = f"/strategies/{verified_strategy.id}/leads/recovery"
        headers = auth_headers(test_user)

        assert client.get(url, headers=headers).json()["stranded"] == 1
        assert client.post(url, headers=headers).json()["stranded"] == 1
        assert _no_chain == []
        applied = client.post(url + "?dry_run=false", headers=headers)
        assert applied.status_code == 200 and applied.json()["stranded"] == 1
        assert _no_chain == [str(batch.id)]



def _bad_request():
    return ExternalAPIError("hunter", "/email-finder", "HTTP 400: invalid_domain",
                            status=400)


OUTAGES = {
    "circuit_open": lambda: CircuitOpenError("hunter", 174),
    "rate_limited": lambda: RateLimitExceeded(
        "hunter", "/email-finder", "failed after 3 attempts (HTTP 429)", status=429),
    "plain_429": lambda: ExternalAPIError("hunter", "/email-finder", "HTTP 429", status=429),
}


class Finder:
    def __init__(self, answers):
        self.answers = answers
        self.calls: list[str] = []

    def find_email(self, full_name, domain):
        self.calls.append(full_name)
        answer = self.answers.get(full_name)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _named(db, strategy, batch, name):
    lead = _lead(db, strategy, batch, ext=name)
    lead.full_name = name
    db.commit()
    return lead


class TestOneLeadsRejectionDropsOnlyThatLead:
    @pytest.fixture(autouse=True)
    def _legacy_stage(self, db_session):
        system_settings.set(db_session, "waterfall_enrichment_enabled", False)

    def test_a_400_drops_that_lead_and_the_stage_goes_on(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy, error=None)
        bad = _named(db_session, verified_strategy, batch, "Bad Domain")
        good = _named(db_session, verified_strategy, batch, "Good Lead")
        finder = Finder({"Bad Domain": _bad_request(), "Good Lead": "good@example.com"})

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        db_session.refresh(bad)
        db_session.refresh(good)
        assert bad.status is LeadStatus.DROPPED
        assert bad.enrichment_json["dropped_reason"] == lead_tasks.FINDER_REJECTED
        assert bad.enrichment_json["provider_status"] == 400
        assert good.status is LeadStatus.EMAIL_FOUND and good.email == "good@example.com"
        assert counts["dropped_by_reason"] == {lead_tasks.FINDER_REJECTED: 1}
        assert "stopped" not in counts
        # A new, distinct reason -- and one recovery will retry.
        assert lead_tasks.FINDER_REJECTED not in ("no_email_found", "domain_lookup_error")
        assert lead_recovery.classify(lead_tasks.FINDER_REJECTED) == "recoverable"

    @pytest.mark.parametrize("outage", sorted(OUTAGES))
    def test_an_outage_stops_the_stage_and_keeps_the_rest_enriched(
            self, db_session, verified_strategy, outage):
        batch = _batch(db_session, verified_strategy, error=None)
        leads = [_named(db_session, verified_strategy, batch, f"Lead {i}") for i in range(3)]
        finder = Finder({lead.full_name: OUTAGES[outage]() for lead in leads})

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        db_session.expire_all()
        assert [lead.status for lead in leads] == [LeadStatus.ENRICHED] * 3
        assert counts["stopped"] == lead_tasks.FINDER_STOPPED and counts["dropped"] == 0
        assert len(finder.calls) == 1, "it must stop asking, not fail once per lead"
        assert "email search stopped" in db_session.get(m.LeadBatch, batch.id).error

    def test_a_5xx_still_fails_the_stage_as_before(self, db_session, verified_strategy):
        """Unchanged: neither this lead's fault nor a known pause, so it retries."""
        batch = _batch(db_session, verified_strategy, error=None)
        lead = _named(db_session, verified_strategy, batch, "Lead X")
        down = ExternalAPIError("hunter", "/email-finder", "HTTP 503", status=503)

        with pytest.raises(ExternalAPIError):
            lead_tasks.find_missing_emails_impl(db_session, batch.id,
                                                Finder({"Lead X": down}))

        db_session.rollback()
        db_session.refresh(lead)
        assert lead.status is LeadStatus.ENRICHED


class TestTheWaterfallStageDoesTheSame:
    @pytest.fixture()
    def script(self, db_session, monkeypatch):
        """Waterfall on, with run_for_lead raising what is scripted per name."""
        from app.services import waterfall_enrichment as wf

        system_settings.set(db_session, "waterfall_enrichment_enabled", True)
        script: dict[str, Exception] = {}

        def run_for_lead(db, lead, verifier, ctx, steps, **_):
            script.setdefault("calls", []).append(lead.full_name)
            if lead.full_name in script:
                raise script[lead.full_name]
            return wf.ChainResult(verdict=wf.NOT_FOUND)

        monkeypatch.setattr(wf, "configured_steps", lambda db, verifier: ([], []))
        monkeypatch.setattr(wf, "run_for_lead", run_for_lead)
        return script

    def test_a_400_drops_that_lead_only(self, db_session, verified_strategy, script):
        batch = _batch(db_session, verified_strategy, error=None)
        bad = _named(db_session, verified_strategy, batch, "Bad Domain")
        other = _named(db_session, verified_strategy, batch, "Other Lead")
        script["Bad Domain"] = _bad_request()

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder({}))

        db_session.refresh(bad)
        db_session.refresh(other)
        assert bad.enrichment_json["dropped_reason"] == lead_tasks.FINDER_REJECTED
        assert other.enrichment_json["dropped_reason"] == "no_email_found"
        assert counts["dropped"] == 2 and "stopped" not in counts

    @pytest.mark.parametrize("outage", sorted(OUTAGES))
    def test_an_outage_stops_the_stage(self, db_session, verified_strategy, script, outage):
        batch = _batch(db_session, verified_strategy, error=None)
        leads = [_named(db_session, verified_strategy, batch, f"Lead {i}") for i in range(3)]
        script.update({lead.full_name: OUTAGES[outage]() for lead in leads})

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder({}))

        db_session.expire_all()
        assert [lead.status for lead in leads] == [LeadStatus.ENRICHED] * 3
        assert counts["stopped"] == lead_tasks.FINDER_STOPPED and len(script["calls"]) == 1
        assert "email search stopped" in db_session.get(m.LeadBatch, batch.id).error


class _Task:
    """What _run_stage reads of a bound Celery task. Like Celery's own
    Task.retry, it raises the original exception once retries are spent."""

    max_retries = 3

    def __init__(self, retries):
        self.request = type("Request", (), {"retries": retries})()
        self.retried = 0

    def retry(self, exc=None, countdown=None):
        if self.request.retries >= self.max_retries:
            raise exc
        self.retried += 1
        return RuntimeError("retry scheduled")


def _circuit_open(session, batch_id):
    raise CircuitOpenError("hunter", 174)


class TestAnExhaustedStageIsTerminal:
    @pytest.fixture(autouse=True)
    def _session(self, db_session, monkeypatch):
        monkeypatch.setattr(lead_tasks, "SessionLocal", lambda: db_session)
        started: list[str] = []
        monkeypatch.setattr(lead_tasks, "start_lead_chain", started.append)
        return started

    def test_the_last_retry_leaves_the_batch_failed_with_its_error(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy, error=None)
        batch_id = batch.id

        with pytest.raises(CircuitOpenError):
            lead_tasks._run_stage(_circuit_open, str(batch_id), _Task(retries=3))

        batch = db_session.get(m.LeadBatch, batch_id)
        assert batch.stage is m.BatchStage.FAILED
        assert batch.error.startswith("CircuitOpenError: [hunter] circuit open")

    def test_an_earlier_retry_leaves_the_stage_alone(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy, error=None)
        batch_id = batch.id
        task = _Task(retries=1)

        with pytest.raises(RuntimeError, match="retry scheduled"):
            lead_tasks._run_stage(_circuit_open, str(batch_id), task)

        batch = db_session.get(m.LeadBatch, batch_id)
        assert batch.stage is m.BatchStage.FINDING_EMAILS, "a retry is still coming"
        assert batch.error and task.retried == 1

    def test_the_daily_sourcing_job_is_no_longer_blocked(
            self, db_session, verified_strategy, _session):
        verified_strategy.campaign_state = sequence_engine.CAMPAIGN_ACTIVE
        db_session.commit()
        batch = _batch(db_session, verified_strategy, error=None)
        # Setup only: the daily job no longer starts a batch for a strategy
        # with NO lead-search criteria on record (an unfiltered provider
        # search -- tests/test_auto_discovery_deadlock.py,
        # TestTheDailyJobNeverSearchesUnfiltered), so this strategy's batch
        # carries some. What is asserted below is unchanged.
        batch.icp_criteria_json = {"titles": ["Owner"], "locations": ["Texas"]}
        batch.updated_at = STALE            # stays pinned, as _batch pins it
        db_session.commit()
        batch_id = batch.id
        assert lead_tasks.auto_discover_leads_impl(db_session) == {"started": 0, "skipped": 1}

        with pytest.raises(CircuitOpenError):
            lead_tasks._run_stage(_circuit_open, str(batch_id), _Task(retries=3))

        assert lead_tasks.auto_discover_leads_impl(db_session)["started"] == 1
        assert len(_session) == 1

    def test_its_stranded_leads_are_then_recoverable_at_once(
            self, db_session, verified_strategy):
        """FAILED is not a running stage: no waiting out the heartbeat window."""
        batch = _batch(db_session, verified_strategy, updated=FRESH, error=None)
        _lead(db_session, verified_strategy, batch, ext="C1")
        batch_id, strategy_id = batch.id, verified_strategy.id
        with pytest.raises(CircuitOpenError):
            lead_tasks._run_stage(_circuit_open, str(batch_id), _Task(retries=3))

        # _run_stage closes its session, which here is the test's own.
        strategy = db_session.get(m.Strategy, strategy_id)
        out = lead_recovery.recover(db_session, strategy, now=NOW, start_chain=Chain())

        assert out["stranded"] == 1 and out["skipped_running"] == []
