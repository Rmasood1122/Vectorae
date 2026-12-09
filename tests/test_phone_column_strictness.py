"""Only a BUSINESS phone may be written by the licence converters
(founder decision 2026-12-06; docs/features/licence-registry-sources.md).

Two holes found by the 2026-12-07 evaluation of scripts/tdlr_to_vectorae.py:

1. `--phone-column` refused a personal column only when its header also had a
   phone word, so "Owner Number" or "Home Number" was accepted.
2. "business" was a substring test, so "Business Wireless Phone" or
   "Business Qualifier Phone" was taken with no flag at all.

Offline: header texts and made-up 555-01xx numbers only.
"""
from __future__ import annotations

import csv

import pytest

from scripts import cslb_to_vectorae as cslb
from scripts import tdlr_to_vectorae as tdlr

PERSONAL_WITHOUT_A_PHONE_WORD = [
    "Owner Number", "Home Number", "Owner Ph", "Personal Contact No", "Residence Number",
    "Owner Cell #", "Owner Contact", "Proprietor Number", "Qualifier Number",
]
NOT_THE_BUSINESS_LINE = [
    "Business Wireless Phone", "Business Mob Phone", "Business Hm Phone",
    "Business Res Phone", "Business Proprietor Phone", "Business Cel Phone",
    "Business Phone (Qualifier Direct)", "Business After Hours Phone",
    "Business Qualifier Phone", "Business Contact Phone",
    "Emergency Contact Business Phone", "BusinessPhoneExt", "BUSINESSPHONEEXT",
    "Business Phone Extension", "BusinessWirelessPhone",
]


@pytest.mark.parametrize("header", PERSONAL_WITHOUT_A_PHONE_WORD)
def test_naming_a_personal_column_is_refused_whatever_else_its_header_says(header):
    with pytest.raises(tdlr.ColumnError, match="never used"):
        tdlr.pick_phone_column(["Business Name", header], header)


@pytest.mark.parametrize("header", NOT_THE_BUSINESS_LINE)
def test_a_header_with_business_and_another_word_is_not_taken_by_itself(header):
    assert tdlr.phone_kind(header) != "business"
    assert tdlr.pick_phone_column(["Business Name", header, "Owner Phone"], None).header is None


@pytest.mark.parametrize("header", [
    "BUSINESS PHONE", "Business Phone Number", "BusinessPhone", "business_telephone",
    "Business Tel", "Business Phone No", "Business Main Phone", "Business Office Phone",
    "BUSINESSPHONE", "BusinessPhoneNumber",
])
def test_a_plain_business_phone_header_is_still_taken(header):
    assert tdlr.phone_kind(header) == "business"
    assert tdlr.pick_phone_column(["Business Name", header], None).header == header


def test_an_unknown_header_can_still_be_named():
    choice = tdlr.pick_phone_column(["Business Name", "Business Contact Phone"],
                                    "Business Contact Phone")
    assert (choice.header, choice.basis) == ("Business Contact Phone", "named")


def _write(path, header, row):
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerow(row)
    return path


def test_tdlr_writes_no_phone_from_a_business_wireless_column(tmp_path):
    src = _write(tmp_path / "in.csv",
                 ["LICENSE TYPE", "BUSINESS NAME", "OWNER NAME", "Business Wireless Phone"],
                 ["A/C Contractor", "Sample Cooling LLC", "SAMPLE, PAT", "(512) 555-0142"])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out)]) == tdlr.EXIT_REFUSED
    assert not out.exists()


def test_tdlr_naming_owner_number_exits_2(tmp_path, capsys):
    src = _write(tmp_path / "in.csv",
                 ["LICENSE TYPE", "BUSINESS NAME", "OWNER NAME", "Owner Number"],
                 ["A/C Contractor", "Sample Cooling LLC", "SAMPLE, PAT", "(512) 555-0142"])
    out = tmp_path / "out.csv"
    assert tdlr.main([str(src), "-o", str(out), "--phone-column", "Owner Number"]) == 2
    assert not out.exists()
    assert "never used" in capsys.readouterr().err


def test_cslb_writes_no_phone_from_a_business_wireless_column(tmp_path):
    src = _write(tmp_path / "in.csv",
                 ["License Number", "Business Name", "City", "State", "Zip", "Owner Phone",
                  "Business Wireless Phone"],
                 ["12345", "Sample Cooling LLC", "Fresno", "CA", "93701", "559-555-0111",
                  "(559) 555-0142"])
    out = tmp_path / "out.csv"
    cslb.main([str(src), "-o", str(out), "--min-phone-fill", "0"])
    with out.open(newline="") as f:
        assert [row["phone"] for row in csv.DictReader(f)] == [""]
    assert "5550142" not in out.read_text() and "5550111" not in out.read_text()


# -- a personal column whose word was not on the list (found 2026-12-07) ------

@pytest.mark.parametrize("header", [
    "Business Spouse Phone", "Business Licensee Phone", "Business Principal Phone",
    "Business Mbl Phone", "Spouse Number", "Licensee Number", "Principal Ph", "Mbl",
    "Business Handy", "RMO Phone", "Partner Phone", "Officer Tel", "Member Phone",
    "Applicant Phone", "Responsible Managing Officer Phone", "Wife Phone",
])
def test_more_personal_columns_cannot_be_named(header):
    with pytest.raises(tdlr.ColumnError, match="never used"):
        tdlr.pick_phone_column(["Business Name", header], header)
    with pytest.raises(tdlr.ColumnError, match="never used"):
        cslb.base.pick_phone_column(["Business Name", header], header)


@pytest.mark.parametrize("header", ["Business Membership Phone", "Business Partner Phone"])
def test_a_word_that_holds_a_personal_word_errs_towards_refusing(header):
    # "member" is inside "membership". Refusing a business line costs one
    # column an operator must rename; taking a personal one cannot be undone.
    assert tdlr.phone_kind(header) == "personal"
