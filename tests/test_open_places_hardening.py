"""Defects found by review of scripts/open_places_to_vectorae.py, each pinned
here (docs/features/open-places-sources.md, "Hardening after review").

Offline. Every line is made up in this file: example.com hosts, 555-01xx
phones (R-S5). `business_dataset` is called only for its pure functions.
"""
from __future__ import annotations

import csv
import json

import pytest

from app.db import models as m
from app.services import business_dataset, call_sheet
from scripts import open_places_to_vectorae as places

US = {"name": "Sample Plumbing 1", "craft": "plumber", "phone": "+1 512 555 0101",
      "addr:city": "Austin", "addr:state": "TX", "addr:postcode": "78701"}


def osm(n: int, **props) -> dict:
    base = {"name": f"Sample {n}", "craft": "plumber"}
    base.update(props)
    return {"type": "Feature", "id": f"node/{n}", "properties": base}


def run(tmp_path, lines, *args, source="osm"):
    src = tmp_path / "in.geojsonl"
    src.write_text("\n".join(line if isinstance(line, str) else json.dumps(line)
                             for line in lines) + "\n", encoding="utf-8")
    out = tmp_path / "out.csv"
    code = places.main([str(src), "--source", source, "-o", str(out), *args])
    rows = list(csv.DictReader(out.open(encoding="utf-8"))) if out.exists() else []
    return code, rows


def keys(rows) -> list[str]:
    return [row["license_number"] for row in rows]


# --- a row that names no country ---------------------------------------------


def test_a_perth_row_with_state_wa_is_not_kept_as_a_us_row(tmp_path, capsys):
    perth = osm(2, **{"phone": "+61 8 5550 0101", "website": "https://example.com.au",
                      "addr:city": "Perth", "addr:state": "WA", "addr:postcode": "6000"})
    _, rows = run(tmp_path, [osm(1, **US), perth], "--state", "WA", "--state", "TX")
    assert keys(rows) == ["osm:node/1"]
    assert "country not stated and the row does not show it is in US: 1" \
        in capsys.readouterr().err


@pytest.mark.parametrize("props", [
    {"phone": "+44 20 7946 0000", "website": "https://example.co.uk", "addr:city": "London"},
    {"addr:city": "Perth", "addr:state": "WA"},                           # a state, no more
    {"addr:state": "WA", "addr:postcode": "6000"},                        # not a ZIP
    {"addr:state": "TX", "addr:postcode": "78701", "phone": "+49 30 555 0101"},
    {"addr:state": "TX", "addr:postcode": "78701", "website": "example.de"},
    {"addr:state": "TX", "phone": "0061 8 5550 0101"},
    {"addr:state": "ZZ", "addr:postcode": "78701"},                       # not a US state
    {"addr:city": "Munich"},
])
def test_a_row_naming_no_country_needs_evidence_of_the_united_states(tmp_path, props):
    _, rows = run(tmp_path, [osm(1, **US), osm(3, **props)])
    assert keys(rows) == ["osm:node/1"]


@pytest.mark.parametrize("props", [
    {"addr:state": "TX", "addr:postcode": "78701"},
    {"addr:state": "Texas", "addr:postcode": "78701-1234", "website": "https://example.io"},
    {"addr:state": "WA", "phone": "(206) 555-0101"},
    {"addr:state": "WA", "phone": "+1 206 555 0101", "website": "www.example.com/x"},
])
def test_a_row_naming_no_country_is_kept_blank_when_it_shows_it_is_american(tmp_path, props):
    _, rows = run(tmp_path, [osm(3, **props)])
    assert keys(rows) == ["osm:node/3"] and rows[0]["country"] == ""


def test_what_the_importer_makes_of_a_kept_row_is_never_a_foreign_business(tmp_path):
    perth = osm(2, **{"addr:city": "Perth", "addr:state": "WA", "addr:postcode": "6000"})
    _, rows = run(tmp_path, [osm(1, **US), perth])
    mapping = business_dataset.map_columns(list(rows[0].keys()))
    records = [business_dataset.normalise(row, mapping) for row in rows]
    assert [(r["external_key"], r["country"]) for r in records] == [("osm:node/1", "US")]


def test_another_wanted_country_drops_rows_naming_none(tmp_path):
    code, rows = run(tmp_path, [osm(1, **US)], "--country", "CA")
    assert code == places.EXIT_NOTHING_KEPT and rows == []


def test_country_any_still_keeps_everything(tmp_path):
    _, rows = run(tmp_path, [osm(1, **US), osm(3, **{"addr:city": "Munich"})], "--country", "any")
    assert keys(rows) == ["osm:node/1", "osm:node/3"]


# --- hostile lines ------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    '{"type":"Feature","id":"node/9","properties":{"name":"Bad \\ud800 Name",'
    '"craft":"plumber","addr:state":"TX","addr:postcode":"78701"}}',
    "[" * 100_000 + "]" * 100_000,
])
def test_one_hostile_line_does_not_lose_the_run(tmp_path, bad):
    code, rows = run(tmp_path, [osm(1, **US), bad, osm(5, **US)])
    assert code == 0 and {"osm:node/1", "osm:node/5"} <= set(keys(rows))


def test_a_whole_feature_collection_on_one_line_is_read(tmp_path):
    collection = json.dumps({"type": "FeatureCollection",
                             "features": [osm(1, **US), osm(5, **US), "junk"]})
    code, rows = run(tmp_path, [collection])
    assert code == 0 and keys(rows) == ["osm:node/1", "osm:node/5"]


def test_a_confidence_that_is_not_a_number_is_dropped(tmp_path):
    line = ('{"type":"Feature","properties":{"id":"ov1","names":{"primary":"Sample Co"},'
            '"confidence":NaN,"operating_status":"open","addresses":[{"region":"TX",'
            '"postcode":"78701","country":"US"}]}}')
    code, rows = run(tmp_path, [line], source="overture")
    assert code == places.EXIT_NOTHING_KEPT and rows == []


@pytest.mark.parametrize("value", ["0", "-1", "x"])
def test_limit_must_be_one_or_more(tmp_path, value):
    with pytest.raises(SystemExit) as stop:
        run(tmp_path, [osm(1, **US)], "--limit", value)
    assert stop.value.code == 2


# --- what is written -----------------------------------------------------------


@pytest.mark.parametrize("address", ["info@gmail.com", "sales@yahoo.com", "office@OUTLOOK.com",
                                     "sales@x.example.com?subject=hi", "info@example",
                                     "info@exa mple.com"])
def test_a_role_word_at_a_free_mail_provider_or_a_malformed_address_is_withheld(
        tmp_path, address):
    _, rows = run(tmp_path, [osm(1, **US, email=address)])
    assert rows[0]["email"] == ""


def test_a_role_address_at_the_business_domain_is_still_written(tmp_path):
    _, rows = run(tmp_path, [osm(1, **US, email="Info@Example.com")])
    assert rows[0]["email"] == "info@example.com"


@pytest.mark.parametrize("value", ["mobile: +1 512 555 0199 (owner cell)", "=1+1",
                                   "@SUM(1)", "call 512 555 0199", "12345"])
def test_a_phone_value_that_is_not_a_plain_number_is_withheld(tmp_path, capsys, value):
    props = {**US, "phone": value}
    _, rows = run(tmp_path, [osm(1, **props)])
    assert rows[0]["phone"] == ""
    assert "phone that is not a plain number withheld: 1" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["+1 512-555-0101", "(512) 555-0101", "512.555.0101 x12"])
def test_a_plain_phone_is_written_as_published(tmp_path, value):
    props = {**US, "phone": value}
    _, rows = run(tmp_path, [osm(1, **props)])
    assert rows[0]["phone"] == value


@pytest.mark.parametrize("site", ["https://www.facebook.com/samplepage", "yelp.com/biz/sample",
                                  "http://m.facebook.com/x", "https://instagram.com/sample"])
def test_the_importer_takes_no_platform_host_as_a_business_domain(tmp_path, site):
    """Else the reader would be pointed at the platform (R-L3) and the email
    search would be asked for the platform's own staff."""
    _, rows = run(tmp_path, [osm(1, **US, website=site)])
    mapping = business_dataset.map_columns(list(rows[0].keys()))
    assert business_dataset.normalise(rows[0], mapping)["domain"] is None


def test_the_importers_platform_list_is_the_readers():
    from app.services.lead_website import SOCIAL_HOSTS

    assert business_dataset.PLATFORM_HOSTS == SOCIAL_HOSTS


def test_the_importer_still_takes_a_business_domain(tmp_path):
    _, rows = run(tmp_path, [osm(1, **US, website="https://www.example.com/contact")])
    mapping = business_dataset.map_columns(list(rows[0].keys()))
    assert business_dataset.normalise(rows[0], mapping)["domain"] == "example.com"


@pytest.mark.parametrize("name", ['=HYPERLINK("https://example.com","x")', "+Sample", "-Sample",
                                  "@Sample", "\t=Sample"])
def test_no_cell_starts_like_a_formula(tmp_path, name):
    props = {**US, "name": name, "addr:city": "=Austin", "craft": "+plumber"}
    _, rows = run(tmp_path, [osm(1, **props)])
    for column, value in rows[0].items():
        if column != "phone":
            assert not value.startswith(("=", "+", "-", "@", "\t")), (column, value)
    assert rows[0]["phone"] == "+1 512 555 0101"


# --- the call sheet never shows one of these phones -----------------------------


def test_the_call_sheet_prefixes_are_the_converters():
    assert set(call_sheet.OPEN_PLACE_KEY_PREFIXES) == {
        prefix + ":" for prefix in places.KEY_PREFIX.values()}


@pytest.mark.parametrize("key,shown", [("osm:node/1", False), ("atp:sample_us:1", False),
                                       ("overture:08f-sample", False), ("TX-LIC-1", True)])
def test_an_open_place_phone_is_hidden_even_in_a_cleared_state(key, shown):
    lead = m.Lead(source=business_dataset.SOURCE, phone="512-555-0101",
                  enrichment_json={"raw": {"external_key": key, "state": "tx",
                                           "country": "US"}})
    phone, why = call_sheet.phone_for(lead, frozenset({"tx", "TX"}))
    assert (phone is not None) is shown
    if not shown:
        assert why == call_sheet.HIDDEN_OPEN_PLACE
