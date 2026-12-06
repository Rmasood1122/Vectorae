"""Email lookup for shared-dataset leads (app/services/domain_lookup.py).

A registry record has a business name but no website, so the chain could not
search for an email and dropped it as no_email_found. The email stage now
looks the company's domain up by name first, accepts it only when the matched
organisation is the same business, and then runs the UNCHANGED email search,
suppression and exclusion checks. Offline: the provider is a fake.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import business_dataset as bd
from app.services import domain_lookup as dl
from app.workers import lead_tasks
from tests.conftest import FakeVerifier

ROWS = [
    {"license_type": "A/C Contractor", "license_number": "AC1", "name": "SMITH, JOHN A",
     "business_name": "Cool Air Services LLC",
     "business_address_city_state_zip": "AUSTIN TX 78701"},
]


class DomainVerifier(FakeVerifier):
    def __init__(self, answers: dict | None = None, error: Exception | None = None):
        super().__init__()
        self.answers = answers or {}
        self.error = error
        self.domain_calls: list[str] = []

    def find_domain(self, company):
        self.domain_calls.append(company)
        if self.error:
            raise self.error
        return self.answers.get(company, (None, None))


def _dataset_lead(db, strategy, rows=ROWS):
    dataset = m.BusinessDataset(name="TDLR", source_url="https://data.texas.gov/x.json")
    db.add(dataset)
    db.commit()
    bd.import_rows(db, dataset, iter(rows))
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=10,
                        icp_criteria_json={"industries": ["a/c"]}, source_provider="dataset",
                        verifier_provider="fakeverifier")
    db.add(batch)
    db.commit()
    lead_tasks.source_leads_impl(db, batch.id)
    lead_tasks.enrich_leads_impl(db, batch.id)
    return batch, db.execute(select(m.Lead).where(m.Lead.batch_id == batch.id)).scalar_one()


class TestMatching:
    @pytest.mark.parametrize("business,org,domain,ok", [
        ("Cool Air Services LLC", "Cool Air Inc.", "x.com", True),
        ("Cool Air Services LLC", None, "coolair.com", True),
        ("Cool Air Services LLC", None, "coolairservices.com", True),
        ("Texas Electric", "Bright Electric", "brightelectric.com", False),
        ("Texas Electric", None, "electric.com", False),
        ("Cool Air Services LLC", "Cool Air Plumbing", "coolairplumbing.com", False),
        ("LLC", "LLC", "llc.com", False),
        (None, "Acme", "acme.com", False),
    ])
    def test_names_match(self, business, org, domain, ok):
        assert dl.names_match(business, org, domain) is ok

    @pytest.mark.parametrize("raw,expected", [
        ("SMITH, JOHN A", "John A Smith"), ("jane doe", "Jane Doe"),
        ("LEE-HO, ANNA", "Anna Lee-Ho"), ("McDonald, Ray", "Ray McDonald"),
        ("  ", None), (None, None),
    ])
    def test_person_name(self, raw, expected):
        assert dl.person_name(raw) == expected


class TestEmailStage:
    @pytest.fixture(autouse=True)
    def _disable_waterfall(self, db_session):
        """Domain lookup tests are testing the legacy email finding, not waterfall."""
        from app.services import system_settings
        system_settings.set(db_session, "waterfall_enrichment_enabled", False)

    def test_a_found_domain_lets_the_email_be_found(self, db_session, verified_strategy):
        batch, lead = _dataset_lead(db_session, verified_strategy)
        assert lead.full_name == "John A Smith"  # registry "SMITH, JOHN A"
        verifier = DomainVerifier({"Cool Air Services LLC": ("coolair.com", "Cool Air Inc.")})
        counts = lead_tasks.find_missing_emails_impl(db_session, batch.id, verifier)
        assert counts["found"] == 1
        db_session.refresh(lead)
        assert lead.status is m.LeadStatus.EMAIL_FOUND
        assert lead.email == "john.a.smith@coolair.com"
        assert lead.enrichment_json["company_domain"] == "coolair.com"
        assert lead.enrichment_json["domain_lookup"]["result"] == "accepted"
        assert lead.provenance_json["company_domain"]["source"] == "inferred"
        assert verifier.domain_calls == ["Cool Air Services LLC"]

    def test_a_different_company_is_not_used(self, db_session, verified_strategy):
        batch, lead = _dataset_lead(db_session, verified_strategy)
        verifier = DomainVerifier({"Cool Air Services LLC": ("coolairplumbing.com",
                                                             "Cool Air Plumbing")})
        lead_tasks.find_missing_emails_impl(db_session, batch.id, verifier)
        db_session.refresh(lead)
        assert lead.status is m.LeadStatus.DROPPED and lead.email is None
        # GAP-LV-01: the drop reason now names WHY there was no domain
        # instead of the catch-all "no_email_found".
        assert lead.enrichment_json["dropped_reason"] == "domain_rejected"
        assert lead.enrichment_json["domain_lookup"]["result"] == "rejected"
        assert "company_domain" not in lead.enrichment_json or \
            lead.enrichment_json["company_domain"] is None
        assert verifier.find_calls == 0

    def test_a_suppressed_address_found_this_way_is_dropped(self, db_session,
                                                            verified_strategy):
        db_session.add(m.SuppressionEntry(email="john.a.smith@coolair.com",
                                          reason="unsubscribed"))
        db_session.commit()
        batch, lead = _dataset_lead(db_session, verified_strategy)
        verifier = DomainVerifier({"Cool Air Services LLC": ("coolair.com", "Cool Air")})
        lead_tasks.find_missing_emails_impl(db_session, batch.id, verifier)
        db_session.refresh(lead)
        assert lead.status is m.LeadStatus.DROPPED and lead.email is None
        assert lead.enrichment_json["dropped_reason"] == "suppressed"

    def test_a_provider_error_drops_only_that_lead(self, db_session, verified_strategy):
        batch, lead = _dataset_lead(db_session, verified_strategy)
        verifier = DomainVerifier(error=ConnectionError("hunter down"))
        lead_tasks.find_missing_emails_impl(db_session, batch.id, verifier)
        db_session.refresh(lead)
        assert lead.status is m.LeadStatus.DROPPED
        # GAP-LV-01's core complaint: a provider fault must not be recorded
        # as a clean negative. It now says so on the lead itself.
        assert lead.enrichment_json["dropped_reason"] == "domain_lookup_error"
        assert lead.enrichment_json["domain_lookup"]["result"] == "error"

    def test_switched_off_means_no_lookup(self, db_session, verified_strategy, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "dataset_domain_lookup", False)
        batch, _ = _dataset_lead(db_session, verified_strategy)
        verifier = DomainVerifier({"Cool Air Services LLC": ("coolair.com", "Cool Air")})
        lead_tasks.find_missing_emails_impl(db_session, batch.id, verifier)
        assert verifier.domain_calls == []

    def test_a_verifier_without_domain_lookup_is_fine(self, db_session, verified_strategy):
        batch, lead = _dataset_lead(db_session, verified_strategy)
        lead_tasks.find_missing_emails_impl(db_session, batch.id, FakeVerifier())
        db_session.refresh(lead)
        # No find_domain on the verifier, so no lookup ran and no verdict was
        # written: "no_domain" is the honest reason (GAP-LV-01).
        assert lead.enrichment_json["dropped_reason"] == "no_domain"

    def test_provider_leads_are_never_looked_up(self, db_session, lead_batch, fake_source):
        from tests.conftest import make_raw

        fake_source.feed = [make_raw(1)]  # no email, no domain: like a registry row
        assert lead_tasks.source_leads_impl(db_session, lead_batch.id, fake_source)["added"] == 1
        lead_tasks.enrich_leads_impl(db_session, lead_batch.id, fake_source)
        lead = db_session.execute(select(m.Lead).where(
            m.Lead.batch_id == lead_batch.id)).scalar_one()
        assert lead.status is m.LeadStatus.ENRICHED and lead.email is None
        verifier = DomainVerifier({"Acme 1": ("acme1.com", "Acme 1")})
        lead_tasks.find_missing_emails_impl(db_session, lead_batch.id, verifier)
        assert verifier.domain_calls == []  # only "dataset" leads are looked up

    def test_the_waterfall_path_gets_the_domain_too(self, db_session, verified_strategy,
                                                    monkeypatch):
        from app.services import waterfall_enrichment

        # GAP-LV-19 moved the lookup from "the whole batch, before the chain" to
        # "this lead, immediately before its own chain", so the requirement is
        # read where it matters: the lead has its domain when the chain runs.
        seen = {}
        monkeypatch.setattr(waterfall_enrichment, "enabled", lambda session: True)

        def chain(db, lead, verifier, ctx, steps, **_):
            seen["domain"] = (lead.enrichment_json or {}).get("company_domain")
            return waterfall_enrichment.ChainResult(verdict=waterfall_enrichment.NOT_FOUND)

        monkeypatch.setattr(waterfall_enrichment, "run_for_lead", chain)
        batch, _ = _dataset_lead(db_session, verified_strategy)
        verifier = DomainVerifier({"Cool Air Services LLC": ("coolair.com", "Cool Air")})
        lead_tasks.find_missing_emails_impl(db_session, batch.id, verifier)
        assert seen["domain"] == "coolair.com"


class TestHunterAdapter:
    def test_find_domain_reads_domain_search(self, monkeypatch):
        from app.integrations.hunter import HunterAdapter

        hunter = HunterAdapter(api_key="k")
        calls = []
        monkeypatch.setattr(hunter, "_get", lambda endpoint, params: calls.append(
            (endpoint, params)) or {"data": {"domain": "CoolAir.com",
                                             "organization": "Cool Air"}})
        # REQUIREMENT CHANGED (2026-12-06): find_domain now also returns the
        # people the same response carried, and asks for ten of them instead
        # of one. The credit is per RESOLVING DOMAIN whatever `limit` is
        # (measured; see app/integrations/hunter.py find_domain), and a lead
        # needs a non-empty title to reach an automatic VERIFIED (GAP-LV-16).
        # The first two fields keep their positions, so this assertion is
        # widened to the third rather than changed.
        # Filter and attribution rules: tests/test_hunter_people_candidates.py.
        assert hunter.find_domain(" Cool Air Services LLC ") == (
            "coolair.com", "Cool Air", ())
        assert calls == [("/domain-search", {"company": "Cool Air Services LLC",
                                             "limit": dl.PEOPLE_LIMIT})]
        assert dl.PEOPLE_LIMIT == 10
        assert hunter.find_domain("") == (None, None, ())
