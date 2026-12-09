"""Founder decisions, 2026-12-06, for the two licence-file converters
(scripts/tdlr_to_vectorae.py, scripts/cslb_to_vectorae.py):

1. Only a BUSINESS phone may ever be given to callers. The phone is taken
   only from a column whose header says it is a business phone. A column
   headed as an owner / personal / home / mobile / cell phone is never used,
   not even when the operator names it. A bare "Phone" header does not say
   whose phone it is, so it is not used unless the operator names it with
   --phone-column, and the fill report prints which column was used.
2. No invented title. The Texas script wrote "Owner" for every named row;
   now a title is written only when the file has a role column and the row's
   own value is not blank.

Spec: docs/features/licence-registry-sources.md, docs/features/daily-call-sheet.md.
Offline: made-up rows, 555-01xx phones, no real licence file.
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import pytest

from scripts import cslb_to_vectorae as cslb
from scripts import tdlr_to_vectorae as tdlr

TODAY = date(2026, 12, 1)
BUSINESS = "(713) 555-0101"
OTHER = "(713) 555-0199"


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def read_out(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def tdlr_file(tmp_path, phone_headers: list[str], phones: list[str], n: int = 3,
              extra_header: list[str] | None = None, extra: list[str] | None = None) -> Path:
    header = (["LICENSE TYPE", "LICENSE NUMBER", "BUSINESS NAME", "NAME"] + phone_headers
              + (extra_header or []))
    rows = [["Electrical Contractor", f"LIC{i}", f"SAMPLE TRADE {i} LLC", f"SAMPLE{i}, PAT"]
            + phones + (extra or []) for i in range(1, n + 1)]
    return write_csv(tmp_path / "in.csv", header, rows)


# --------------------------------------------------------------------------
# The classification of a header
# --------------------------------------------------------------------------

@pytest.mark.parametrize("header", [
    "BUSINESS PHONE", "Business Phone Number", "BusinessPhone", "business_telephone",
    "Business Tel",
])
def test_a_header_that_says_business_phone_is_a_business_phone(header):
    assert tdlr.phone_kind(header) == "business"


@pytest.mark.parametrize("header", [
    "OWNER PHONE NUMBER", "Owner Phone", "Personal Phone", "Home Phone", "HomePhone",
    "Mobile", "Mobile Phone", "Cell", "Cell Phone", "CellPhone", "Cellular",
    "Residence Phone", "Residential Telephone", "Private Phone",
    # a business word does not rescue a personal one
    "Business Owner Phone", "Business Mobile", "Business Cell Phone",
])
def test_an_owner_or_personal_phone_header_is_personal(header):
    assert tdlr.phone_kind(header) == "personal"


@pytest.mark.parametrize("header", ["PHONE", "Phone Number", "Telephone", "Contact Phone",
                                    "Office Phone", "Company Phone", "Work Phone"])
def test_a_header_that_does_not_say_business_is_unknown(header):
    assert tdlr.phone_kind(header) == "unknown"


@pytest.mark.parametrize("header", ["LICENSE TYPE", "Business Name", "Phone Type",
                                    "Business Phone Ext", "Business Fax", "Fax Number", ""])
def test_a_header_that_is_not_a_phone_number_column_is_none(header):
    assert tdlr.phone_kind(header) is None


# --------------------------------------------------------------------------
# Texas
# --------------------------------------------------------------------------

def test_tdlr_takes_the_business_phone_and_says_so(tmp_path, capsys):
    """The real TDLR header pair: BUSINESS PHONE and a bare PHONE NUMBER."""
    src = tdlr_file(tmp_path, ["PHONE NUMBER", "BUSINESS PHONE"], [OTHER, BUSINESS])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == 0
    assert {r["phone"] for r in read_out(out)} == {"+17135550101"}
    printed = capsys.readouterr().out
    assert 'phone column: "BUSINESS PHONE"' in printed
    assert 'not used: "PHONE NUMBER"' in printed


def test_tdlr_a_blank_business_phone_is_never_filled_from_another_column(tmp_path):
    src = tdlr_file(tmp_path, ["BUSINESS PHONE", "PHONE NUMBER", "OWNER PHONE"],
                    ["", OTHER, OTHER])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out), "--min-phone-fill", "0"]) == 0
    assert {r["phone"] for r in read_out(out)} == {""}
    assert "5550199" not in out.read_text()


@pytest.mark.parametrize("header", ["OWNER PHONE NUMBER", "OWNER PHONE", "Home Phone",
                                    "Mobile Phone", "Cell", "Personal Phone"])
def test_tdlr_an_owner_or_personal_phone_is_never_written(tmp_path, capsys, header):
    src = tdlr_file(tmp_path, [header], [OTHER])
    out = tmp_path / "out.csv"
    # by default the file is refused: no phone was taken, so 0% have one
    assert tdlr.main([str(src), "-o", str(out)]) == tdlr.EXIT_REFUSED
    assert not out.exists()
    captured = capsys.readouterr()
    assert "phone column: none" in captured.out
    assert f'not used: "{header}"' in captured.out and "never used" in captured.out
    # and with the check off the rows are written with no phone at all
    assert tdlr.main([str(src), "-o", str(out), "--min-phone-fill", "0"]) == 0
    assert {r["phone"] for r in read_out(out)} == {""}
    assert "5550199" not in out.read_text()


@pytest.mark.parametrize("flag", ["--phone-column", "--column"])
@pytest.mark.parametrize("header", ["OWNER PHONE", "Home Phone", "Business Mobile"])
def test_tdlr_naming_a_personal_phone_column_is_refused(tmp_path, capsys, flag, header):
    src = tdlr_file(tmp_path, [header], [OTHER])
    out = tmp_path / "out.csv"
    value = header if flag == "--phone-column" else f"phone={header}"
    assert tdlr.main([str(src), "-o", str(out), flag, value]) == 2
    assert not out.exists()
    assert "never used" in capsys.readouterr().err


@pytest.mark.parametrize("header", ["PHONE", "Phone Number", "Telephone"])
def test_tdlr_a_bare_phone_column_is_not_used_by_default(tmp_path, capsys, header):
    src = tdlr_file(tmp_path, [header], [OTHER])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == tdlr.EXIT_REFUSED
    assert not out.exists()
    printed = capsys.readouterr().out
    assert "phone column: none" in printed
    assert f'not used: "{header}"' in printed
    assert f'--phone-column "{header}"' in printed          # how to opt in


def test_tdlr_a_bare_phone_column_is_used_only_when_the_operator_names_it(tmp_path, capsys):
    src = tdlr_file(tmp_path, ["PHONE NUMBER"], [OTHER])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out), "--phone-column", "phone number"]) == 0
    assert {r["phone"] for r in read_out(out)} == {"+17135550199"}
    printed = capsys.readouterr().out
    assert 'phone column: "PHONE NUMBER"' in printed
    assert "named with --phone-column" in printed
    # the older spelling of the same opt-in goes through the same check
    assert tdlr.main([str(src), "-o", str(out), "--column", 'phone="PHONE NUMBER"']) == 0
    assert {r["phone"] for r in read_out(out)} == {"+17135550199"}


def test_tdlr_phone_column_must_exist(tmp_path, capsys):
    src = tdlr_file(tmp_path, ["BUSINESS PHONE"], [BUSINESS])
    assert tdlr.main([str(src), "-o", str(tmp_path / "o.csv"), "--phone-column", "Nope"]) == 2
    assert "no such column" in capsys.readouterr().err


def test_find_columns_never_binds_a_non_business_phone():
    base = ["LICENSE TYPE"]
    assert tdlr.find_columns(base + ["OWNER PHONE NUMBER"], {})["phone"] is None
    assert tdlr.find_columns(base + ["PHONE"], {})["phone"] is None
    assert tdlr.find_columns(base + ["PHONE", "Business Phone"], {})["phone"] == "Business Phone"
    assert tdlr.find_columns(base + ["PHONE"], {"phone": "PHONE"})["phone"] == "PHONE"
    with pytest.raises(tdlr.ColumnError, match="never used"):
        tdlr.find_columns(base + ["Cell Phone"], {"phone": "Cell Phone"})


def test_the_phone_lines_carry_header_names_only(tmp_path):
    choice = tdlr.pick_phone_column(["LICENSE TYPE", "BUSINESS PHONE", "Cell"], None)
    assert choice.header == "BUSINESS PHONE" and choice.basis == "business"
    text = "\n".join(tdlr.phone_lines(choice))
    assert "555" not in text


# --------------------------------------------------------------------------
# Texas: no invented title
# --------------------------------------------------------------------------

def test_tdlr_writes_no_title_when_the_file_states_no_role(tmp_path, capsys):
    src = tdlr_file(tmp_path, ["BUSINESS PHONE"], [BUSINESS])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == 0
    rows = read_out(out)
    assert all(r["client_name"] for r in rows)
    assert {r["title"] for r in rows} == {""}
    assert "owner" not in out.read_text().lower()
    assert "title: 0.0% (0)" in capsys.readouterr().out


def test_tdlr_an_owner_name_header_is_not_a_stated_role(tmp_path):
    header = ["LICENSE TYPE", "BUSINESS NAME", "OWNER NAME", "BUSINESS PHONE"]
    src = write_csv(tmp_path / "in.csv", header,
                    [["Electrical Contractor", "SAMPLE TRADE LLC", "SAMPLE, PAT", BUSINESS]])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == 0
    row = read_out(out)[0]
    assert row["client_name"] == "Pat Sample" and row["title"] == ""


def test_tdlr_title_is_the_files_own_role_text(tmp_path):
    header = ["LICENSE TYPE", "BUSINESS NAME", "NAME", "BUSINESS PHONE", "TITLE"]
    rows = [["Electrical Contractor", "SAMPLE ONE LLC", "SAMPLE, PAT", BUSINESS, " Master  Electrician "],
            ["Electrical Contractor", "SAMPLE TWO LLC", "SAMPLE, KIM", "(713) 555-0102", ""],
            ["Electrical Contractor", "SAMPLE THREE LLC", "", "(713) 555-0103", "Owner"]]
    src = write_csv(tmp_path / "in.csv", header, rows)
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == 0
    assert [r["title"] for r in read_out(out)] == ["Master Electrician", "", "Owner"]


def test_tdlr_a_header_that_only_starts_with_a_role_word_is_not_the_title():
    cols = tdlr.find_columns(["LICENSE TYPE", "Title Company Flag", "Role Code"], {})
    assert cols["title"] is None


# --------------------------------------------------------------------------
# California
# --------------------------------------------------------------------------

def cslb_file(tmp_path, phone_headers: list[str], phones: list[str], n: int = 3) -> Path:
    header = ["License Number", "Business Name", "City", "Zip"] + phone_headers
    rows = [[f"90000{i}", f"SAMPLE AIR {i} INC", "SAMPLETOWN", "95814"] + phones
            for i in range(1, n + 1)]
    return write_csv(tmp_path / "lic.csv", header, rows)


def test_cslb_takes_the_business_phone_and_says_so(tmp_path, capsys):
    src = cslb_file(tmp_path, ["Phone", "Business Phone"], ["(916) 555-0199", "(916) 555-0101"])
    out = tmp_path / "out.csv"
    assert cslb.main([str(src), "-o", str(out)]) == 0
    assert {r["phone"] for r in read_out(out)} == {"+19165550101"}
    printed = capsys.readouterr().out
    assert 'phone column: "Business Phone"' in printed
    assert 'not used: "Phone"' in printed


@pytest.mark.parametrize("header", ["Phone", "Phone Number", "Telephone"])
def test_cslb_a_bare_phone_column_needs_the_operator_to_name_it(tmp_path, capsys, header):
    src = cslb_file(tmp_path, [header], ["(916) 555-0199"])
    out = tmp_path / "out.csv"
    assert cslb.main([str(src), "-o", str(out)]) == 3
    assert not out.exists()
    printed = capsys.readouterr().out
    assert "phone column: none" in printed and f'--phone-column "{header}"' in printed
    assert cslb.main([str(src), "-o", str(out), "--phone-column", header]) == 0
    assert {r["phone"] for r in read_out(out)} == {"+19165550199"}
    assert "named with --phone-column" in capsys.readouterr().out


@pytest.mark.parametrize("header", ["Owner Phone", "Home Phone", "Mobile", "Cell Phone"])
def test_cslb_an_owner_or_personal_phone_is_never_written(tmp_path, capsys, header):
    src = cslb_file(tmp_path, [header], ["(916) 555-0199"])
    out = tmp_path / "out.csv"
    assert cslb.main([str(src), "-o", str(out), "--min-phone-fill", "0"]) == 0
    assert {r["phone"] for r in read_out(out)} == {""}
    assert "5550199" not in out.read_text()
    for flag, value in (("--phone-column", header), ("--column", f"phone={header}")):
        out.unlink(missing_ok=True)
        assert cslb.main([str(src), "-o", str(out), flag, value]) == 2
        assert not out.exists()
        assert "never used" in capsys.readouterr().err
