"""scripts/tdlr_to_vectorae.py: a TDLR license CSV -> a file the strategy
page's Bulk Import accepts. Offline: a small CSV written in the test."""
from __future__ import annotations

import csv
import io
from datetime import date

import pytest

from app.services.bulk_import_parser import parse_csv_file, validate_all_rows
from scripts import tdlr_to_vectorae as tdlr

HEADER = ["LICENSE TYPE", "LICENSE NUMBER", "BUSINESS COUNTY", "BUSINESS NAME",
          "BUSINESS CITY, STATE ZIP", "BUSINESS PHONE", "LICENSE EXPIRATION DATE (MMDDCCYY)",
          "OWNER NAME"]
ROWS = [
    ["A/C Contractor", "TACLA1", "HARRIS", "COOL AIR LLC", "HOUSTON TX 77002",
     "(713) 555-0101", "12312027", "SMITH, JOHN A"],
    ["A/C Contractor", "TACLA2", "DALLAS", "NORTH HVAC", "DALLAS TX 75201",
     "214-555-0102", "01012020", "DOE, JANE"],                       # expired
    ["Electrical Contractor", "ECL3", "BEXAR", "SPARK CO", "SAN ANTONIO TX 78205",
     "210 555 0103", "06302028", "LEE, SAM"],
    ["Barber", "B4", "HARRIS", "FADES", "HOUSTON TX 77003", "7135550104", "06302028",
     "KIM, AL"],
    ["A/C Contractor", "TACLA5", "HARRIS", "COOL AIR LLC", "HOUSTON TX 77002",
     "(713) 555-0101", "12312027", "SMITH, JOHN A"],                 # duplicate
]
TODAY = date(2026, 11, 8)


def write_csv(path, header=HEADER, rows=ROWS):
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def read_out(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def test_columns_are_found_by_header_text():
    cols = tdlr.find_columns(HEADER, {})
    assert cols["license_type"] == "LICENSE TYPE"
    assert cols["company"] == "BUSINESS NAME"
    assert cols["city"] == "BUSINESS CITY, STATE ZIP"
    assert cols["expires"] == "LICENSE EXPIRATION DATE (MMDDCCYY)"
    assert cols["name"] == "OWNER NAME"
    assert cols["email"] is None


def test_a_missing_license_type_column_is_named_in_the_error():
    with pytest.raises(tdlr.ColumnError, match="license_type"):
        tdlr.find_columns(["NAME", "PHONE"], {})


def test_an_override_names_a_column():
    cols = tdlr.find_columns(["Kind", "Biz"], {"license_type": "Kind", "company": "Biz"})
    assert cols["license_type"] == "Kind" and cols["company"] == "Biz"
    with pytest.raises(tdlr.ColumnError, match="no such column"):
        tdlr.find_columns(["Kind"], {"license_type": "Nope"})


def test_filters_dedupe_and_tidy(tmp_path):
    src = write_csv(tmp_path / "tdlr.csv")
    with src.open(newline="") as f:
        reader = csv.DictReader(f)
        cols = tdlr.find_columns(reader.fieldnames, {})
        leads, skipped = tdlr.convert(reader, cols, license_types=["a/c", "electrical"],
                                      cities=["Houston", "dallas", "San Antonio"],
                                      counties=[], active_only=True, today=TODAY, limit=None)
    assert [lead["company"] for lead in leads] == ["Cool Air Llc", "Spark Co"]
    first = leads[0]
    assert first["client_name"] == "John A Smith"
    # Founder decision 2026-12-06: no invented title. This file has no role
    # column, so no title is written (it used to be "Owner" for every name).
    assert first["title"] == ""
    assert first["phone"] == "+17135550101"
    assert first["city"] == "Houston"
    assert first["license_expires"] == "2027-12-31"
    assert first["email"] == ""
    assert skipped == {"license type": 1, "expired or no date": 1, "duplicate": 1}


def test_the_output_is_accepted_by_the_bulk_import_parser(tmp_path):
    src = write_csv(tmp_path / "tdlr.csv",
                    header=HEADER + ["EMAIL"],
                    rows=[ROWS[0] + ["Owner@CoolAir.com"], ROWS[2] + ["not-an-email"]])
    out = tmp_path / "import.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == 0
    rows = read_out(out)
    assert list(rows[0])[:5] == tdlr.IMPORT_COLUMNS
    assert rows[0]["email"] == "owner@coolair.com"
    assert rows[1]["email"] == ""          # an invalid address is not carried over

    parsed = parse_csv_file(io.StringIO(out.read_text()))
    valid, errors = validate_all_rows(parsed.rows)
    assert len(valid) == 1                 # the row with an email imports
    assert len(errors) == 1                # the blank one is reported, not imported
    assert "email is required" in errors[0][1][0]


def test_list_license_types(tmp_path, capsys):
    src = write_csv(tmp_path / "tdlr.csv")
    assert tdlr.main([str(src), "--list-license-types"]) == 0
    printed = capsys.readouterr().out
    assert "A/C Contractor" in printed and "Barber" in printed


def test_limit_stops_early(tmp_path):
    src = write_csv(tmp_path / "tdlr.csv")
    out = tmp_path / "import.csv"
    assert tdlr.main([str(src), "-o", str(out), "--limit", "2"]) == 0
    assert len(read_out(out)) == 2


@pytest.mark.parametrize("raw,expected", [
    ("SMITH, JOHN A", "John A Smith"), ("JANE DOE", "Jane Doe"), ("McKay Ann", "McKay Ann"),
    ("", ""),
])
def test_person_name(raw, expected):
    assert tdlr.person_name(raw) == expected
