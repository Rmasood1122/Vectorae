"""The open-data lead-source catalogue: app/services/lead_source_catalog.py.

Offline and deterministic (R-G6): no endpoint is called. What is asserted here
is the part a wrong entry breaks silently -- a mapping the importer would
refuse, a percentage over 100, a key that two entries share, a personal phone
column slipping into a mapping -- plus the two behaviours the catalogue adds
of its own, `provenance` and `dedupe_key`.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.services import business_dataset as bd
from app.services import lead_source_catalog as catalog


class TestTheCatalogueItself:
    def test_there_are_at_least_twenty_sources(self):
        assert len(catalog.SOURCES) >= 20

    def test_every_key_is_unique(self):
        keys = [source.key for source in catalog.SOURCES]
        assert len(keys) == len(set(keys))
        assert catalog.keys() == tuple(keys)

    def test_every_key_is_a_slug(self):
        for source in catalog.SOURCES:
            assert source.key.replace("_", "").isalnum(), source.key
            assert source.key.islower(), source.key

    def test_by_key_round_trips_and_names_the_options_when_it_cannot(self):
        for source in catalog.SOURCES:
            assert catalog.by_key(source.key) is source
        with pytest.raises(catalog.UnknownSource) as caught:
            catalog.by_key("no_such_source")
        # The message has to list the real keys: it is what an operator who
        # mistyped reads, and there is no other index of them.
        assert "wa_lni_contractors" in str(caught.value)

    def test_every_entry_states_a_licence_and_a_commercial_use_position(self):
        for source in catalog.SOURCES:
            assert source.licence.strip(), source.key
            assert source.commercial_use.strip(), source.key

    def test_every_entry_was_measured_against_a_live_endpoint(self):
        for source in catalog.SOURCES:
            assert source.measured_rows > 0, source.key
            assert source.measured_on, source.key
            assert source.measured_fill, source.key

    def test_no_measured_fill_exceeds_the_measured_row_count(self):
        """A fill measured over a wider slice than `measured_rows` reads as
        over 100% filled, which is how the Connecticut entry was first wrong:
        its row count was the active slice and its fill was the whole table."""
        for source in catalog.SOURCES:
            for field, got in source.measured_fill.items():
                assert got <= source.measured_rows, f"{source.key}.{field}"
                percent = source.fill_percent(field)
                assert percent is not None and percent <= 100, f"{source.key}.{field}"

    def test_fill_percent_is_none_for_a_field_that_was_not_measured(self):
        source = catalog.by_key("wa_lni_contractors")
        assert source.fill_percent("email") is None

    def test_fill_percent_does_not_round_an_incomplete_column_up_to_a_hundred(self):
        # 161,677 of 161,749 is 99.96%, not 100%.
        assert catalog.by_key("wa_lni_contractors").fill_percent("phone") == 99.96

    def test_every_measured_field_is_a_field_the_entry_maps(self):
        for source in catalog.SOURCES:
            for measured_field in source.measured_fill:
                assert measured_field in source.columns, f"{source.key}.{measured_field}"


class TestTheMappingsTheImporterWillBeGiven:
    def test_every_mapped_field_is_one_business_records_has(self):
        for source in catalog.SOURCES:
            for mapped_field in source.columns:
                assert mapped_field in bd.FIELDS, f"{source.key}: {mapped_field}"

    def test_every_entry_maps_a_name_to_call_the_lead_by(self):
        """`business_dataset.normalise` drops a row with neither name, so an
        entry that maps neither would import nothing at all."""
        for source in catalog.SOURCES:
            assert "business_name" in source.columns or "contact_name" in source.columns, \
                source.key

    def test_no_entry_maps_an_owner_or_personal_phone_column(self):
        """The founder decision of 2026-12-06: only a business phone may be
        imported. `map_columns` refuses one, so such an entry would fail at
        import time -- it is caught here instead."""
        for source in catalog.SOURCES:
            column = source.columns.get("phone")
            if column:
                assert not bd.is_personal_phone_column(column), f"{source.key}: {column}"

    def test_no_entry_maps_two_fields_to_one_column(self):
        for source in catalog.SOURCES:
            columns = list(source.columns.values())
            assert len(columns) == len(set(columns)), source.key

    def test_map_columns_accepts_every_entrys_mapping_as_an_override(self):
        """The mapping is handed to `import_rows(..., override=...)`, which
        passes it through `map_columns`. A mapping that function refuses would
        fail only on a real import."""
        for source in catalog.SOURCES:
            mapping = bd.map_columns(source.columns.values(), dict(source.columns))
            for mapped_field, column in source.columns.items():
                assert mapping[mapped_field] == column, source.key

    def test_a_row_shaped_like_the_source_normalises(self):
        """One made-up row per entry, built from the entry's own columns, comes
        out with the name, and with the phone in E.164 where a phone is mapped."""
        for source in catalog.SOURCES:
            row = {column: "Example Value" for column in source.columns.values()}
            if "phone" in source.columns:
                row[source.columns["phone"]] = "(512) 555-0101"
            if "state" in source.columns:
                row[source.columns["state"]] = "TX"
            if "city_state_zip" in source.columns:
                row[source.columns["city_state_zip"]] = "Austin TX 78701"
            if "email" in source.columns:
                row[source.columns["email"]] = "info@example.com"
            if "domain" in source.columns:
                row[source.columns["domain"]] = "https://example.com"
            values = bd.normalise(row, dict(source.columns))
            assert values is not None, source.key
            assert values["business_name"] or values["contact_name"], source.key
            if "phone" in source.columns and ("state" in source.columns
                                              or "city_state_zip" in source.columns):
                assert values["phone"] == "+15125550101", source.key


class TestTheUrlAndTheDatasetName:
    def test_the_url_is_the_soda_resource_endpoint(self):
        source = catalog.by_key("wa_lni_contractors")
        assert source.url == "https://data.wa.gov/resource/m8qx-ubtq.json"

    def test_every_url_passes_the_importers_own_ssrf_shape_check(self):
        for source in catalog.SOURCES:
            assert bd.validate_source_url(source.query_url)

    def test_a_where_filter_reaches_the_url(self):
        source = catalog.by_key("ct_business_registry_active")
        assert source.where == "status='Active'"
        assert "%24where=status%3D%27Active%27" in source.query_url

    def test_a_where_filter_survives_paging(self):
        """`socrata_page_url` adds $limit/$offset/$order; a filter it dropped
        would silently import the 861,610 inactive Connecticut rows too."""
        source = catalog.by_key("ct_business_registry_active")
        page = bd.socrata_page_url(source.query_url, 2000, 4000)
        assert "status%3D%27Active%27" in page
        assert "%24limit=2000" in page and "%24offset=4000" in page

    def test_a_source_with_no_filter_has_a_bare_url(self):
        source = catalog.by_key("wa_lni_contractors")
        assert source.query_url == source.url

    def test_the_dataset_name_carries_the_key_so_a_reimport_upserts(self):
        source = catalog.by_key("wa_lni_contractors")
        assert source.dataset_name.endswith("[wa_lni_contractors]")

    def test_no_two_entries_share_a_dataset_name(self):
        names = [source.dataset_name for source in catalog.SOURCES]
        assert len(names) == len(set(names))


class TestProvenance:
    def test_it_names_the_source_the_licence_and_the_endpoint(self):
        got = catalog.provenance(catalog.by_key("wa_lni_contractors"))
        assert got["vectorae_source_key"] == "wa_lni_contractors"
        assert "Public Domain Dedication" in got["vectorae_source_licence"]
        assert got["vectorae_source_url"].endswith("m8qx-ubtq.json")
        assert got["vectorae_source_attribution"] == \
            "Washington State Department of Labor & Industries"

    def test_a_share_alike_source_says_so_on_every_row(self):
        """ODbL's obligation travels with the data, so it has to be on the row
        and not only on the dataset."""
        assert catalog.provenance(
            catalog.by_key("wa_dol_trade_licences"))["vectorae_source_share_alike"] == "yes"
        assert "vectorae_source_share_alike" not in catalog.provenance(
            catalog.by_key("wa_lni_contractors"))

    def test_provenance_reaches_raw_json_and_is_not_read_as_a_column(self):
        """It is added to the row as if it were a source column, so it must
        survive `normalise` into raw_json without becoming a mapped field."""
        source = catalog.by_key("wa_lni_contractors")
        row = {column: "x" for column in source.columns.values()}
        row.update(catalog.provenance(source))
        values = bd.normalise(row, dict(source.columns))
        assert values["raw_json"]["vectorae_source_key"] == "wa_lni_contractors"
        assert values["business_name"] == "x"

    def test_no_provenance_key_collides_with_a_real_source_column(self):
        for source in catalog.SOURCES:
            assert not set(catalog.provenance(source)) & set(source.columns.values()), \
                source.key

    def test_no_provenance_key_is_dropped_as_a_personal_phone_column(self):
        for source in catalog.SOURCES:
            for key in catalog.provenance(source):
                assert not bd.is_personal_phone_column(key), key


class TestDedupeKey:
    @pytest.mark.parametrize("left,right", [
        ("A-1 Heating & Air, LLC", "A1 HEATING AND AIR LLC"),
        ("Smith Plumbing Co.", "smith plumbing company"),
        ("The Roof Guys Inc", "Roof Guys, Incorporated"),
        ("Jones  Electric   L.L.C.", "jones electric llc"),
    ])
    def test_two_spellings_of_one_business_land_on_one_key(self, left, right):
        assert catalog.dedupe_key(left, "TX") == catalog.dedupe_key(right, "tx")

    def test_the_same_name_in_two_states_is_two_businesses(self):
        assert catalog.dedupe_key("ABC Plumbing", "TX") != \
            catalog.dedupe_key("ABC Plumbing", "WA")

    def test_two_different_businesses_do_not_collide(self):
        assert catalog.dedupe_key("Austin Air", "TX") != \
            catalog.dedupe_key("Austin Heating", "TX")

    @pytest.mark.parametrize("name", [None, "", "   ", "LLC", "Inc.", ",,,", "the"])
    def test_a_row_with_nothing_to_compare_has_no_key(self, name):
        """None, never a shared empty key: two nameless rows must not be read
        as the same business."""
        assert catalog.dedupe_key(name, "TX") is None

    def test_a_missing_state_still_gives_a_key(self):
        assert catalog.dedupe_key("Austin Air", None) == "austinair|"
        assert catalog.dedupe_key("Austin Air", None) != catalog.dedupe_key("Austin Air", "tx")

    def test_the_legal_form_is_only_dropped_for_the_comparison(self):
        """MEMORY.md M-55: the stored name keeps its legal form, because
        stripping it leaves a company with no evidence of being one. This
        function must not be mistaken for a name cleaner."""
        name = "Texadia Home Technologies LLC"
        assert catalog.dedupe_key(name, "tx") == "texadiahometechnologies|tx"
        assert name == "Texadia Home Technologies LLC"


class TestTheAssumedOwnerTitle:
    """Founder decision 2026-12-12, on a decision card: "Treat the licence
    holder as the owner."

    Why it is needed at all: NONE of the 24 sources carries a job title --
    checked against the live Socrata catalogue, where the six role-looking
    columns turned out to be a personal phone, an owner's *name*, a legal
    form, a childcare headcount and petroleum meter categories. Licence
    registries record licensees, not job titles. And a lead with no title is
    held at FLAGGED by `lead_status.gate_automatic_verification` while only
    VERIFIED leads are ever enrolled, so without this every imported row is
    unmailable (2.19M of them).

    This is an ASSERTION, not something a registry states, so it is recorded
    on the row as one.
    """

    def test_the_title_asserted_is_owner(self):
        assert catalog.ASSUMED_OWNER_TITLE == "Owner"

    def test_every_source_asserts_it(self):
        """All 24 are licence or registration records, so the registrant is
        the licence holder. A future source whose registrant is NOT the owner
        sets `assumed_title=None` and is excluded by that."""
        assert [s.key for s in catalog.SOURCES if s.assumed_title is None] == []

    def test_the_mapping_sends_the_title_to_the_injected_column(self):
        source = catalog.by_key("wa_lni_contractors")
        mapping = catalog.import_mapping(source)
        assert mapping["title"] == catalog.ASSUMED_TITLE_COLUMN
        assert {k: v for k, v in mapping.items() if k != "title"} == dict(source.columns)

    def test_a_source_that_asserts_nothing_maps_no_title(self):
        source = replace(catalog.by_key("wa_lni_contractors"), assumed_title=None)
        assert "title" not in catalog.import_mapping(source)
        assert catalog.assumed_title_cell(source, {"ContractorName": "A", "OwnerName": "B"}) == {}

    def test_the_cell_is_added_only_where_the_row_names_a_contact(self):
        """A row with no person to address gets no title: it holds at FLAGGED
        for someone to judge, which is the behaviour #282 asked for."""
        source = catalog.by_key("wa_lni_contractors")
        contact_column = source.columns["contact_name"]
        named = {source.columns["business_name"]: "Lone Star Air", contact_column: "DOE, DEE"}
        nameless = {source.columns["business_name"]: "Lone Star Air"}
        assert catalog.assumed_title_cell(source, named) == \
            {catalog.ASSUMED_TITLE_COLUMN: "Owner"}
        assert catalog.assumed_title_cell(source, nameless) == {}
        assert catalog.assumed_title_cell(source, {contact_column: "   "}) == {}

    def test_a_named_row_normalises_with_the_title_and_a_nameless_one_without(self):
        """End to end through the real `normalise`, the function the importer
        actually uses -- not a re-implementation of it."""
        source = catalog.by_key("wa_lni_contractors")
        mapping = catalog.import_mapping(source)
        row = {source.columns["business_name"]: "Lone Star Air",
               source.columns["contact_name"]: "DOE, DEE"}
        named = bd.normalise({**row, **catalog.assumed_title_cell(source, row)}, mapping)
        assert named["title"] == "Owner"

        bare = {source.columns["business_name"]: "Lone Star Air"}
        nameless = bd.normalise({**bare, **catalog.assumed_title_cell(source, bare)}, mapping)
        assert nameless["title"] is None

    def test_the_row_records_that_the_title_was_asserted(self):
        prov = catalog.provenance(catalog.by_key("wa_lni_contractors"))
        assert prov[f"{catalog.PROVENANCE_PREFIX}_title_assumed"] == "Owner"

    def test_a_source_that_asserts_nothing_records_nothing(self):
        source = replace(catalog.by_key("wa_lni_contractors"), assumed_title=None)
        assert f"{catalog.PROVENANCE_PREFIX}_title_assumed" not in catalog.provenance(source)

    def test_the_asserted_title_is_what_makes_the_lead_enrollable(self):
        """The whole point, asserted against the real gate: with the title the
        lead stays VERIFIED, without it the gate holds it at FLAGGED and
        nothing ever enrolls it."""
        from app.db.models import Lead, LeadStatus
        from app.services import lead_status

        with_title = Lead(title=catalog.ASSUMED_OWNER_TITLE)
        without = Lead(title=None)
        assert lead_status.has_named_role(with_title) is True
        assert lead_status.has_named_role(without) is False
        assert lead_status.gate_automatic_verification(
            LeadStatus.VERIFIED, with_title) is LeadStatus.VERIFIED
        assert lead_status.gate_automatic_verification(
            LeadStatus.VERIFIED, without) is LeadStatus.FLAGGED

    def test_the_string_chosen_scores_as_senior_and_the_honest_sounding_ones_do_not(self):
        """Measured, and the reason the string is "Owner" and not the more
        literal "Licence holder": `lead_scoring.seniority` reads titles, and
        the literal strings match NO pattern, so they score 0.3 -- the
        known-junior value, BELOW a blank title's 0.4 (MEMORY.md M-53). The
        honest-sounding string would have ranked every imported lead as
        junior. If this title ever changes, this is the test that fails."""
        from app.services.lead_scoring import seniority

        assert seniority(catalog.ASSUMED_OWNER_TITLE) == 1.0
        assert seniority(None) == 0.4
        for literal in ("Licence holder", "License holder", "Licensee"):
            assert seniority(literal) == 0.3

    def test_the_backfill_still_only_reports_titles_a_source_really_gave(self):
        """`business_dataset.title_from_raw` promises in its own docstring
        that it never guesses a title. The injected column must not be
        readable as one, or that promise breaks and a backfill would start
        reporting asserted titles as source data."""
        source = catalog.by_key("wa_lni_contractors")
        raw = {catalog.ASSUMED_TITLE_COLUMN: "Owner",
               source.columns["business_name"]: "Lone Star Air"}
        assert bd.title_from_raw(raw) is None


def test_connecticut_industry_is_the_naics_title_not_the_legal_form():
    """Requirement (2026-12-14): a dataset search matches a strategy's industry
    term against `industry`. Connecticut's `business_type` is the legal form
    (LLC, Stock), so rows imported under it matched no industry at all."""
    from app.services import lead_source_catalog as catalog

    source = next(s for s in catalog.SOURCES if s.key == "ct_business_registry_active")
    columns = dict(source.columns)
    assert columns["industry"] == "naics_code"
    assert "business_type" not in columns.values()
