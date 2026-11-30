"""The find-emails stage finishes a large batch (GAP-LV-19).

Seen in production 2026-11-29: two batches of about 140 dataset leads each
hit the Celery soft limit in `leadpilot.leads.find_emails`
(`SoftTimeLimitExceeded`, three times) and never reached the email search.

The stage looked up a company domain for EVERY lead of the batch before it
searched for a single email, so on a large batch the lookups alone used the
whole limit. A lookup that found nothing left no domain, so the retry asked
the provider about the same leads again: no progress, and the same calls
paid for on every attempt.

What is asserted here, on the legacy path and on the waterfall path:

  1. a lead is SETTLED (found or dropped) before the next lead is looked up;
  2. a run that uses its share of the time limit hands over;
  3. the handover asks about no lead twice, and the runs together finish;
  4. a batch larger than one chunk hands over too;
  5. the task replaces itself and keeps the rest of the chain.
"""

from __future__ import annotations

import uuid

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.services import business_dataset as bd
from app.services import system_settings
from app.workers import lead_tasks


class Finder:
    """Records every provider call in order. Finds nothing unless told to."""

    def __init__(self, domains=None, emails=None):
        self.domains = domains or {}
        self.emails = emails or {}
        self.calls: list[tuple[str, str]] = []

    def find_domain(self, company):
        self.calls.append(("domain", company))
        return self.domains.get(company, (None, None))

    def find_email(self, full_name, domain):
        self.calls.append(("email", domain))
        return self.emails.get((full_name, domain))

    def verify(self, email):  # the waterfall verifies what it finds
        raise AssertionError("no address is found in these tests")

    def domain_lookups(self) -> list[str]:
        return [name for kind, name in self.calls if kind == "domain"]


def _batch(db_session, strategy):
    batch = m.LeadBatch(strategy_id=strategy.id, source_provider=bd.SOURCE,
                        requested_leads=5, stage=m.BatchStage.ENRICHING,
                        verifier_provider="fakeverifier")
    db_session.add(batch)
    db_session.commit()
    return batch


def _leads(db_session, strategy, batch, count):
    leads = []
    for i in range(count):
        lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source=bd.SOURCE,
                      external_id=f"H{i}", full_name=f"Pat Doe {i}",
                      company=f"Contractor {i} LLC", status=LeadStatus.ENRICHED,
                      enrichment_json={"raw": {"state": "tx"}})
        db_session.add(lead)
        leads.append(lead)
    db_session.commit()
    return leads


def _statuses(db_session, leads):
    out = []
    for lead in leads:
        db_session.refresh(lead)
        out.append(lead.status)
    return out


def _run_to_the_end(db_session, batch, finder, limit=20):
    runs = 0
    while True:
        runs += 1
        assert runs <= limit, "the stage never finished"
        try:
            lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)
            return runs
        except lead_tasks.StageIncomplete:
            continue


@pytest.fixture(params=[False, True], ids=["legacy", "waterfall"])
def path(request, db_session):
    system_settings.set(db_session, "waterfall_enrichment_enabled", request.param)
    return request.param


class TestOneLeadAtATime:
    def test_a_lead_is_settled_before_the_next_is_looked_up(
            self, db_session, verified_strategy, path, monkeypatch):
        """The run is cut short after the first lead. That lead must already be
        settled -- before this, every lead had been looked up and none was."""
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, 3)
        finder = Finder()
        monkeypatch.setattr(lead_tasks, "_clock", iter([0.0, 10_000.0]).__next__)

        with pytest.raises(lead_tasks.StageIncomplete):
            lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        assert len(finder.domain_lookups()) == 1
        statuses = _statuses(db_session, leads)
        assert statuses.count(LeadStatus.DROPPED) == 1
        assert statuses.count(LeadStatus.ENRICHED) == 2

    def test_the_first_lead_is_always_processed(
            self, db_session, verified_strategy, path, monkeypatch):
        """A run with no time left still settles one lead, so a handover can
        never loop without progress."""
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, 2)
        monkeypatch.setattr(lead_tasks, "_clock", iter([0.0, 10_000.0]).__next__)

        with pytest.raises(lead_tasks.StageIncomplete):
            lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder())

        assert _statuses(db_session, leads).count(LeadStatus.ENRICHED) == 1


class TestHandover:
    def test_no_lead_is_asked_about_twice_and_the_runs_finish(
            self, db_session, verified_strategy, path, monkeypatch):
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, 5)
        finder = Finder()
        # Every run gets time for exactly one lead.
        ticks = iter(float(n) * 10_000 for n in range(1_000))
        monkeypatch.setattr(lead_tasks, "_clock", lambda: next(ticks))

        runs = _run_to_the_end(db_session, batch, finder)

        assert runs == 5
        lookups = finder.domain_lookups()
        assert sorted(lookups) == sorted(lead.company for lead in leads)
        assert len(lookups) == len(set(lookups))
        assert set(_statuses(db_session, leads)) == {LeadStatus.DROPPED}

    def test_a_batch_larger_than_one_chunk_hands_over(
            self, db_session, verified_strategy, path, monkeypatch):
        batch = _batch(db_session, verified_strategy)
        leads = _leads(db_session, verified_strategy, batch, 5)
        monkeypatch.setattr(lead_tasks, "FIND_CHUNK", 2)
        monkeypatch.setattr(lead_tasks, "_clock", lambda: 0.0)

        runs = _run_to_the_end(db_session, batch, Finder())

        assert runs == 3            # 2 + 2 + 1
        assert set(_statuses(db_session, leads)) == {LeadStatus.DROPPED}

    def test_a_small_batch_finishes_in_one_run(
            self, db_session, verified_strategy, path, monkeypatch):
        batch = _batch(db_session, verified_strategy)
        _leads(db_session, verified_strategy, batch, 3)
        monkeypatch.setattr(lead_tasks, "_clock", lambda: 0.0)

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder())

        assert counts["dropped"] == 3
        assert counts["domains"]["looked_up"] == 3

    def test_a_found_domain_is_searched_in_the_same_pass(
            self, db_session, verified_strategy, monkeypatch):
        """Legacy path: the lookup and the email search for one lead happen
        together, in that order."""
        system_settings.set(db_session, "waterfall_enrichment_enabled", False)
        batch = _batch(db_session, verified_strategy)
        _leads(db_session, verified_strategy, batch, 2)
        finder = Finder(domains={"Contractor 0 LLC": ("contractor0.com", "Contractor 0 LLC"),
                                 "Contractor 1 LLC": ("contractor1.com", "Contractor 1 LLC")})
        monkeypatch.setattr(lead_tasks, "_clock", lambda: 0.0)

        lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        kinds = [kind for kind, _ in finder.calls]
        assert kinds == ["domain", "email", "domain", "email"]


class TestTheTask:
    def test_the_task_replaces_itself_and_keeps_the_chain(
            self, db_session, verified_strategy, monkeypatch):
        batch = _batch(db_session, verified_strategy)

        def stage(impl, batch_id, task):
            raise lead_tasks.StageIncomplete(uuid.uuid4(), {})

        replaced = {}

        class Replaced(Exception):
            pass

        def replace(sig):
            replaced["task"] = sig.task
            replaced["kwargs"] = dict(sig.kwargs)
            return Replaced()

        monkeypatch.setattr(lead_tasks, "_run_stage", stage)
        monkeypatch.setattr(lead_tasks.find_missing_emails, "replace", replace)
        with pytest.raises(Replaced):
            lead_tasks.find_missing_emails.run(batch_id=str(batch.id))

        assert replaced["task"] == "leadpilot.leads.find_emails"
        assert replaced["kwargs"] == {"batch_id": str(batch.id)}
