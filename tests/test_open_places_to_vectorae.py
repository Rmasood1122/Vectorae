"""scripts/open_places_to_vectorae.py: open-data place files (newline-delimited
GeoJSON) -> the CSV the dataset importer reads.

Offline. Every line below is made up in this file: the businesses do not
exist, the domains are example.com and the phones are in the 555-01xx range
(R-S5). Nothing is fetched and nothing is imported; `business_dataset` is
called only for its two pure functions, to prove the importer can read the
output. The property names are the ones the brief names per source; whether a
real export carries exactly these is NOT VERIFIED (see the script's docstring).
"""
from __future__ import annotations

import ast
import csv
import gzip
import json
from pathlib import Path

import pytest

from app.services import business_dataset
from scripts import open_places_to_vectorae as places
from scripts import tdlr_to_vectorae as tdlr


def feature(properties: dict, fid: str | None = None) -> dict:
    out = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-97.74, 30.27]},
           "properties": properties}
    if fid is not None:
        out["id"] = fid
    return out


def atp(n: int = 1, **over) -> dict:
    props = {"@spider": "sample_air_us", "ref": f"store-{n}", "name": f"Sample Air {n}",
             "brand": "Sample Air", "phone": f"+1 512-555-01{n:02d}",
             "website": f"https://www.example.com/stores/{n}", "email": "info@example.com",
             "addr:street": f"{n} Example St", "addr:city": "Austin", "addr:state": "TX",
             "addr:postcode": "78701", "addr:country": "US", "shop": "hvac"}
    props.update(over)
    return feature({k: v for k, v in props.items() if v is not None})


def osm(n: int = 1, **over) -> dict:
    props = {"name": f"Sample Plumbing {n}", "craft": "plumber",
             "phone": f"(512) 555-01{n:02d}", "website": "https://plumbing.example.com",
             "addr:city": "Austin", "addr:state": "TX", "addr:postcode": "78702"}
    props.update(over)
    return feature({k: v for k, v in props.items() if v is not None}, f"node/{1000 + n}")


def overture(n: int = 1, **over) -> dict:
    props = {"id": f"08f-sample-{n}", "names": {"primary": f"Sample Electric {n}"},
             "phones": [f"+1512555010{n}"], "websites": ["https://electric.example.com"],
             "addresses": [{"freeform": f"{n} Example Ave", "locality": "Austin",
                            "region": "TX", "postcode": "78703", "country": "US"}],
             "basic_category": "electrician", "confidence": 0.93, "operating_status": "open",
             "sources": [{"property": "", "dataset": "sample-dataset",
                          "license": "CDLA-Permissive-2.0"}]}
    props.update(over)
    return feature({k: v for k, v in props.items() if v is not None})


def write_lines(path: Path, features: list, *, gz: bool = False, tail: str = "") -> Path:
    text = "".join(json.dumps(f) + "\n" for f in features) + tail
    if gz:
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def run(tmp_path: Path, source: str, features: list, *extra: str, gz: bool = False,
        tail: str = "", name: str = "in.geojsonl") -> tuple[int, Path, list[dict]]:
    src = write_lines(tmp_path / (name + (".gz" if gz else "")), features, gz=gz, tail=tail)
    out = tmp_path / f"out-{source}{'-gz' if gz else ''}.csv"
    code = places.main([str(src), "--source", source, "-o", str(out), *extra])
    rows: list[dict] = []
    if out.exists():
        with out.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
    return code, out, rows


# --------------------------------------------------------------------------
# 1. one line per source -> the expected row, licence and attribution
# --------------------------------------------------------------------------

def test_an_all_the_places_line_becomes_a_cc0_row(tmp_path):
    code, _, rows = run(tmp_path, "alltheplaces", [atp(1)])
    assert code == 0
    (row,) = rows
    assert row["company"] == "Sample Air 1"
    assert row["phone"] == "+1 512-555-0101"            # as published
    assert row["website"] == "https://www.example.com/stores/1"
    assert row["email"] == "info@example.com"
    assert (row["city"], row["state"], row["zip"], row["country"]) == (
        "Austin", "TX", "78701", "US")
    assert row["city_state_zip"] == "Austin TX 78701"
    assert row["license_type"] == "hvac"
    assert row["license_number"] == "atp:sample_air_us:store-1"
    assert row["source"] == "alltheplaces"
    assert row["source_licence"] == "CC0-1.0"
    assert row["attribution"] == ""


def test_an_openstreetmap_line_becomes_an_odbl_row(tmp_path):
    code, _, rows = run(tmp_path, "osm", [osm(1)])
    assert code == 0
    (row,) = rows
    assert row["company"] == "Sample Plumbing 1"
    assert row["license_type"] == "plumber"
    assert row["license_number"] == "osm:node/1001"
    assert row["source"] == "osm"
    assert row["source_licence"] == "ODbL-1.0"
    assert row["attribution"] == "(c) OpenStreetMap contributors"
    assert row["state"] == "TX"


def test_an_overture_line_carries_its_own_source_dataset_and_licence(tmp_path):
    code, _, rows = run(tmp_path, "overture", [overture(1)])
    assert code == 0
    (row,) = rows
    assert row["company"] == "Sample Electric 1"
    assert row["phone"] == "+15125550101"
    assert row["website"] == "https://electric.example.com"
    assert (row["city"], row["state"], row["zip"], row["country"]) == (
        "Austin", "TX", "78703", "US")
    assert row["license_type"] == "electrician"
    assert row["license_number"] == "overture:08f-sample-1"
    assert row["source"] == "overture"
    assert row["source_licence"] == "CDLA-Permissive-2.0"
    assert row["attribution"] == "sample-dataset"


def test_an_overture_line_with_no_sources_points_at_the_release_notes(tmp_path):
    _, _, rows = run(tmp_path, "overture", [overture(1, sources=None)])
    assert rows[0]["source_licence"] == "see Overture release notes"
    assert rows[0]["attribution"] == "see Overture release notes"


def test_overture_reads_the_older_categories_field_too(tmp_path):
    _, _, rows = run(tmp_path, "overture",
                     [overture(1, basic_category=None, categories={"primary": "hvac_services"})])
    assert rows[0]["license_type"] == "hvac services"


def test_no_title_and_no_contact_name_are_ever_written(tmp_path):
    for source, line in (("alltheplaces", atp(1)), ("osm", osm(1, operator="Robin Sample")),
                         ("overture", overture(1))):
        _, _, rows = run(tmp_path, source, [line])
        assert rows[0]["client_name"] == "" and rows[0]["title"] == ""


# --------------------------------------------------------------------------
# 2. OSM contact:* tags
# --------------------------------------------------------------------------

def test_osm_contact_phone_and_contact_website_fill_phone_and_website(tmp_path):
    line = osm(2, phone=None, website=None, **{"contact:phone": "+1 512 555 0102",
                                               "contact:website": "https://two.example.com"})
    _, _, rows = run(tmp_path, "osm", [line])
    assert rows[0]["phone"] == "+1 512 555 0102"
    assert rows[0]["website"] == "https://two.example.com"


def test_a_mobile_or_personal_phone_tag_is_never_read(tmp_path):
    line = osm(3, phone=None, **{"contact:mobile": "+1 512 555 0103",
                                 "phone:mobile": "+1 512 555 0104", "mobile": "5125550105"})
    _, out, rows = run(tmp_path, "osm", [line])
    assert rows[0]["phone"] == ""
    assert "555" not in out.read_text().replace("78702", "")
    for name in places.PHONE_PROPERTIES["osm"] + places.PHONE_PROPERTIES["alltheplaces"]:
        assert not business_dataset.is_personal_phone_column(name)
        assert not tdlr.says_personal(name)


# --------------------------------------------------------------------------
# 3. email: a role address is kept, anything else is withheld and counted
# --------------------------------------------------------------------------

def test_a_personal_looking_email_is_withheld_and_counted(tmp_path, capsys):
    lines = [atp(1, email="robin.sample@example.com"), atp(2, email="Office@example.com"),
             atp(3, email="info@example.com")]
    code, out, rows = run(tmp_path, "alltheplaces", lines)
    assert code == 0
    assert [r["email"] for r in rows] == ["", "office@example.com", "info@example.com"]
    assert "robin.sample" not in out.read_text()
    err = capsys.readouterr().err
    assert "personal-looking email withheld: 1" in err
    assert "robin" not in err


@pytest.mark.parametrize("local", ["info", "office", "contact", "sales", "hello", "service",
                                   "admin", "support"])
def test_the_role_list_is_exactly_the_eight_names(local):
    assert places.role_email(f"{local}@example.com") == f"{local}@example.com"
    assert places.role_email(f"{local}.robin@example.com") == ""
    assert len(places.ROLE_LOCAL_PARTS) == 8


# --------------------------------------------------------------------------
# 4. no name -> dropped
# --------------------------------------------------------------------------

def test_a_nameless_row_is_dropped_and_counted(tmp_path, capsys):
    code, _, rows = run(tmp_path, "osm", [osm(1, name=None), osm(2)])
    assert code == 0
    assert [r["company"] for r in rows] == ["Sample Plumbing 2"]
    assert "no name: 1" in capsys.readouterr().err


def test_a_brand_is_not_taken_for_a_missing_name(tmp_path):
    _, _, rows = run(tmp_path, "alltheplaces", [atp(1, name=None), atp(2)])
    assert [r["company"] for r in rows] == ["Sample Air 2"]


# --------------------------------------------------------------------------
# 5. Overture: confidence floor and operating status
# --------------------------------------------------------------------------

def test_overture_rows_below_the_floor_or_not_open_are_dropped(tmp_path, capsys):
    lines = [overture(1), overture(2, confidence=0.5),
             overture(3, operating_status="permanently_closed"),
             overture(4, operating_status=None), overture(5, confidence=None)]
    code, _, rows = run(tmp_path, "overture", lines)
    assert code == 0
    assert [r["company"] for r in rows] == ["Sample Electric 1"]
    err = capsys.readouterr().err
    assert "below --min-confidence: 1" in err
    assert "operating_status not open: 1" in err
    assert "no operating_status: 1" in err
    assert "no confidence: 1" in err


def test_the_confidence_floor_can_be_lowered_by_hand(tmp_path):
    _, _, rows = run(tmp_path, "overture", [overture(2, confidence=0.5)],
                     "--min-confidence", "0.4")
    assert len(rows) == 1
    assert places.DEFAULT_MIN_CONFIDENCE == 0.7


# --------------------------------------------------------------------------
# 6. filters; a filter that keeps nothing writes nothing
# --------------------------------------------------------------------------

def test_a_state_filter_that_matches_nothing_exits_non_zero_and_writes_no_file(tmp_path, capsys):
    code, out, rows = run(tmp_path, "osm", [osm(1), osm(2)], "--state", "CA")
    assert code == places.EXIT_NOTHING_KEPT != 0
    assert not out.exists() and rows == []
    assert not list(tmp_path.glob("*.part"))
    assert "Nothing was written" in capsys.readouterr().err


def test_a_run_that_keeps_nothing_leaves_an_existing_output_alone(tmp_path):
    out = tmp_path / "out-osm.csv"
    out.write_text("kept\n")
    code, _, _ = run(tmp_path, "osm", [osm(1)], "--state", "CA")
    assert code == places.EXIT_NOTHING_KEPT
    assert out.read_text() == "kept\n"


def test_state_filter_reads_the_rows_own_state(tmp_path):
    lines = [osm(1), osm(2, **{"addr:state": "ca"}), osm(3, **{"addr:state": None})]
    _, _, rows = run(tmp_path, "osm", lines, "--state", "ca")
    assert [r["company"] for r in rows] == ["Sample Plumbing 2"]
    assert rows[0]["state"] == "CA"


def test_category_filter_matches_whole_tokens_whatever_the_case(tmp_path):
    lines = [osm(1, craft="plumber"), osm(2, craft="hvac"), osm(3, craft="hvac_installer"),
             osm(4, craft="plumbers_merchant"), osm(5, craft=None, shop="Plumber")]
    _, _, rows = run(tmp_path, "osm", lines, "--category", "PLUMBER", "--category", "hvac")
    assert [r["company"][-1] for r in rows] == ["1", "2", "3", "5"]


def test_country_defaults_to_us_and_never_invents_one(tmp_path, capsys):
    lines = [atp(1), atp(2, **{"addr:country": "CA"}), atp(3, **{"addr:country": None})]
    _, _, rows = run(tmp_path, "alltheplaces", lines)
    assert [(r["company"][-1], r["country"]) for r in rows] == [("1", "US"), ("3", "")]
    assert "other country: 1" in capsys.readouterr().err


def test_source_is_required_and_must_be_a_known_one(tmp_path):
    src = write_lines(tmp_path / "in.geojsonl", [osm(1)])
    for argv in ([str(src)], [str(src), "--source", "elsewhere"]):
        with pytest.raises(SystemExit) as stop:
            places.main(argv)
        assert stop.value.code == 2


def test_a_missing_input_exits_two(tmp_path, capsys):
    assert places.main([str(tmp_path / "nope.geojsonl"), "--source", "osm"]) == 2
    assert "not found" in capsys.readouterr().err


def test_it_refuses_to_write_over_the_file_it_reads(tmp_path, capsys):
    src = write_lines(tmp_path / "in.geojsonl", [osm(1)])
    before = src.read_text()
    assert places.main([str(src), "--source", "osm", "-o", str(src)]) == 2
    assert src.read_text() == before


# --------------------------------------------------------------------------
# 7. gzip
# --------------------------------------------------------------------------

def test_a_gzip_input_gives_the_same_output_as_the_plain_one(tmp_path):
    lines = [osm(1), osm(2, name=None), osm(3)]
    code_a, out_a, _ = run(tmp_path, "osm", lines)
    code_b, out_b, _ = run(tmp_path, "osm", lines, gz=True)
    assert code_a == code_b == 0
    assert out_a.read_bytes() == out_b.read_bytes()
    assert len(out_a.read_text().splitlines()) == 3


def test_a_gzip_file_cut_short_is_reported_not_a_crash(tmp_path, capsys):
    whole = write_lines(tmp_path / "whole.geojsonl.gz", [osm(n) for n in range(1, 60)], gz=True)
    cut = tmp_path / "cut.geojsonl.gz"
    cut.write_bytes(whole.read_bytes()[:-40])
    out = tmp_path / "out.csv"
    code = places.main([str(cut), "--source", "osm", "-o", str(out)])
    err = capsys.readouterr().err
    assert "cut short" in err
    assert code in (0, places.EXIT_NOTHING_KEPT)


# --------------------------------------------------------------------------
# 8. the importer can read the output
# --------------------------------------------------------------------------

@pytest.mark.parametrize("source,line", [("alltheplaces", atp(1)), ("osm", osm(1)),
                                         ("overture", overture(1))])
def test_the_output_header_maps_through_the_dataset_importer(tmp_path, source, line):
    _, _, rows = run(tmp_path, source, [line])
    (row,) = rows
    mapping = business_dataset.map_columns(list(row))
    assert mapping["business_name"] == "company"
    assert mapping["phone"] == "phone"
    assert mapping["domain"] == "website"
    assert mapping["city"] == "city"
    assert mapping["state"] == "state"
    assert mapping["postal_code"] == "zip"
    assert mapping["industry"] == "license_type"
    assert mapping["external_key"] == "license_number"
    assert mapping["email"] == "email"
    assert mapping["country"] == "country"
    # nothing is read as a person or a title: no such column is filled
    assert "contact_name" not in mapping
    record = business_dataset.normalise(row, mapping)
    assert record["external_key"] == row["license_number"]
    assert record["external_key"].split(":")[0] == {"alltheplaces": "atp"}.get(source, source)
    assert record["state"] == "tx" and record["country"] == "US"
    assert record["domain"].endswith("example.com")
    assert record["contact_name"] is None and record["title"] is None
    # the licence and the attribution survive the import, in raw_json
    assert record["raw_json"]["source"] == source
    assert record["raw_json"]["source_licence"] == row["source_licence"]
    if row["attribution"]:
        assert record["raw_json"]["attribution"] == row["attribution"]


def test_the_columns_are_the_converters_columns_plus_the_new_ones():
    shared = tdlr.IMPORT_COLUMNS + tdlr.EXTRA_COLUMNS
    assert places.OUTPUT_COLUMNS[:len(shared)] == shared
    assert places.OUTPUT_COLUMNS[len(shared):] == ["website", "state", "zip", "country",
                                                   "source_licence", "attribution"]


def test_sources_never_share_an_external_key(tmp_path):
    keys = set()
    for source, line in (("alltheplaces", atp(1, ref="1001")),
                         ("osm", osm(1)), ("overture", overture(1, id="1001"))):
        _, _, rows = run(tmp_path, source, [line])
        keys.add(rows[0]["license_number"])
    assert len(keys) == 3


def test_a_repeated_record_is_written_once(tmp_path, capsys):
    _, _, rows = run(tmp_path, "osm", [osm(1), osm(1), osm(2)])
    assert len(rows) == 2
    assert "duplicate: 1" in capsys.readouterr().err


# --------------------------------------------------------------------------
# 9. a download cut short
# --------------------------------------------------------------------------

def test_a_truncated_last_line_is_reported_and_skipped(tmp_path, capsys):
    cut = json.dumps(osm(3))[:57]
    code, _, rows = run(tmp_path, "osm", [osm(1), osm(2)], tail=cut)
    assert code == 0
    assert len(rows) == 2
    err = capsys.readouterr().err
    assert "unreadable line: 1" in err
    assert "last line" in err and "cut short" in err


def test_a_feature_collection_wrapper_is_not_counted_as_damage(tmp_path, capsys):
    src = tmp_path / "wrapped.geojson"
    src.write_text('{"type":"FeatureCollection","features":[\n'
                   + json.dumps(atp(1)) + ",\n" + json.dumps(atp(2)) + "\n]}\n")
    out = tmp_path / "out.csv"
    assert places.main([str(src), "--source", "alltheplaces", "-o", str(out)]) == 0
    assert len(out.read_text().splitlines()) == 3
    assert "unreadable line" not in capsys.readouterr().err


# --------------------------------------------------------------------------
# the report, --list-properties, and what the script cannot do
# --------------------------------------------------------------------------

def test_the_fill_report_goes_to_stderr_and_holds_no_row_text(tmp_path, capsys):
    lines = [atp(1), atp(2, phone=None, email=None), atp(3, website=None),
             atp(4, **{"addr:state": None})]
    code, _, rows = run(tmp_path, "alltheplaces", lines)
    assert code == 0 and len(rows) == 4
    captured = capsys.readouterr()
    err = captured.err
    assert "rows read: 4" in err and "rows kept: 4" in err
    assert "phone: 75.0% (3)" in err
    assert "website: 75.0% (3)" in err
    assert "role email: 75.0% (3)" in err
    assert "state: 75.0% (3)" in err
    assert "published business listing phone, line type unknown, NOT cleared for any call" in err
    for text in ("555", "example.com", "Sample Air", "Example St"):
        assert text not in err and text not in captured.out


def test_list_properties_prints_names_only_and_writes_nothing(tmp_path, capsys):
    src = write_lines(tmp_path / "in.geojsonl", [osm(1), osm(2, opening_hours="24/7")])
    out = tmp_path / "out.csv"
    code = places.main([str(src), "--source", "osm", "-o", str(out), "--list-properties"])
    printed = capsys.readouterr().out
    assert code == 0 and not out.exists()
    for name in ("name", "craft", "addr:state", "opening_hours"):
        assert name in printed
    assert "Sample Plumbing" not in printed and "555" not in printed


FORBIDDEN = ("urllib", "requests", "httpx", "socket", "http.client", "googleapis",
             "serpapi", "outscraper", "apify", "yelp", "subprocess")
ALLOWED_IMPORTS = {"__future__", "argparse", "collections", "csv", "gzip", "json", "os",
                   "pathlib", "re", "sys", "zlib", "scripts", "tdlr_to_vectorae"}


def test_the_script_cannot_reach_the_network_and_needs_no_new_package():
    text = Path(places.__file__).read_text()
    for word in FORBIDDEN:
        assert word not in text.lower(), f"the script mentions {word}"
    imported = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= ALLOWED_IMPORTS, imported - ALLOWED_IMPORTS
