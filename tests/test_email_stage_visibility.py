"""A lead dropped for want of an email must say WHY it was dropped.

Spec: docs/features/email-stage-visibility.md.

GAP-LV-01: 451 of 542 leads (83%) on the one active strategy were dropped
`no_email_found`, and nothing anywhere said what had actually happened.
Three very different events all wrote that one string, and one of them did
not even make a provider call:

  no domain was ever found          -> find_email is never called
  a domain, but no name to search   -> Hunter returns None without a call
                                       (app/integrations/hunter.py: `if not
                                       full_name or not domain: return None`)
  a real search that found nothing  -> the only case the string described

On top of that, `domain_lookup.resolve_domains` returns a counts dict with
an `errors` tally in it and the caller THREW IT AWAY
(`app/workers/lead_tasks.py` find_missing_emails_impl), so a provider outage
during the domain lookup and a clean run of negatives were identical from
outside -- the same silent-failure shape #280 fixed for scoring.

This is observability only: no lead's fate changes, every existing counts
key keeps its meaning, and no provider error is newly swallowed.

Offline and deterministic (R-G6): SQLite, fakes, no network, no clock.
"""

from __future__ import annotations

import logging

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.services import business_dataset as bd
from app.workers import lead_tasks

LOGGER = "app.workers.lead_tasks"


class Finder:
    """A verifier that answers only what this stage asks of it."""

    def __init__(self, domains=None, emails=None, domain_error=False):
        self.domains = domains or {}
        self.emails = emails or {}
        self.domain_error = domain_error
        self.find_email_calls = []

    def find_domain(self, company):
        if self.domain_error:
            raise RuntimeError("provider down")
        return self.domains.get(company, (None, None))

    def find_email(self, full_name, domain):
        self.find_email_calls.append((full_name, domain))
        if not full_name or not domain:
            return None           # the real Hunter guard
        return self.emails.get((full_name, domain))


def _batch(db_session, strategy):
    batch = m.LeadBatch(strategy_id=strategy.id, source_provider=bd.SOURCE,
                        requested_leads=5, stage=m.BatchStage.ENRICHING,
                        verifier_provider="fakeverifier")
    db_session.add(batch)
    db_session.commit()
    return batch


def _lead(db_session, strategy, batch, *, ext, full_name="John A Smith",
          domain=None, state="tx"):
    enrichment = {"raw": {"state": state}}
    if domain:
        enrichment["company_domain"] = domain
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source=bd.SOURCE,
                  external_id=ext, full_name=full_name, company="Cool Air Services LLC",
                  status=LeadStatus.ENRICHED, enrichment_json=enrichment)
    db_session.add(lead)
    db_session.commit()
    return lead


def _reason(db_session, lead):
    db_session.refresh(lead)
    return (lead.enrichment_json or {}).get("dropped_reason")


# --------------------------------------------------------------------------
# 1. The three drops are told apart on the lead
# --------------------------------------------------------------------------


class TestTheDropReason:
    @pytest.fixture(autouse=True)
    def _disable_waterfall(self, db_session):
        """Email stage visibility tests are testing the legacy domain lookup, not waterfall."""
        from app.services import system_settings
        system_settings.set(db_session, "waterfall_enrichment_enabled", False)

    def test_no_domain_says_no_domain(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        lead = _lead(db_session, verified_strategy, batch, ext="V1")
        finder = Finder()

        lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        assert _reason(db_session, lead) == "no_domain"
        assert finder.find_email_calls == []        # nothing was ever asked

    def test_a_domain_with_no_name_says_no_person_name(
            self, db_session, verified_strategy):
        """The silent case: Hunter returns None without a call, so this drop
        used to be indistinguishable from a real search that found nothing."""
        batch = _batch(db_session, verified_strategy)
        lead = _lead(db_session, verified_strategy, batch, ext="V2",
                     full_name=None, domain="coolair.com")

        lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder())

        assert _reason(db_session, lead) == "no_person_name"

    def test_a_real_search_that_finds_nothing_still_says_no_email_found(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        lead = _lead(db_session, verified_strategy, batch, ext="V3",
                     domain="coolair.com")
        finder = Finder()

        lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        assert _reason(db_session, lead) == "no_email_found"
        assert finder.find_email_calls == [("John A Smith", "coolair.com")]

    def test_a_found_email_is_unaffected(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        lead = _lead(db_session, verified_strategy, batch, ext="V4",
                     domain="coolair.com")
        finder = Finder(emails={("John A Smith", "coolair.com"): "j@coolair.com"})

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        db_session.refresh(lead)
        assert lead.status is LeadStatus.EMAIL_FOUND
        assert counts["found"] == 1


# --------------------------------------------------------------------------
# 2. The counts the stage returns
# --------------------------------------------------------------------------


class TestTheReturnedCounts:
    @pytest.fixture(autouse=True)
    def _disable_waterfall(self, db_session):
        """Email stage visibility tests are testing the legacy domain lookup, not waterfall."""
        from app.services import system_settings
        system_settings.set(db_session, "waterfall_enrichment_enabled", False)

    def test_the_original_keys_are_unchanged(self, db_session, verified_strategy):
        """Callers and existing tests read found / already_had / dropped."""
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="C1")

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder())

        assert counts["found"] == 0
        assert counts["already_had"] == 0
        assert counts["dropped"] == 1

    def test_the_drops_are_broken_down_by_reason(self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="C2")
        _lead(db_session, verified_strategy, batch, ext="C3", full_name=None,
              domain="coolair.com")
        _lead(db_session, verified_strategy, batch, ext="C4", domain="coolair.com")

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder())

        assert counts["dropped_by_reason"] == {
            "no_domain": 1, "no_person_name": 1, "no_email_found": 1}
        assert sum(counts["dropped_by_reason"].values()) == counts["dropped"]

    def test_the_domain_lookup_counts_are_no_longer_discarded(
            self, db_session, verified_strategy):
        """resolve_domains returns them; the caller used to throw them away."""
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="C5")
        finder = Finder(domains={"Cool Air Services LLC": ("coolair.com", "Cool Air Inc.")})

        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        assert counts["domains"]["looked_up"] == 1
        assert counts["domains"]["found"] == 1

    def test_a_domain_provider_error_is_counted_not_hidden(
            self, db_session, verified_strategy):
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="C6")

        counts = lead_tasks.find_missing_emails_impl(
            db_session, batch.id, Finder(domain_error=True))

        assert counts["domains"]["errors"] == 1


# --------------------------------------------------------------------------
# 3. The logs -- the only channel an operator actually sees
# --------------------------------------------------------------------------


class TestTheLogs:
    @pytest.fixture(autouse=True)
    def _disable_waterfall(self, db_session):
        """Email stage visibility tests are testing the legacy domain lookup, not waterfall."""
        from app.services import system_settings
        system_settings.set(db_session, "waterfall_enrichment_enabled", False)

    def test_a_clean_run_logs_at_info(self, db_session, verified_strategy, caplog):
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="L1", domain="coolair.com")
        finder = Finder(emails={("John A Smith", "coolair.com"): "j@coolair.com"})

        with caplog.at_level(logging.INFO, logger=LOGGER):
            lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        assert [r for r in caplog.records if r.levelno == logging.INFO]
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_every_lead_dropped_is_a_warning(
            self, db_session, verified_strategy, caplog):
        """83% of a batch dropping is the signal that was missing. A batch
        where NOTHING got an email is never normal."""
        batch = _batch(db_session, verified_strategy)
        for ext in ("L2", "L3", "L4"):
            _lead(db_session, verified_strategy, batch, ext=ext)

        with caplog.at_level(logging.INFO, logger=LOGGER):
            lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder())

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings, "a batch that found no email at all logged nothing"
        assert "no_domain" in warnings[0].getMessage()

    def test_a_domain_provider_error_is_logged_at_error(
            self, db_session, verified_strategy, caplog):
        """A provider fault must not read like a clean negative (GAP-LV-01)."""
        batch = _batch(db_session, verified_strategy)
        _lead(db_session, verified_strategy, batch, ext="L5")

        with caplog.at_level(logging.INFO, logger=LOGGER):
            lead_tasks.find_missing_emails_impl(
                db_session, batch.id, Finder(domain_error=True))

        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert errors, "a domain-lookup outage was invisible above WARNING"

    def test_an_empty_batch_is_not_reported_as_a_failure(
            self, db_session, verified_strategy, caplog):
        """#280's lesson: nothing to do must not look like a fault."""
        batch = _batch(db_session, verified_strategy)

        with caplog.at_level(logging.INFO, logger=LOGGER):
            counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, Finder())

        assert counts["dropped"] == 0
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# --------------------------------------------------------------------------
# 4. No provider error is newly swallowed
# --------------------------------------------------------------------------


class TestErrorsStillPropagate:
    def test_a_find_email_outage_still_fails_the_stage(
            self, db_session, verified_strategy):
        """Deliberately NOT caught per lead: catching it would DROP every
        lead in the batch on an outage, and dropped is where leads go to
        die. Failing the stage keeps the batch resumable."""
        batch = _batch(db_session, verified_strategy)
        lead = _lead(db_session, verified_strategy, batch, ext="E1",
                     domain="coolair.com")

        class Exploding(Finder):
            def find_email(self, full_name, domain):
                raise RuntimeError("hunter down")

        with pytest.raises(RuntimeError):
            lead_tasks.find_missing_emails_impl(db_session, batch.id, Exploding())

        db_session.rollback()
        db_session.refresh(lead)
        assert lead.status is LeadStatus.ENRICHED   # not dropped


class TestWhyThereWasNoDomain:
    """"No domain" has several different operational causes. Collapsing them
    into one string is what made GAP-LV-01 undiagnosable.

    Driven through the REAL domain lookup, not a pre-seeded verdict: the
    stage runs resolve_domains first and overwrites any record already on
    the lead, so a seeded one proves nothing (it fooled an earlier draft of
    this test).
    """

    @pytest.fixture(autouse=True)
    def _disable_waterfall(self, db_session):
        """Email stage visibility tests are testing the legacy domain lookup, not waterfall."""
        from app.services import system_settings
        system_settings.set(db_session, "waterfall_enrichment_enabled", False)

    COMPANY = "Cool Air Services LLC"

    def _run(self, db_session, strategy, finder, *, state="tx", company=COMPANY):
        batch = _batch(db_session, strategy)
        lead = _lead(db_session, strategy, batch, ext="W1", state=state)
        lead.company = company
        db_session.commit()
        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)
        return lead, counts

    def test_a_dead_provider_key_says_so(self, db_session, verified_strategy):
        """The GAP-LV-01 case: a provider fault must not read as a clean
        negative on the LEAD, not just in the batch log."""
        lead, counts = self._run(db_session, verified_strategy,
                                 Finder(domain_error=True))

        assert _reason(db_session, lead) == "domain_lookup_error"
        assert counts["dropped_by_reason"] == {"domain_lookup_error": 1}

    def test_an_unplaceable_lead_is_no_longer_refused_on_geography(
            self, db_session, verified_strategy):
        """REQUIREMENT CHANGED by founder decision 2026-11-21 ("work
        according to Strategy", trust it fully): a lead with no country, on a
        strategy that declares no locations, is now GIVEN the domain. So it
        is not dropped on geography at all -- the domain is accepted, the
        email finder runs, and this fake finder has no address for it, which
        is an honest `no_email_found`.

        `geography_mismatch` still has its own reason: see the sibling test
        below, which is the case that still refuses."""
        lead, _ = self._run(
            db_session, verified_strategy,
            Finder(domains={self.COMPANY: ("coolair.com", "Cool Air Inc.")}),
            state=None)

        db_session.refresh(lead)
        assert lead.enrichment_json["company_domain"] == "coolair.com"
        assert _reason(db_session, lead) == "no_email_found"

    def test_a_strategy_declared_country_still_refuses_a_foreign_domain(
            self, db_session, verified_strategy):
        """The authority order in one test: the lead cannot place itself, the
        batch ICP can, and the refusal still names itself on the lead."""
        batch = _batch(db_session, verified_strategy)
        batch.icp_criteria_json = {"locations": ["Dallas TX"]}
        db_session.commit()
        lead = _lead(db_session, verified_strategy, batch, ext="W8", state=None)
        lead.company = self.COMPANY
        db_session.commit()
        finder = Finder(domains={self.COMPANY: ("coolair.co.uk", "Cool Air Inc.")})

        lead_tasks.find_missing_emails_impl(db_session, batch.id, finder)

        assert _reason(db_session, lead) == "geography_mismatch"

    def test_a_foreign_domain_says_geography_mismatch(
            self, db_session, verified_strategy):
        lead, _ = self._run(
            db_session, verified_strategy,
            Finder(domains={self.COMPANY: ("coolair.co.uk", "Cool Air Inc.")}))

        assert _reason(db_session, lead) == "geography_mismatch"

    def test_another_company_says_domain_rejected(
            self, db_session, verified_strategy):
        lead, _ = self._run(
            db_session, verified_strategy,
            Finder(domains={self.COMPANY: ("brightelectric.com", "Bright Electric")}))

        assert _reason(db_session, lead) == "domain_rejected"

    def test_the_provider_simply_knowing_nothing_says_no_domain(
            self, db_session, verified_strategy):
        lead, _ = self._run(db_session, verified_strategy, Finder())

        assert _reason(db_session, lead) == "no_domain"

    def test_a_lead_the_lookup_never_touched_says_no_domain(
            self, db_session, verified_strategy):
        """No company name, so resolve_domains skips it and writes nothing."""
        lead, _ = self._run(db_session, verified_strategy, Finder(), company=None)

        assert _reason(db_session, lead) == "no_domain"


class TestTheReasonMapping:
    """_no_domain_reason as a unit, including the shapes a stored record can
    take when it was written by an older version or by hand."""

    @pytest.mark.parametrize("record,expected", [
        ({"result": "error"}, "domain_lookup_error"),
        ({"result": "geography_unknown"}, "geography_unknown"),
        ({"result": "geography_mismatch"}, "geography_mismatch"),
        ({"result": "rejected"}, "domain_rejected"),
        ({"result": "not_found"}, "no_domain"),
        ({"result": "something_new"}, "no_domain"),
        ({}, "no_domain"),
        (None, "no_domain"),
        ("not a dict", "no_domain"),
    ])
    def test_it_maps_or_falls_back(self, record, expected):
        enrichment = {} if record is None else {"domain_lookup": record}
        lead = m.Lead(full_name="X", enrichment_json=enrichment)
        assert lead_tasks._no_domain_reason(lead) == expected

    def test_no_enrichment_at_all_is_tolerated(self):
        assert lead_tasks._no_domain_reason(m.Lead(full_name="X")) == "no_domain"
