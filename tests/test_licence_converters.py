"""The licence-file converters (scripts/tdlr_to_vectorae.py and
scripts/cslb_to_vectorae.py): the fill report, the low-phone refusal, and the
California converter's rule that a title comes only from the file's own role
field. Spec: docs/features/licence-registry-sources.md.

Offline: every CSV is written in the test from made-up rows (555-01xx phones,
invented businesses). No real licence file was read, so the header names here
are the scripts' documented defaults, not a registry's.
"""
from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from app.services import business_dataset
from app.services.bulk_import_parser import parse_csv_file
from scripts import cslb_to_vectorae as cslb
from scripts import tdlr_to_vectorae as tdlr

TODAY = date(2026, 12, 1)

# --------------------------------------------------------------------------
# Texas
# --------------------------------------------------------------------------

TDLR_HEADER = ["LICENSE TYPE", "LICENSE NUMBER", "BUSINESS COUNTY", "BUSINESS NAME",
               "BUSINESS CITY, STATE ZIP", "BUSINESS PHONE",
               "LICENSE EXPIRATION DATE (MMDDCCYY)", "OWNER NAME"]


def tdlr_row(n: int, *, phone: bool = True, ltype: str = "Electrical Contractor",
             name: bool = True) -> list[str]:
    return [ltype, f"LIC{n}", "HARRIS", f"SAMPLE TRADE {n} LLC", "HOUSTON TX 77002",
            f"(713) 555-01{n:02d}" if phone else "", "12312028",
            f"SAMPLE{n}, PAT" if name else ""]


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def read_out(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def test_tdlr_file_with_no_phones_is_refused_and_writes_nothing(tmp_path, capsys):
    src = write_csv(tmp_path / "in.csv", TDLR_HEADER,
                    [tdlr_row(n, phone=False) for n in range(1, 6)])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == tdlr.EXIT_REFUSED == 3
    assert not out.exists()
    err = capsys.readouterr().err
    assert ("refused: only 0.0% of rows have a phone (minimum 50.0%). "
            "No file was written.") in err


def test_tdlr_refusal_leaves_an_existing_output_file_unchanged(tmp_path):
    src = write_csv(tmp_path / "in.csv", TDLR_HEADER,
                    [tdlr_row(n, phone=False) for n in range(1, 4)])
    out = tmp_path / "out.csv"
    out.write_bytes(b"kept,as,it,was\r\n1,2,3,4\r\n")
    assert tdlr.main([str(src), "-o", str(out)]) == 3
    assert out.read_bytes() == b"kept,as,it,was\r\n1,2,3,4\r\n"


def test_tdlr_good_file_prints_the_fill_report(tmp_path, capsys):
    rows = [tdlr_row(1), tdlr_row(2), tdlr_row(3, ltype="A/C Contractor"),
            tdlr_row(4, name=False)]
    src = write_csv(tmp_path / "in.csv", TDLR_HEADER, rows)
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == 0
    assert len(read_out(out)) == 4
    printed = capsys.readouterr().out
    assert "fill report: 4 rows" in printed
    assert "phone: 100.0% (4)" in printed
    assert "name: 75.0% (3)" in printed
    # Founder decision 2026-12-06: the Texas script no longer writes "Owner"
    # for a named row; this file states no role, so no row has a title.
    assert "title: 0.0% (0)" in printed
    assert 'phone column: "BUSINESS PHONE" (headed as a business phone)' in printed
    assert "state: 100.0% (4)" in printed
    assert "email: 0.0% (0)" in printed
    assert "       3  Electrical Contractor" in printed
    assert "       1  A/C Contractor" in printed
    assert "Compare these licence types with the strategy's industry words" in printed
    # the report comes before the "wrote" line, which is unchanged
    assert printed.index("fill report") < printed.index("wrote 4 leads to")


def test_tdlr_phone_check_can_be_switched_off_by_hand(tmp_path, capsys):
    src = write_csv(tmp_path / "in.csv", TDLR_HEADER,
                    [tdlr_row(n, phone=False) for n in range(1, 4)])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out), "--min-phone-fill", "0"]) == 0
    assert len(read_out(out)) == 3
    assert "warning: phone check switched off" in capsys.readouterr().out


def test_tdlr_forty_percent_phone_is_refused_by_default_and_allowed_at_thirty(tmp_path, capsys):
    rows = [tdlr_row(n, phone=n <= 2) for n in range(1, 6)]          # 2 of 5
    src = write_csv(tmp_path / "in.csv", TDLR_HEADER, rows)
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == 3
    assert "only 40.0% of rows have a phone (minimum 50.0%)" in capsys.readouterr().err
    assert not out.exists()
    assert tdlr.main([str(src), "-o", str(out), "--min-phone-fill", "30"]) == 0
    assert len(read_out(out)) == 5


def test_tdlr_zero_matching_rows_still_exits_zero(tmp_path):
    src = write_csv(tmp_path / "in.csv", TDLR_HEADER,
                    [tdlr_row(n, phone=False) for n in range(1, 4)])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out), "--license-type", "no such type"]) == 0
    assert read_out(out) == []


@pytest.mark.parametrize("bad", ["-1", "101", "half"])
def test_min_phone_fill_must_be_a_percentage(tmp_path, bad):
    src = write_csv(tmp_path / "in.csv", TDLR_HEADER, [tdlr_row(1)])
    with pytest.raises(SystemExit) as exc:
        tdlr.main([str(src), "-o", str(tmp_path / "out.csv"), "--min-phone-fill", bad])
    assert exc.value.code == 2


@pytest.mark.parametrize("raw,expected", [
    ("Houston Tx 77002", "TX"), ("HOUSTON TX 77002-1234", "TX"),
    ("Sampletown, CA 90001", "CA"), ("Houston", ""), ("Houston TX", ""), ("", ""),
])
def test_state_of(raw, expected):
    assert tdlr.state_of(raw) == expected


def test_fill_report_and_refusal_are_pure():
    leads = [
        {"client_name": "Pat Sample", "title": "Owner", "phone": "+17135550101",
         "email": "", "city_state_zip": "Houston Tx 77002", "license_type": "Barber"},
        {"client_name": "", "title": "", "phone": "", "email": "pat@example.com",
         "city_state_zip": "Houston", "license_type": "Barber"},
    ]
    before = [dict(lead) for lead in leads]
    report = tdlr.fill_report(leads)
    assert leads == before
    assert report == {"rows": 2, "phone": 50.0, "name": 50.0, "title": 50.0,
                      "state": 50.0, "email": 50.0,
                      "license_types": Counter({"Barber": 2})}
    assert tdlr.refusal(report, 50.0) is None            # at the minimum is allowed
    assert tdlr.refusal(report, 50.1).startswith("refused: only 50.0% of rows")
    assert tdlr.refusal(report, 0) is None
    empty = tdlr.fill_report([])
    assert empty["rows"] == 0 and empty["phone"] == 0.0
    assert tdlr.refusal(empty, 50.0) is None             # nothing to refuse


def test_the_report_text_carries_no_phone_name_or_address(tmp_path, capsys):
    src = write_csv(tmp_path / "in.csv", TDLR_HEADER, [tdlr_row(n) for n in range(1, 4)])
    with src.open(newline="") as f:
        reader = csv.DictReader(f)
        cols = tdlr.find_columns(reader.fieldnames, {})
        leads, _ = tdlr.convert(reader, cols, license_types=[], cities=[], counties=[],
                                active_only=False, today=TODAY, limit=None)
    text = tdlr.format_report(tdlr.fill_report(leads))
    for lead in leads:
        for field in ("client_name", "phone", "company", "city", "city_state_zip",
                      "license_number"):
            assert lead[field] and lead[field] not in text
    assert "555" not in text and "Sample" not in text


def test_find_columns_still_defaults_to_the_texas_fields():
    cols = tdlr.find_columns(TDLR_HEADER, {})
    assert set(cols) == set(tdlr.FIELDS)
    other = tdlr.find_columns(["Ref", "Who"], {}, fields={"ref": ["ref"], "who": ["who"]},
                              required=("ref",))
    assert other == {"ref": "Ref", "who": "Who"}


# --------------------------------------------------------------------------
# California
# --------------------------------------------------------------------------

CSLB_HEADER = ["License Number", "Business Name", "Business Phone", "City", "Zip",
               "County", "Classifications", "Expiration Date"]
PERSONNEL_HEADER = ["License Number", "Name", "Role"]


def cslb_row(n: int, *, phone: bool = True, classification: str = "C-20 HVAC",
             expires: str = "12/31/2028") -> list[str]:
    return [f"90000{n}", f"SAMPLE AIR {n} INC", f"(916) 555-01{n:02d}" if phone else "",
            "SAMPLETOWN", "95814", "SACRAMENTO", classification, expires]


def run_cslb(tmp_path, licences, personnel=None, *extra, header=CSLB_HEADER,
             personnel_header=PERSONNEL_HEADER):
    src = write_csv(tmp_path / "licences.csv", header, licences)
    out = tmp_path / "out.csv"
    argv = [str(src), "-o", str(out)]
    if personnel is not None:
        people = write_csv(tmp_path / "people.csv", personnel_header, personnel)
        argv += ["--personnel", str(people)]
    return cslb.main(argv + list(extra)), out


def test_cslb_title_comes_only_from_the_role_field(tmp_path):
    personnel = [["900001", "SAMPLE, ROBIN", "Responsible  Managing Officer"]]
    code, out = run_cslb(tmp_path, [cslb_row(1), cslb_row(2)], personnel)
    assert code == 0
    first, second = read_out(out)
    assert first["client_name"] == "Robin Sample"
    assert first["title"] == "Responsible Managing Officer"
    assert first["company"] == "Sample Air 1 Inc"
    assert first["phone"] == "+19165550101"
    assert first["license_number"] == "900001"
    assert first["license_type"] == "C-20 HVAC"
    assert first["license_expires"] == "2028-12-31"
    assert first["city"] == "Sampletown"
    assert first["city_state_zip"] == "Sampletown CA 95814"
    assert first["county"] == "Sacramento"
    assert first["source"] == cslb.SOURCE == "California CSLB license data"
    assert first["email"] == ""
    # no personnel row: the business is still written, with nobody named
    assert second["client_name"] == "" and second["title"] == ""
    assert second["company"] == "Sample Air 2 Inc"


def test_cslb_a_named_person_with_a_blank_role_gets_no_title(tmp_path):
    code, out = run_cslb(tmp_path, [cslb_row(1)], [["900001", "SAMPLE, ROBIN", "  "]])
    assert code == 0
    (row,) = read_out(out)
    assert row["client_name"] == "Robin Sample"
    assert row["title"] == ""


def test_cslb_never_writes_owner_unless_the_role_says_so(tmp_path):
    personnel = [["900001", "SAMPLE, ROBIN", ""], ["900002", "SAMPLE, LEE", "Partner"],
                 ["900003", "SAMPLE, KIM", "Owner"]]
    code, out = run_cslb(tmp_path, [cslb_row(n) for n in range(1, 5)], personnel)
    assert code == 0
    rows = read_out(out)
    assert [r["title"] for r in rows] == ["", "Partner", "Owner", ""]
    for row in rows[:2] + rows[3:]:
        assert not any("owner" in value.lower() for value in row.values())
    # and without a personnel file nobody has a title at all
    code, out = run_cslb(tmp_path, [cslb_row(n) for n in range(1, 5)])
    assert code == 0
    assert {r["title"] for r in read_out(out)} == {""}
    assert {r["client_name"] for r in read_out(out)} == {""}


def test_cslb_two_people_on_one_licence_make_one_row(tmp_path, capsys):
    personnel = [["900001", "", "Officer"],                 # no name: not a person to greet
                 ["900001", "SAMPLE, ROBIN", "Partner"],
                 ["900001", "SAMPLE, LEE", "Qualifying Individual"]]
    code, out = run_cslb(tmp_path, [cslb_row(1)], personnel)
    assert code == 0
    (row,) = read_out(out)
    assert row["client_name"] == "Robin Sample" and row["title"] == "Partner"
    assert "skipped people: 1" in capsys.readouterr().out


def test_pick_person_is_first_named_row_in_file_order():
    assert cslb.pick_person([]) == ("", "", 0)
    assert cslb.pick_person([{"name": "", "role": "Officer"}]) == ("", "", 0)
    people = [{"name": "SAMPLE, ROBIN", "role": " Sole   Owner "},
              {"name": "SAMPLE, LEE", "role": "Partner"},
              {"name": "SAMPLE, KIM", "role": ""}]
    assert cslb.pick_person(people) == ("Robin Sample", "Sole Owner", 2)


def test_cslb_output_has_the_texas_columns_and_parses_as_a_bulk_import(tmp_path):
    code, out = run_cslb(tmp_path, [cslb_row(1)], [["900001", "SAMPLE, ROBIN", "Partner"]])
    assert code == 0
    with out.open(newline="") as f:
        header = next(csv.reader(f))
    # Requirement changed 2026-12-07: one CSLB-only column after the Texas
    # ones, the row's business type, so a sole owner can be told apart.
    assert header == tdlr.IMPORT_COLUMNS + tdlr.EXTRA_COLUMNS + ["entity_type"]
    parsed = parse_csv_file(io.StringIO(out.read_text()))
    assert len(parsed.rows) == 1
    assert parsed.rows[0]["client_name"] == "Robin Sample"
    assert parsed.rows[0]["title"] == "Partner"


def test_cslb_row_reaches_the_dataset_as_california_us(tmp_path):
    code, out = run_cslb(tmp_path, [cslb_row(1)], [["900001", "SAMPLE, ROBIN", "Partner"]])
    assert code == 0
    (row,) = read_out(out)
    mapping = business_dataset.map_columns(list(row))
    record = business_dataset.normalise(row, mapping)
    assert record["state"] == "ca"
    assert record["country"] == "US"
    assert record["postal_code"] == "95814"
    assert record["phone"] == "+19165550101"
    assert record["business_name"] == "Sample Air 1 Inc"
    assert record["external_key"] == "900001"
    assert record["title"] == "Partner"
    assert record["industry"] == "c-20 hvac"
    # What the spec warns about: client_name is not a contact_name alias, so
    # the person is lost unless the import is given the mapping.
    assert record["contact_name"] is None
    mapped = business_dataset.map_columns(list(row), {"contact_name": "client_name"})
    assert business_dataset.normalise(row, mapped)["contact_name"] == "Robin Sample"


def test_cslb_state_column_is_used_when_the_file_has_one(tmp_path, capsys):
    header = CSLB_HEADER + ["State"]
    rows = [cslb_row(1) + ["NV"], cslb_row(2) + [""], cslb_row(3) + ["ca"]]
    code, out = run_cslb(tmp_path, rows, header=header)
    assert code == 0
    written = read_out(out)
    assert written[0]["city_state_zip"] == "Sampletown NV 95814"
    assert written[1]["city_state_zip"] == "Sampletown"       # unknown: not guessed
    assert written[2]["city_state_zip"] == "Sampletown CA 95814"
    assert "every row is written as CA" not in capsys.readouterr().out
    # with no state column the assumption is said out loud
    code, out = run_cslb(tmp_path, [cslb_row(1)])
    assert "note: no state column found; every row is written as CA" in capsys.readouterr().out


def test_cslb_filters_limit_and_duplicate_licence_numbers(tmp_path, capsys):
    rows = [cslb_row(1), cslb_row(1),                               # duplicate number
            cslb_row(2, classification="B General Building"),
            cslb_row(3, expires="01/01/2020"),                      # expired
            cslb_row(4), cslb_row(5)]
    code, out = run_cslb(tmp_path, rows, None, "--classification", "c-20", "--active-only")
    assert code == 0
    assert [r["license_number"] for r in read_out(out)] == ["900001", "900004", "900005"]
    printed = capsys.readouterr().out
    assert "1 duplicate" in printed and "1 classification" in printed
    assert "1 expired or no date" in printed
    code, out = run_cslb(tmp_path, rows, None, "--limit", "2")
    assert [r["license_number"] for r in read_out(out)] == ["900001", "900002"]
    code, out = run_cslb(tmp_path, rows, None, "--city", "elsewhere")
    assert code == 0 and read_out(out) == []
    code, out = run_cslb(tmp_path, rows, None, "--county", "sacramento", "--limit", "1")
    assert len(read_out(out)) == 1


def test_cslb_unknown_header_exits_two_and_column_fixes_it(tmp_path, capsys):
    header = ["Ref", "Business Name", "Business Phone", "City", "Zip", "County",
              "Classifications", "Expiration Date"]
    code, out = run_cslb(tmp_path, [cslb_row(1)], header=header)
    assert code == 2 and not out.exists()
    err = capsys.readouterr().err
    assert "license_number" in err and "Ref" in err and "Business Name" in err
    code, out = run_cslb(tmp_path, [cslb_row(1)], None, "--column", "license_number=Ref",
                         header=header)
    assert code == 0 and read_out(out)[0]["license_number"] == "900001"
    # the personnel file has its own flag
    code, out = run_cslb(tmp_path, [cslb_row(1)], [["900001", "SAMPLE, ROBIN", "Partner"]],
                         personnel_header=["Lic", "Who", "Job"])
    assert code == 2
    assert "--personnel-column" in capsys.readouterr().err
    code, out = run_cslb(tmp_path, [cslb_row(1)], [["900001", "SAMPLE, ROBIN", "Partner"]],
                         "--personnel-column", "license_number=Lic",
                         "--personnel-column", "name=Who", "--personnel-column", "role=Job",
                         personnel_header=["Lic", "Who", "Job"])
    assert code == 0 and read_out(out)[0]["title"] == "Partner"


def test_cslb_file_with_no_phones_is_refused(tmp_path, capsys):
    code, out = run_cslb(tmp_path, [cslb_row(n, phone=False) for n in range(1, 4)])
    assert code == 3 and not out.exists()
    captured = capsys.readouterr()
    assert "refused: only 0.0% of rows have a phone" in captured.err
    assert "fill report: 3 rows" in captured.out
    code, out = run_cslb(tmp_path, [cslb_row(n, phone=False) for n in range(1, 4)], None,
                         "--min-phone-fill", "0")
    assert code == 0 and len(read_out(out)) == 3


def test_cslb_list_columns_and_list_classifications(tmp_path, capsys):
    code, out = run_cslb(tmp_path, [cslb_row(1)], [["900001", "SAMPLE, ROBIN", "Partner"]],
                         "--list-columns")
    assert code == 0 and not out.exists()
    printed = capsys.readouterr().out
    for name in CSLB_HEADER + PERSONNEL_HEADER:
        assert name in printed
    assert "Sample" not in printed and "555" not in printed      # headers only, no rows
    rows = [cslb_row(1), cslb_row(2), cslb_row(3, classification="B General Building")]
    code, out = run_cslb(tmp_path, rows, None, "--list-classifications")
    assert code == 0 and not out.exists()
    printed = capsys.readouterr().out
    assert "       2  C-20 HVAC" in printed and "       1  B General Building" in printed


def test_cslb_missing_files_exit_two(tmp_path, capsys):
    assert cslb.main([str(tmp_path / "nope.csv")]) == 2
    src = write_csv(tmp_path / "licences.csv", CSLB_HEADER, [cslb_row(1)])
    assert cslb.main([str(src), "--personnel", str(tmp_path / "nope.csv"),
                      "-o", str(tmp_path / "out.csv")]) == 2
    assert not (tmp_path / "out.csv").exists()


# --------------------------------------------------------------------------
# Both scripts
# --------------------------------------------------------------------------

FORBIDDEN = ("urllib", "requests", "httpx", "socket", "http.client", "googleapis",
             "serpapi", "outscraper", "apify", "yelp")


@pytest.mark.parametrize("module", [tdlr, cslb])
def test_the_converters_cannot_reach_the_network_or_a_search_vendor(module):
    source = Path(module.__file__).read_text().lower()
    for word in FORBIDDEN:
        assert word not in source, f"{module.__name__} mentions {word}"


# --------------------------------------------------------------------------
# California: a file that does not look the way the guesses expect
# --------------------------------------------------------------------------

def test_cslb_a_status_column_is_never_taken_for_the_licence_number(tmp_path, capsys):
    """F19: 'License Status' starts with 'license', so it was bound as the
    licence number: every row got the number 'Active' and all but one were
    dropped as duplicates, exit 0."""
    header = ["License Status", "License Type", "Business Name", "Business Phone", "State",
              "Zip Code", "City", "Name Type"]
    rows = [["Active", "C-20", f"SAMPLE AIR {n} INC", f"(916) 555-01{n:02d}", "CA", "95814",
             "SAMPLETOWN", "Business"] for n in range(1, 3)]
    code, out = run_cslb(tmp_path, rows, header=header)
    assert code == 2 and not out.exists()
    assert "license_number" in capsys.readouterr().err


def test_cslb_headers_are_matched_whole_never_by_their_first_word():
    headers = ["LicNo", "License Status", "Name Type", "Phone Type", "State Board", "Class Type"]
    with pytest.raises(tdlr.ColumnError):
        cslb.columns(headers, {})
    found = cslb.columns(headers, {"license_number": "LicNo"})
    assert found["license_number"] == "LicNo"
    assert [found[f] for f in ("company", "phone", "state", "classification")] == [None] * 4
    # the Texas script keeps its looser matching: that is its behaviour on master
    assert tdlr.find_columns(TDLR_HEADER, {})["expires"] == "LICENSE EXPIRATION DATE (MMDDCCYY)"


def test_cslb_licence_numbers_join_whatever_their_leading_zeros(tmp_path):
    """E13: 0012345 in one file and 12345 in the other is one licence."""
    row = cslb_row(1)
    row[0] = "0012345"
    code, out = run_cslb(tmp_path, [row, ["12345"] + cslb_row(2)[1:]],
                         [["12345", "SAMPLE, ROBIN", "Partner"]])
    assert code == 0
    written = read_out(out)
    assert len(written) == 1, "the second row is the same licence"
    assert (written[0]["license_number"], written[0]["client_name"], written[0]["title"]) == (
        "0012345", "Robin Sample", "Partner")


def test_cslb_a_state_that_is_not_a_code_is_never_written_as_one(tmp_path, capsys):
    """E14: 'California' used to be written as 'Sampletown CALIFORNIA 95814',
    which the importer cannot read."""
    header = CSLB_HEADER + ["State"]
    rows = [cslb_row(1) + ["California"], cslb_row(2) + ["Calif."], cslb_row(3) + ["CA"]]
    code, out = run_cslb(tmp_path, rows, header=header)
    assert code == 0
    assert [r["city_state_zip"] for r in read_out(out)] == [
        "Sampletown CA 95814", "Sampletown", "Sampletown CA 95814"]
    assert "1 state not a two-letter code" in capsys.readouterr().out


def test_cslb_refuses_to_write_over_a_file_it_reads(tmp_path, capsys):
    """E15."""
    src = write_csv(tmp_path / "licences.csv", CSLB_HEADER, [cslb_row(1)])
    people = write_csv(tmp_path / "people.csv", PERSONNEL_HEADER,
                       [["900001", "SAMPLE, ROBIN", "Partner"]])
    before = src.read_bytes(), people.read_bytes()
    assert cslb.main([str(src), "-o", str(src)]) == 2
    assert cslb.main([str(src), "--personnel", str(people), "-o", str(people)]) == 2
    assert (src.read_bytes(), people.read_bytes()) == before
    assert "would overwrite" in capsys.readouterr().err


def test_cslb_says_when_the_file_was_not_utf8(tmp_path, capsys):
    """E11: bytes that are not UTF-8 are replaced, which changes names. The
    script must say so instead of writing them silently."""
    src = tmp_path / "licences.csv"
    body = ",".join(CSLB_HEADER) + "\n" + ",".join(
        ["900001", "CAF\xe9 COOLING", "(916) 555-0101", "SAMPLETOWN", "95814", "SACRAMENTO",
         "C-20 HVAC", "12/31/2028"]) + "\n"
    src.write_bytes(body.encode("cp1252"))
    out = tmp_path / "out.csv"
    assert cslb.main([str(src), "-o", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "warning: 1 row holds text that was not UTF-8" in printed
    clean = write_csv(tmp_path / "clean.csv", CSLB_HEADER, [cslb_row(1)])
    assert cslb.main([str(clean), "-o", str(out)]) == 0
    assert "not UTF-8" not in capsys.readouterr().out
