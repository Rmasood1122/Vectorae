"""A domain found by company name must be in the lead's own country.

Spec: docs/features/domain-geography.md.

GAP-LV-04, from a live row: a Dallas-county contractor was matched to
`jandmelectrical.co.uk` and an address was minted on it. The name matcher
said yes -- the distinctive words really are the same set -- because it
compares NAMES and nothing compared PLACES. The row also carried
`country: null`, so no geography check was possible even in principle.

Two halves, which is why they ship together:

1. `scripts/tdlr_to_vectorae.py` threw the state away while parsing the
   city: `city_of('HOUSTON TX 77002') -> 'Houston'`, and it emitted no state
   column at all. `business_dataset.normalise` infers `country = "US"` only
   from a recognised state code, so every converted row arrived with
   state=None AND country=None.
2. Nothing checked the domain's country against the lead's.

Fixing (2) alone would reject every converted row as
`geography_unknown` -- correct, and useless.

Offline and deterministic (R-G6): SQLite, a fake domain finder, no network.
"""

from __future__ import annotations

import csv
import io

import pytest

from app.db import models as m
from app.db.models import LeadStatus
from app.services import business_dataset as bd
from app.services import domain_lookup as dl

# --------------------------------------------------------------------------
# 1. The converter keeps the state
# --------------------------------------------------------------------------

HEADER = ["LICENSE TYPE", "LICENSE NUMBER", "BUSINESS COUNTY", "BUSINESS NAME",
          "BUSINESS CITY STATE ZIP", "BUSINESS PHONE NUMBER", "LICENSE EXPIRATION DATE",
          "OWNER NAME"]
ROW = ["A/C Contractor", "TACLA1", "HARRIS", "COOL AIR LLC", "HOUSTON TX 77002",
       "(713) 555-0101", "12312027", "SMITH, JOHN A"]


def _convert(tmp_path):
    from datetime import date

    from scripts import tdlr_to_vectorae as t

    source = tmp_path / "in.csv"
    with source.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADER)
        writer.writerow(ROW)
    handle_, reader = t._read(source)
    try:
        cols = t.find_columns(reader.fieldnames, {})
        leads, _ = t.convert(reader, cols, license_types=[], cities=[], counties=[],
                             active_only=False, today=date(2026, 11, 8), limit=None)
    finally:
        handle_.close()
    return leads


class TestTheConverterKeepsTheState:
    def test_it_emits_a_city_state_zip_column_the_importer_can_parse(self, tmp_path):
        """business_dataset parses state and zip out of this; the plain city
        column it also writes cannot carry them. Asserted through the real
        parser rather than on the exact string -- the script title-cases all
        of its output, and what matters is that the parse still works."""
        lead = _convert(tmp_path)[0]
        assert bd.split_city_state_zip(lead["city_state_zip"]) == ("Houston", "tx", "77002")

    def test_the_tidied_city_is_still_there(self, tmp_path):
        lead = _convert(tmp_path)[0]
        assert lead["city"] == "Houston"

    def test_the_column_is_in_the_output_header(self):
        from scripts import tdlr_to_vectorae as t

        assert "city_state_zip" in t.IMPORT_COLUMNS + t.EXTRA_COLUMNS

    def test_importing_the_converted_row_now_yields_a_state_and_country(self, tmp_path):
        """The end-to-end point: the converter's own output, imported, gives
        the geography that `country = "US"` is inferred from."""
        lead = _convert(tmp_path)[0]
        mapping = bd.map_columns(lead.keys())
        values = bd.normalise(lead, mapping)
        assert values["state"] == "tx"
        assert values["country"] == "US"


# --------------------------------------------------------------------------
# 2. The geography gate
# --------------------------------------------------------------------------


def _lead(country=None, state=None, **kw):
    raw = {}
    if country is not None:
        raw["country"] = country
    if state is not None:
        raw["state"] = state
    return m.Lead(company="J & M Electrical Services LLC",
                  enrichment_json={"raw": raw}, **kw)


class TestLeadCountry:
    @pytest.mark.parametrize("country,expected", [
        ("US", "us"), ("us", "us"), ("United States", "us"), ("USA", "us"),
        ("GB", "gb"), (None, None),
    ])
    def test_it_reads_the_country(self, country, expected):
        assert dl.lead_country(_lead(country=country)) == expected

    def test_a_us_state_code_implies_the_country(self):
        assert dl.lead_country(_lead(state="tx")) == "us"

    def test_an_unknown_state_does_not(self):
        assert dl.lead_country(_lead(state="zz")) is None

    def test_nothing_on_file_is_unknown(self):
        assert dl.lead_country(m.Lead(company="X")) is None


class TestGeographyAllows:
    def test_the_live_fault_is_refused(self):
        """A Dallas contractor must not be given a .co.uk domain."""
        ok, reason = dl.geography_allows(_lead(state="tx"), "jandmelectrical.co.uk")
        assert ok is False
        assert reason == "geography_mismatch"

    @pytest.mark.parametrize("domain", [
        "jandmelectrical.com", "coolair.net", "texadia.us", "acme.plumbing",
        "northhvac.org", "spark.services",
    ])
    def test_a_generic_or_us_suffix_is_allowed(self, domain):
        """New gTLDs matter here: contractors really do use .plumbing."""
        assert dl.geography_allows(_lead(state="tx"), domain) == (True, None)

    @pytest.mark.parametrize("domain", [
        "example.co.uk", "example.uk", "example.com.au", "example.de",
        "example.fr", "example.pk", "example.ca",
    ])
    def test_a_foreign_country_suffix_is_refused(self, domain):
        ok, reason = dl.geography_allows(_lead(state="tx"), domain)
        assert (ok, reason) == (False, "geography_mismatch")

    @pytest.mark.parametrize("domain", ["example.io", "example.ai", "example.co"])
    def test_a_ccTLD_used_generically_is_allowed(self, domain):
        """Rejecting .io or .co would refuse ordinary US businesses."""
        assert dl.geography_allows(_lead(state="tx"), domain) == (True, None)

    @pytest.mark.parametrize("country", ["GB", "UK"])
    def test_a_matching_foreign_country_is_allowed(self, country):
        """The rule is 'same country', not 'must be American'. GB is the ISO
        code and .uk is the TLD, so the two spellings must agree."""
        assert dl.geography_allows(_lead(country=country), "example.co.uk") == (True, None)

    def test_nothing_declared_anywhere_is_allowed(self):
        """REQUIREMENT CHANGED by founder decision 2026-11-21 ("work
        according to Strategy", trust it fully). This used to refuse with
        `geography_unknown`. It now allows, because a registry row's missing
        state would otherwise cost the lead outright -- and the basis
        actually used is recorded on the lead instead (see TestTheStage)."""
        assert dl.geography_allows(_lead(), "jandmelectrical.co.uk") == (True, None)

    def test_nothing_declared_anywhere_is_allowed_for_a_com_too(self):
        assert dl.geography_allows(_lead(), "jandmelectrical.com") == (True, None)

    def test_the_strategy_decides_when_the_lead_cannot(self):
        """The whole point of the change: a US-only strategy still refuses a
        .co.uk for a lead with no country of its own."""
        ok, reason = dl.geography_allows(_lead(), "example.co.uk", {"us"})
        assert (ok, reason) == (False, "geography_mismatch")
        assert dl.geography_allows(_lead(), "example.com", {"us"}) == (True, None)

    def test_a_multi_country_strategy_allows_each_of_them(self):
        assert dl.geography_allows(_lead(), "example.co.uk", {"us", "gb"}) == (True, None)
        assert dl.geography_allows(_lead(), "example.com", {"us", "gb"}) == (True, None)
        ok, reason = dl.geography_allows(_lead(), "example.de", {"us", "gb"})
        assert (ok, reason) == (False, "geography_mismatch")

    def test_the_lead_outranks_the_strategy(self):
        """A lead that knows where it is is not overridden by the ICP."""
        ok, reason = dl.geography_allows(_lead(state="tx"), "example.co.uk", {"gb"})
        assert (ok, reason) == (False, "geography_mismatch")


class TestStrategyCountries:
    """Reading countries out of free-text ICP locations."""

    @pytest.mark.parametrize("locations,expected", [
        (["Dallas TX"], {"us"}),
        (["Houston", "Dallas TX"], {"us"}),
        (["Texas"], {"us"}),
        (["New Mexico"], {"us"}),
        (["United Kingdom"], {"gb"}),
        (["GB"], {"gb"}),
        (["Dallas TX", "United Kingdom"], {"us", "gb"}),
        ([], set()),
        (None, set()),
        (["Mars"], set()),
        ([""], set()),
    ])
    def test_it_reads_what_a_person_typed(self, locations, expected):
        assert dl.strategy_countries({"locations": locations}) == expected

    def test_no_icp_at_all(self):
        assert dl.strategy_countries(None) == set()
        assert dl.strategy_countries({}) == set()


class TestGeographyBasis:
    """The audit trail: WHICH authority decided."""

    def test_the_lead_itself(self):
        assert dl.geography_basis(_lead(state="tx"), {"gb"}) == {
            "basis": "lead", "country": "us"}

    def test_the_strategy(self):
        assert dl.geography_basis(_lead(), {"us", "gb"}) == {
            "basis": "strategy", "countries": ["gb", "us"]}

    def test_nothing_which_is_the_case_that_must_be_auditable(self):
        """"none" means no geography was checked at all. That is the founder
        decision working as chosen, and it has to be visible on the row
        rather than inferred from an absence."""
        assert dl.geography_basis(_lead(), set()) == {"basis": "none", "country": None}


# --------------------------------------------------------------------------
# 3. The stage applies it, and says so on the lead
# --------------------------------------------------------------------------


class FakeFinder:
    """Only find_domain: resolve_domains needs nothing else."""

    def __init__(self, answers):
        self.answers = answers

    def find_domain(self, company):
        return self.answers.get(company, (None, None))


def _batch_with(db_session, strategy, *, raw):
    batch = m.LeadBatch(strategy_id=strategy.id, source_provider=bd.SOURCE,
                        requested_leads=1, stage=m.BatchStage.ENRICHING)
    db_session.add(batch)
    db_session.commit()
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source=bd.SOURCE,
                  external_id="G1", full_name="John A Smith",
                  company="J & M Electrical Services LLC",
                  status=LeadStatus.ENRICHED, enrichment_json={"raw": raw})
    db_session.add(lead)
    db_session.commit()
    return batch, lead


class TestTheStage:
    def test_a_foreign_domain_is_not_written_to_the_lead(self, db_session, verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, raw={"state": "tx"})
        finder = FakeFinder({"J & M Electrical Services LLC":
                             ("jandmelectrical.co.uk", "J and M Electrical")})

        counts = dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert "company_domain" not in (lead.enrichment_json or {})
        assert lead.enrichment_json["domain_lookup"]["result"] == "geography_mismatch"
        assert counts["rejected"] == 1
        assert counts["found"] == 0

    def test_a_local_domain_is_still_accepted(self, db_session, verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, raw={"state": "tx"})
        finder = FakeFinder({"J & M Electrical Services LLC":
                             ("jandmelectrical.com", "J and M Electrical")})

        counts = dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.enrichment_json["company_domain"] == "jandmelectrical.com"
        assert counts["found"] == 1

    def test_an_unplaceable_lead_is_now_accepted_and_the_basis_recorded(
            self, db_session, verified_strategy):
        """REQUIREMENT CHANGED (founder decision 2026-11-21): this used to be
        refused as `geography_unknown`. The strategy here declares no
        locations either, so nothing was checked -- which is exactly why
        `geography.basis == "none"` is written to the row."""
        batch, lead = _batch_with(db_session, verified_strategy, raw={})
        finder = FakeFinder({"J & M Electrical Services LLC":
                             ("jandmelectrical.com", "J and M Electrical")})

        counts = dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.enrichment_json["company_domain"] == "jandmelectrical.com"
        assert lead.enrichment_json["domain_lookup"]["geography"] == {
            "basis": "none", "country": None}
        assert counts["found"] == 1

    def test_the_batch_icp_refuses_a_foreign_domain_for_an_unplaceable_lead(
            self, db_session, verified_strategy):
        """"Work according to Strategy": the lead has no country, the batch's
        own ICP says Texas, so a .co.uk is still refused."""
        batch, lead = _batch_with(db_session, verified_strategy, raw={})
        batch.icp_criteria_json = {"locations": ["Dallas TX"]}
        db_session.commit()
        finder = FakeFinder({"J & M Electrical Services LLC":
                             ("jandmelectrical.co.uk", "J and M Electrical")})

        counts = dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert "company_domain" not in (lead.enrichment_json or {})
        assert lead.enrichment_json["domain_lookup"]["result"] == "geography_mismatch"
        assert lead.enrichment_json["domain_lookup"]["geography"]["basis"] == "strategy"
        assert counts["rejected"] == 1

    def test_the_batch_icp_accepts_a_local_domain_for_an_unplaceable_lead(
            self, db_session, verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, raw={})
        batch.icp_criteria_json = {"locations": ["Dallas TX"]}
        db_session.commit()
        finder = FakeFinder({"J & M Electrical Services LLC":
                             ("jandmelectrical.com", "J and M Electrical")})

        counts = dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.enrichment_json["company_domain"] == "jandmelectrical.com"
        assert lead.enrichment_json["domain_lookup"]["geography"] == {
            "basis": "strategy", "countries": ["us"]}
        assert counts["found"] == 1

    def test_a_name_mismatch_still_reads_as_a_name_mismatch(
            self, db_session, verified_strategy):
        """The two refusals must stay tellable apart on the row."""
        batch, lead = _batch_with(db_session, verified_strategy, raw={"state": "tx"})
        finder = FakeFinder({"J & M Electrical Services LLC":
                             ("brightelectric.com", "Bright Electric")})

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.enrichment_json["domain_lookup"]["result"] == "rejected"
