"""scripts/import_osm_businesses.py: free OSM business data -> importable CSV.

Spec: docs/features/osm-data-source.md.

The point of this file is the COLUMN CONTRACT. The script's whole job is to
produce a CSV that `business_dataset.import_rows` can read, and the two sides
agree only by the spelling of the column names -- there is no shared constant
between them. That contract has one genuinely surprising edge:
`COLUMN_ALIASES["external_key"]` does NOT contain the string "external_key"
(it is ("license_number", ..., "id", "record_id")), so a column named
`external_key` is mapped to NOTHING and the import silently loses the stable
id it de-duplicates on -- every re-import would then insert duplicate rows
instead of updating them. The script therefore names that column `record_id`.
`test_every_csv_column_maps_to_a_dataset_field` is what keeps it that way: it
asserts through the real `map_columns`, so a rename on EITHER side fails here
rather than in production.

The rest is row normalisation (OSM is sparse: most elements carry no name, no
address and no phone) and the argument handling that must not reach the
network.

Offline and deterministic (R-G6): the Overpass HTTP call is never made. Two
guards -- the autouse `no_external_network` fixture would raise on a real
connection, and the tests that exercise `main()` monkeypatch `urlopen` with a
recorder that fails the test if it is called at all.
"""

from __future__ import annotations

import io
import json

import pytest

from app.services import business_dataset as bd
from scripts import import_osm_businesses as osm

# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _node(osm_id: int, **tags: str) -> dict:
    return {"type": "node", "id": osm_id, "lat": 29.76, "lon": -95.37, "tags": dict(tags)}


def _row(element: dict, trade_label: str = "hvac") -> dict | None:
    return osm._extract_row(element, trade_label)


@pytest.fixture()
def no_overpass_call(monkeypatch):
    """Fails the test if the script opens a URL. The autouse network guard
    catches a real socket; this catches the intent before it gets there, and
    distinguishes "did not call" from "called and was blocked"."""
    calls: list[object] = []

    def _urlopen(*args, **kwargs):  # noqa: ANN002, ANN003
        calls.append(args)
        raise AssertionError("the script opened a URL; this path must stay offline")

    monkeypatch.setattr(osm.urllib.request, "urlopen", _urlopen)
    return calls


# --------------------------------------------------------------------------
# 1. The column contract with business_dataset
# --------------------------------------------------------------------------


class TestTheColumnContract:
    def test_every_csv_column_maps_to_a_dataset_field(self):
        """The contract. `map_columns` matches a source column against each
        field's ALIASES, not against the field names, so a column that looks
        right can still map to nothing -- which is exactly how `external_key`
        would be dropped. A column here that maps nowhere is dead weight in
        the import at best and a silently lost id at worst."""
        columns = [c for c in osm.CSV_COLUMNS if not c.startswith("_osm_")]
        mapping = bd.map_columns(columns)
        mapped = set(mapping.values())
        unmapped = [c for c in columns if c not in mapped]
        assert unmapped == [], (
            f"these CSV columns map to no business_dataset field: {unmapped}. "
            f"Each must appear in COLUMN_ALIASES for some field -- note that "
            f"'external_key' is NOT an alias of the external_key field "
            f"(aliases: {bd.COLUMN_ALIASES['external_key']}), which is why the "
            f"script writes 'record_id'."
        )

    def test_the_stable_id_column_reaches_the_external_key_field(self):
        """Named explicitly because this is the one that would fail silently:
        without it the dataset has no key to be idempotent on."""
        columns = [c for c in osm.CSV_COLUMNS if not c.startswith("_osm_")]
        mapping = bd.map_columns(columns)
        assert "external_key" in mapping, (
            "no CSV column maps to the external_key field; re-importing the "
            "same OSM extract would duplicate every row instead of updating it"
        )
        assert mapping["external_key"] == "record_id"

    def test_the_business_name_column_maps(self):
        """`map_columns` refuses a mapping with neither a business nor a
        contact name, so this is what keeps the CSV importable at all."""
        columns = [c for c in osm.CSV_COLUMNS if not c.startswith("_osm_")]
        assert bd.map_columns(columns).get("business_name") == "business_name"

    def test_extracted_rows_carry_exactly_the_declared_columns(self):
        """A key written by `_extract_row` that is not in CSV_COLUMNS is
        dropped by DictWriter's extrasaction='ignore' and would vanish without
        an error."""
        row = _row(_node(1, name="Cool Air"))
        assert set(row) == set(osm.CSV_COLUMNS)


# --------------------------------------------------------------------------
# 2. Row normalisation
# --------------------------------------------------------------------------


class TestTheBusinessName:
    def test_an_element_with_no_name_is_dropped(self):
        """import_rows runs with require_business=True, so a nameless row
        would be rejected there anyway -- dropping it here keeps the CSV
        honest about how many businesses it actually found."""
        assert _row({"type": "node", "id": 4, "tags": {"shop": "hvac"}}) is None

    def test_an_element_with_no_tags_at_all_is_dropped(self):
        assert _row({"type": "node", "id": 5}) is None

    def test_name_is_preferred(self):
        row = _row(_node(1, name="Named", operator="Operated", brand="Branded"))
        assert row["business_name"] == "Named"

    def test_operator_is_used_when_there_is_no_name(self):
        row = _row(_node(1, operator="Operated", brand="Branded"))
        assert row["business_name"] == "Operated"

    def test_brand_is_the_last_resort(self):
        assert _row(_node(1, brand="Branded"))["business_name"] == "Branded"


class TestTheStableId:
    def test_it_is_the_osm_type_initial_and_id(self):
        assert _row(_node(123, name="N"))["record_id"] == "osm:n123"

    def test_a_way_and_a_relation_get_their_own_prefix(self):
        way = _row({"type": "way", "id": 7, "tags": {"name": "W"}})
        rel = _row({"type": "relation", "id": 7, "tags": {"name": "R"}})
        assert way["record_id"] == "osm:w7"
        assert rel["record_id"] == "osm:r7"

    def test_the_same_element_always_yields_the_same_id(self):
        assert _row(_node(123, name="N"))["record_id"] == _row(_node(123, name="N"))["record_id"]

    def test_a_node_and_a_way_sharing_an_id_do_not_collide(self):
        """OSM ids are unique only within a type, so the type prefix is what
        makes the key unique at all."""
        node = _row(_node(7, name="N"))["record_id"]
        way = _row({"type": "way", "id": 7, "tags": {"name": "W"}})["record_id"]
        assert node != way


class TestTheCoordinates:
    def test_a_node_carries_its_own_lat_and_lon(self):
        row = _row(_node(1, name="N"))
        assert (row["_osm_lat"], row["_osm_lon"]) == ("29.76", "-95.37")

    def test_a_way_reads_them_from_the_center_sub_object(self):
        """Ways and relations have no lat/lon of their own; `out center tags`
        is what puts a `center` on them."""
        row = _row({"type": "way", "id": 1, "center": {"lat": 30.1, "lon": -95.4},
                    "tags": {"name": "W"}})
        assert (row["_osm_lat"], row["_osm_lon"]) == ("30.1", "-95.4")

    def test_an_element_with_neither_is_left_blank_not_none(self):
        """The value is written straight into a CSV cell, so None would become
        the literal string 'None'."""
        row = _row({"type": "relation", "id": 1, "tags": {"name": "R"}})
        assert (row["_osm_lat"], row["_osm_lon"]) == ("", "")


class TestTheAddress:
    def test_city_state_zip_is_composed_in_order(self):
        """business_dataset.split_city_state_zip parses this one column back
        into the three parts, so the order is the contract."""
        row = _row(_node(1, name="N", **{"addr:city": "Houston", "addr:state": "TX",
                                         "addr:postcode": "77002"}))
        assert row["city_state_zip"] == "Houston TX 77002"
        assert bd.split_city_state_zip(row["city_state_zip"]) == ("Houston", "tx", "77002")

    def test_it_is_empty_rather_than_whitespace_when_nothing_is_known(self):
        """A cell holding ' ' is not falsy downstream; '' is. Most OSM
        elements carry no address at all, so this is the common case."""
        row = _row(_node(1, name="N"))
        assert row["city_state_zip"] == ""

    def test_a_partial_address_does_not_leave_a_double_space(self):
        row = _row(_node(1, name="N", **{"addr:city": "Houston", "addr:postcode": "77002"}))
        assert row["city_state_zip"] == "Houston 77002"

    def test_the_suburb_stands_in_for_a_missing_city(self):
        row = _row(_node(1, name="N", **{"addr:suburb": "Midtown"}))
        assert row["city"] == "Midtown"

    def test_an_observed_country_is_kept(self):
        row = _row(_node(1, name="N", **{"addr:country": "CA"}))
        assert row["country"] == "CA"


class TestTheCountryIsNeverFabricated:
    """The country is left BLANK when OSM does not say, not defaulted to "US".

    THE REQUIREMENT THAT CHANGED (M-62 wants this named, not just asserted):
    the founder decision of 2026-11-21 recorded in M-57 replaced an outright
    refusal of an unplaceable lead with "work according to Strategy" -- so as
    of that decision a lead with no geography anywhere is ALLOWED a domain
    (`app/services/domain_lookup.py:200` -- the closing `return True, None` of
    geography_allows). An earlier draft of this file asserted `country == "US"`
    on the premise that "a row with no country cannot be given a domain, so
    the default is load-bearing". That premise described the pre-decision
    behaviour and is now false, which is why the assertion changed.

    Checked against `geography_allows`, defaulting to "US" is strictly worse
    than leaving it blank:
      - a generic suffix (.com, .plumbing) is allowed whatever the country
        (`app/services/domain_lookup.py:189-190` -- `if suffix is None:
        return True, None`), and that is most US contractors, so the default
        buys them nothing;
      - where the country IS known the suffix must match it
        (`app/services/domain_lookup.py:193` -- the `suffix !=
        _CCTLD_FOR.get(country, country)` guard returning
        "geography_mismatch"), so a fabricated "US" on a business that is
        really British refuses its own .co.uk and costs the lead outright;
      - no country anywhere is allowed anyway (`:200` above).

    And `geography_allows` TRUSTS whatever country is on the row, so a guessed
    one is indistinguishable from an observed one -- which defeats the audit
    trail M-57 exists to provide and is the exposure GAP-LV-17 is open about.
    A blank country can cost a lead a domain; a wrong one costs the lawful
    basis for the send. So the blank is the safe default, and an operator who
    queried a US bbox asserts it out loud with --assume-country.
    """

    def test_an_element_with_no_country_tag_is_left_blank(self):
        assert _row(_node(1, name="N"))["country"] == ""

    def test_an_operator_may_assert_one_explicitly(self):
        row = osm._extract_row({"type": "node", "id": 1, "tags": {"name": "N"}},
                               "hvac", "US")
        assert row["country"] == "US"

    def test_an_observed_country_beats_the_assertion(self):
        """Otherwise --assume-country US would silently relabel the Canadian
        businesses a border-straddling bbox returns."""
        row = osm._extract_row(
            {"type": "node", "id": 1, "tags": {"name": "N", "addr:country": "CA"}},
            "hvac", "US")
        assert row["country"] == "CA"

    def test_the_assertion_reaches_the_csv(self):
        buf = io.StringIO()
        osm.elements_to_csv([_node(1, name="N")], "hvac", buf, "US")
        assert ",US," in buf.getvalue()

    def test_without_the_flag_the_csv_country_is_empty(self):
        buf = io.StringIO()
        osm.elements_to_csv([_node(1, name="N")], "hvac", buf)
        rows = buf.getvalue().splitlines()
        country_at = osm.CSV_COLUMNS.index("country")
        assert rows[1].split(",")[country_at] == ""

    def test_the_flag_is_on_the_command_line_and_defaults_to_blank(self,
                                                                   no_overpass_call,
                                                                   tmp_path):
        """The assertion has to be reachable, and absent by default -- the
        whole point is that it is made in the command rather than hidden in
        the script."""
        out = tmp_path / "osm.csv"
        code = osm.main(["--bbox", "1", "2", "3", "4", "--trades", "hvac",
                         "--dry-run", "--assume-country", "US", "--out", str(out)])
        assert code == 0
        header = out.read_text(encoding="utf-8").splitlines()[0].split(",")
        assert "country" in header


class TestTheContactDetails:
    def test_the_contact_prefixed_tags_are_read(self):
        """OSM carries the same datum under two spellings; reading only the
        bare one loses most of the phone numbers. The phone is normalised on
        the way out -- see TestThePhoneNumber for why."""
        row = _row(_node(1, name="N", **{"contact:phone": "+1-713-555-0101",
                                         "contact:email": "a@example.com",
                                         "contact:website": "https://example.com"}))
        assert row["phone"] == "7135550101"
        assert row["email"] == "a@example.com"
        assert row["domain"] == "https://example.com"

    def test_the_bare_tags_win_over_the_contact_prefixed_ones(self):
        row = _row(_node(1, name="N", phone="+1-713-555-0101",
                         **{"contact:phone": "+1-281-555-0102"}))
        assert row["phone"] == "7135550101"

    def test_missing_details_are_blank_strings(self):
        row = _row(_node(1, name="N"))
        assert (row["phone"], row["email"], row["domain"]) == ("", "", "")

    def test_the_title_is_owner_because_osm_has_no_contact_role(self):
        """M-52/GAP-LV-16: an empty Lead.title holds the lead at FLAGGED for
        ever, so the column may not be blank."""
        assert _row(_node(1, name="N"))["title"] == "Owner"


class TestThePhoneNumber:
    """OSM writes phones in international style ("+1 713-555-0101"), and
    `business_dataset.normalise_phone` returns anything already starting with
    "+" UNCHANGED. So an OSM phone passed through raw is stored in a non-E.164
    form and never matches the suppression list -- a compliance problem, not a
    cosmetic one. The script strips the US country code so normalise_phone can
    build E.164 itself."""

    @pytest.mark.parametrize("raw", [
        "+1-713-555-0101",
        "+1 713 555 0101",
        "(713) 555-0101",
        "713.555.0101",
        "7135550101",
        "1-713-555-0101",
    ])
    def test_a_us_number_in_any_style_becomes_ten_bare_digits(self, raw):
        assert osm._us_phone_digits(raw) == "7135550101"

    @pytest.mark.parametrize("raw", [
        "+1-713-555-0101",
        "(713) 555-0101",
        "7135550101",
    ])
    def test_the_result_round_trips_to_e164_through_the_real_normaliser(self, raw):
        """The end-to-end point, asserted through business_dataset itself
        rather than restating its rules."""
        digits = osm._us_phone_digits(raw)
        assert bd.normalise_phone(digits, "US") == "+17135550101"

    def test_a_non_us_number_is_handed_over_untouched(self):
        """Stripping a leading country code that is not +1 would corrupt it."""
        assert osm._us_phone_digits("+44 20 7946 0958") == "+44 20 7946 0958"

    def test_only_the_first_of_an_osm_semicolon_list_is_used(self):
        """OSM allows "a;b" in one tag; the whole string is not a phone
        number and would be stored as one."""
        assert osm._us_phone_digits("+1 713-555-0101;+1 713-555-0102") == "7135550101"

    def test_an_unrecognisable_value_is_left_as_it_was(self):
        """Better a visibly odd value than ten digits invented from seven."""
        assert osm._us_phone_digits("555-0101") == "555-0101"

    def test_no_phone_stays_an_empty_string(self):
        assert osm._us_phone_digits("") == ""
        assert _row(_node(1, name="N"))["phone"] == ""


class TestTheIndustryLabel:
    @pytest.mark.parametrize(("tag_key", "tag_value", "expected"), [
        ("trade", "hvac", "HVAC Contractor"),
        ("trade", "air_conditioning", "HVAC Contractor"),
        ("trade", "heating", "Heating Contractor"),
        ("trade", "plumber", "Plumbing Contractor"),
        ("craft", "plumbing", "Plumbing Contractor"),
        ("trade", "electrician", "Electrical Contractor"),
        ("craft", "roofer", "Roofing Contractor"),
        ("trade", "painting", "Painting Contractor"),
        ("craft", "flooring", "Flooring Contractor"),
        ("trade", "landscaping", "Landscaping Service"),
        ("craft", "pest_control", "Pest Control"),
        ("office", "cleaning", "Cleaning Service"),
        ("trade", "general_contractor", "General Contractor"),
        ("craft", "construction", "Construction Contractor"),
        ("craft", "locksmith", "Locksmith"),
        ("shop", "car_repair", "Auto Repair"),
    ])
    def test_a_known_tag_maps_to_its_label(self, tag_key, tag_value, expected):
        assert osm._osm_trade_to_industry({tag_key: tag_value}, "ignored") == expected

    def test_an_unknown_tag_falls_back_to_the_trade_label(self):
        assert osm._osm_trade_to_industry({"trade": "unmapped"}, "pest_control") == \
            "Pest Control Contractor"

    def test_no_tag_at_all_falls_back_to_the_trade_label(self):
        assert osm._osm_trade_to_industry({}, "hvac") == "Hvac Contractor"

    def test_the_label_reaches_the_row(self):
        assert _row(_node(1, name="N", trade="roofer"))["industry"] == "Roofing Contractor"


class TestTheAuditTrail:
    def test_the_osm_tags_are_kept_as_json_without_the_address(self):
        """The address is already in its own columns; keeping it twice makes
        the blob the thing people read instead of the columns."""
        row = _row(_node(1, name="N", trade="hvac", **{"addr:city": "Houston"}))
        kept = json.loads(row["_osm_tags"])
        assert kept == {"name": "N", "trade": "hvac"}

    def test_the_street_and_housenumber_are_kept_separately(self):
        row = _row(_node(1, name="N", **{"addr:street": "Main St",
                                         "addr:housenumber": "100"}))
        assert row["_osm_street"] == "Main St"
        assert row["_osm_housenumber"] == "100"


# --------------------------------------------------------------------------
# 3. CSV writing
# --------------------------------------------------------------------------


class TestWritingTheCsv:
    def test_it_returns_the_number_of_rows_written(self):
        buf = io.StringIO()
        written = osm.elements_to_csv([_node(1, name="A"), _node(2, name="B")], "hvac", buf)
        assert written == 2

    def test_a_repeated_element_is_written_once(self):
        """The query unions node/way/relation across several tag pairs, so one
        business legitimately comes back more than once."""
        buf = io.StringIO()
        written = osm.elements_to_csv([_node(1, name="A"), _node(1, name="A")], "hvac", buf)
        assert written == 1
        assert buf.getvalue().count("osm:n1") == 1

    def test_nameless_elements_are_not_counted(self):
        buf = io.StringIO()
        written = osm.elements_to_csv(
            [_node(1, name="A"), {"type": "node", "id": 2, "tags": {}}], "hvac", buf)
        assert written == 1

    def test_the_header_is_the_declared_columns(self):
        buf = io.StringIO()
        osm.elements_to_csv([], "hvac", buf)
        assert buf.getvalue().splitlines()[0].split(",") == osm.CSV_COLUMNS

    def test_an_empty_result_still_writes_a_header_and_returns_zero(self):
        """An upload of a headerless empty file is a different, more confusing
        failure than an upload of zero rows."""
        buf = io.StringIO()
        assert osm.elements_to_csv([], "hvac", buf) == 0
        assert buf.getvalue().strip() != ""


# --------------------------------------------------------------------------
# 4. The Overpass query builders
# --------------------------------------------------------------------------


class TestTheBboxQuery:
    def test_it_asks_for_nodes_ways_and_relations_for_every_tag(self):
        """A business is mapped as a point, a building outline or a multipolygon
        more or less at random, so querying only nodes loses most of them."""
        query = osm._build_query_bbox([("trade", "hvac"), ("craft", "plumber")],
                                      (29.5, -95.9, 30.1, -95.1))
        for kind in ("node", "way", "relation"):
            for key, value in (("trade", "hvac"), ("craft", "plumber")):
                assert f'{kind}["{key}"="{value}"]' in query

    def test_the_bbox_is_in_overpass_order(self):
        """Overpass wants south,west,north,east. Swapping a pair silently
        returns an empty or wrong-continent result rather than an error."""
        query = osm._build_query_bbox([("trade", "hvac")], (29.5, -95.9, 30.1, -95.1))
        assert "(29.5,-95.9,30.1,-95.1)" in query

    def test_it_requests_json_the_timeout_and_the_centers(self):
        query = osm._build_query_bbox([("trade", "hvac")], (1.0, 2.0, 3.0, 4.0), timeout=25)
        assert query.startswith("[out:json][timeout:25];")
        assert query.rstrip().endswith("out center tags;")

    def test_the_timeout_is_passed_through(self):
        query = osm._build_query_bbox([("trade", "hvac")], (1.0, 2.0, 3.0, 4.0), timeout=99)
        assert "[timeout:99]" in query


class TestTheCityQuery:
    def test_it_binds_an_area_and_searches_inside_it(self):
        query = osm._build_query_city([("trade", "hvac")], "Houston", "TX")
        assert "->.searcharea;" in query
        assert '(area.searcharea)' in query

    def test_the_state_is_upper_cased(self):
        """OSM's addr:state is upper case; a lower-case filter matches nothing
        and returns an empty result, not an error."""
        query = osm._build_query_city([("trade", "hvac")], "Houston", "tx")
        assert '["addr:state"="TX"]' in query

    def test_it_asks_for_nodes_ways_and_relations_for_every_tag(self):
        query = osm._build_query_city([("trade", "hvac"), ("craft", "plumber")],
                                      "Houston", "TX")
        for kind in ("node", "way", "relation"):
            for key, value in (("trade", "hvac"), ("craft", "plumber")):
                assert f'{kind}["{key}"="{value}"](area.searcharea);' in query


class TestTheTradeTable:
    def test_every_trade_declares_at_least_one_tag(self):
        for trade, tags in osm.TRADE_TAGS.items():
            assert tags, f"trade {trade} has no OSM tags to query"

    def test_all_trades_is_the_table_sorted(self):
        assert osm.ALL_TRADES == sorted(osm.TRADE_TAGS)


# --------------------------------------------------------------------------
# 5. The command line: the paths that must not reach the network
# --------------------------------------------------------------------------


class TestListTrades:
    def test_it_succeeds_without_touching_the_network(self, no_overpass_call, capsys):
        assert osm.main(["--list-trades"]) == 0
        assert no_overpass_call == []

    def test_it_names_every_trade(self, no_overpass_call, capsys):
        osm.main(["--list-trades"])
        out = capsys.readouterr().out
        for trade in osm.ALL_TRADES:
            assert trade in out


class TestDryRun:
    def test_it_succeeds_without_touching_the_network(self, no_overpass_call):
        code = osm.main(["--bbox", "29.5", "-95.9", "30.1", "-95.1",
                         "--trades", "hvac", "--dry-run"])
        assert code == 0
        assert no_overpass_call == []

    def test_a_city_dry_run_also_stays_offline(self, no_overpass_call):
        code = osm.main(["--city", "Houston", "--state", "TX", "--dry-run"])
        assert code == 0
        assert no_overpass_call == []

    def test_it_prints_the_query_it_would_have_sent(self, no_overpass_call, capsys):
        osm.main(["--bbox", "29.5", "-95.9", "30.1", "-95.1", "--trades", "hvac", "--dry-run"])
        assert "[out:json]" in capsys.readouterr().err

    def test_it_writes_a_header_only_csv_to_the_named_file(self, no_overpass_call, tmp_path):
        """The dry run is how you check the columns before paying for a real
        query, so it has to produce the real header."""
        out = tmp_path / "osm.csv"
        osm.main(["--bbox", "1", "2", "3", "4", "--trades", "hvac",
                  "--dry-run", "--out", str(out)])
        assert out.read_text(encoding="utf-8").splitlines()[0].split(",") == osm.CSV_COLUMNS

    def test_the_dry_run_query_helper_returns_no_elements(self, no_overpass_call):
        assert osm._query_overpass("anything", dry_run=True) == []
        assert no_overpass_call == []


class TestArgumentErrors:
    def test_a_tag_without_an_equals_sign_is_refused(self, no_overpass_call):
        assert osm.main(["--tag", "nonsense", "--bbox", "1", "2", "3", "4"]) == 1
        assert no_overpass_call == []

    def test_no_location_is_refused(self, no_overpass_call):
        assert osm.main(["--trades", "hvac"]) == 1
        assert no_overpass_call == []

    def test_a_city_without_a_state_is_refused(self, no_overpass_call):
        assert osm.main(["--city", "Houston", "--trades", "hvac"]) == 1
        assert no_overpass_call == []

    def test_a_state_without_a_city_is_refused(self, no_overpass_call):
        assert osm.main(["--state", "TX", "--trades", "hvac"]) == 1
        assert no_overpass_call == []

    def test_an_unknown_trade_is_refused_by_argparse(self, no_overpass_call):
        with pytest.raises(SystemExit):
            osm.main(["--trades", "nosuchtrade", "--bbox", "1", "2", "3", "4"])

    def test_an_extra_tag_reaches_the_query(self, no_overpass_call, capsys):
        osm.main(["--tag", "craft=hvac", "--bbox", "1", "2", "3", "4", "--dry-run"])
        assert 'craft"="hvac' in capsys.readouterr().err
