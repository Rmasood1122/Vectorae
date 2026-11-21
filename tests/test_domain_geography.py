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

    def test_an_unknown_country_is_refused_not_assumed(self):
        """GAP-LV-04's row carried country=null. With no country there is no
        GDPR basis to record, so the domain is refused rather than guessed
        to be local."""
        ok, reason = dl.geography_allows(_lead(), "jandmelectrical.co.uk")
        assert (ok, reason) == (False, "geography_unknown")

    def test_an_unknown_country_is_refused_even_for_a_com(self):
        ok, reason = dl.geography_allows(_lead(), "jandmelectrical.com")
        assert (ok, reason) == (False, "geography_unknown")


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

    def test_an_unplaceable_lead_is_rejected_with_its_own_reason(
            self, db_session, verified_strategy):
        batch, lead = _batch_with(db_session, verified_strategy, raw={})
        finder = FakeFinder({"J & M Electrical Services LLC":
                             ("jandmelectrical.com", "J and M Electrical")})

        counts = dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert "company_domain" not in (lead.enrichment_json or {})
        assert lead.enrichment_json["domain_lookup"]["result"] == "geography_unknown"
        assert counts["rejected"] == 1

    def test_a_name_mismatch_still_reads_as_a_name_mismatch(
            self, db_session, verified_strategy):
        """The two refusals must stay tellable apart on the row."""
        batch, lead = _batch_with(db_session, verified_strategy, raw={"state": "tx"})
        finder = FakeFinder({"J & M Electrical Services LLC":
                             ("brightelectric.com", "Bright Electric")})

        dl.resolve_domains(db_session, batch, finder)

        db_session.refresh(lead)
        assert lead.enrichment_json["domain_lookup"]["result"] == "rejected"
