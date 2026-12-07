"""scripts/cslb_to_vectorae.py against the REAL column names of the CSLB
License Master file (docs/features/licence-registry-sources.md, "California").

The 52 header names below were read from the file the board publishes, on
2026-12-07. They are column names, not data. Every ROW here is made up: the
businesses do not exist and the numbers are in the 555-01xx range (R-S5).
Nothing is imported and nothing is fetched.

Each test failed before its fix:
1. `Classifications(s)` was not matched, so `--classification` dropped every
   row and the script still exited 0;
2. the filter was a substring test, so `B` kept `ASB` and `B-2`, and the
   documented `c-20` matched nothing because the file writes `C20`;
3. `--active-only` read the expiry date only, so a suspended licence passed;
4. `BusinessType` was not read, so a sole owner -- whose "business" phone may
   be a personal mobile -- could not be left out or even counted.
"""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from scripts import cslb_to_vectorae as cslb

REAL_HEADER = (
    "LicenseNo,LastUpdate,BusinessName,BUS-NAME-2,FullBusinessName,MailingAddress,City,State,"
    "County,ZIPCode,country,BusinessPhone,BusinessType,IssueDate,ReissueDate,ExpirationDate,"
    "InactivationDate,ReactivationDate,PendingSuspension,PendingClassRemoval,"
    "PendingClassReplace,PrimaryStatus,SecondaryStatus,Classifications(s),AsbestosReg,"
    "WorkersCompCoverageType,WCInsuranceCompany,WCPolicyNumber,WCEffectiveDate,"
    "WCExpirationDate,WCCancellationDate,WCSuspendDate,CBSuretyCompany,CBNumber,"
    "CBEffectiveDate,CBCancellationDate,CBAmount,WBSuretyCompany,WBNumber,WBEffectiveDate,"
    "WBCancellationDate,WBAmount,DBSuretyCompany,DBNumber,DBEffectiveDate,"
    "DBCancellationDate,DBAmount,DateRequired,DiscpCaseRegion,DBBondReason,DBCaseNo,"
    "NAME-TP-2").split(",")


def row(n: int, *, classes: str = "C20", status: str = "CLEAR",
        kind: str = "Corporation", expires: str = "12/31/2028") -> dict:
    return {"LicenseNo": f"90000{n}", "BusinessName": f"SAMPLE AIR {n} INC",
            "MailingAddress": f"{n} EXAMPLE ST", "City": "SAMPLETOWN", "State": "CA",
            "County": "SACRAMENTO", "ZIPCode": "95814", "BusinessPhone": f"(916) 555-01{n:02d}",
            "BusinessType": kind, "ExpirationDate": expires, "PrimaryStatus": status,
            "Classifications(s)": classes}


def run(tmp_path: Path, rows: list[dict], *extra: str) -> tuple[int, list[dict]]:
    src = tmp_path / "master.csv"
    with src.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=REAL_HEADER, restval="")
        writer.writeheader()
        writer.writerows(rows)
    out = tmp_path / "out.csv"
    code = cslb.main([str(src), "-o", str(out), *extra])
    if not out.exists():
        return code, []
    with out.open(newline="", encoding="utf-8") as handle:
        return code, list(csv.DictReader(handle))


# -- the header is matched with no flag ---------------------------------------

def test_every_column_the_script_reads_is_found_in_the_real_header():
    found = cslb.columns(REAL_HEADER, {})

    assert found == {
        "license_number": "LicenseNo", "company": "BusinessName", "phone": "BusinessPhone",
        "city": "City", "state": "State", "zip": "ZIPCode", "county": "County",
        "classification": "Classifications(s)", "expires": "ExpirationDate",
        "status": "PrimaryStatus", "business_type": "BusinessType", "country": "country"}


def test_a_real_shaped_row_converts_with_no_column_flag(tmp_path, capsys):
    code, out = run(tmp_path, [row(1)], "--classification", "C20", "--active-only")

    assert code == 0
    (lead,) = out
    assert lead["company"].upper() == "SAMPLE AIR 1 INC"
    assert lead["phone"].endswith("9165550101")
    assert lead["license_type"] == "C20" and lead["license_number"] == "900001"
    assert lead["city_state_zip"].endswith("CA 95814")
    assert lead["entity_type"] == "Corporation"
    assert lead["email"] == "" and lead["title"] == "" and lead["client_name"] == ""
    assert "1 EXAMPLE ST" not in ",".join(lead.values())      # the address is never written
    assert 'phone column: "BusinessPhone" (headed as a business phone)' in capsys.readouterr().out


# -- 1 and 2: the classification filter ---------------------------------------

@pytest.mark.parametrize("wanted, kept", [
    ("C20", ["900001", "900002"]),
    ("c-20", ["900001", "900002"]),          # the dash and the case do not matter
    ("C-6", ["900003"]),
    ("C6", ["900003"]),
    ("B", ["900002", "900004"]),             # not ASB, not B-2
    ("C-2", ["900006"]),                     # not C20, C27
    ("ASB", ["900005"]),
])
def test_a_classification_is_matched_as_a_whole_code(tmp_path, wanted, kept):
    rows = [row(1, classes="C20"), row(2, classes="B| C20| C36"), row(3, classes="C-6"),
            row(4, classes="B"), row(5, classes="ASB| B-2"), row(6, classes="C-2| C27")]

    code, out = run(tmp_path, rows, "--classification", wanted)

    assert code == 0
    assert [lead["license_number"] for lead in out] == kept


def test_a_filter_that_keeps_nothing_is_an_error_not_an_empty_file(tmp_path, capsys):
    code, out = run(tmp_path, [row(1), row(2)], "--classification", "C99")

    assert code == cslb.EXIT_NOTHING_MATCHED and out == []
    err = capsys.readouterr().err
    assert "--classification" in err and "--list-classifications" in err


def test_a_classification_filter_with_no_classification_column_is_refused(tmp_path, capsys):
    src = tmp_path / "bare.csv"
    src.write_text("LicenseNo,BusinessName,BusinessPhone\n900001,SAMPLE AIR 1 INC,9165550101\n",
                   encoding="utf-8")

    code = cslb.main([str(src), "-o", str(tmp_path / "out.csv"), "--classification", "C20"])

    assert code == 2 and not (tmp_path / "out.csv").exists()
    assert "no classification column" in capsys.readouterr().err


def test_list_classifications_counts_each_code_once(tmp_path, capsys):
    rows = [row(1, classes="C20"), row(2, classes="B| C20"), row(3, classes="")]

    code, _ = run(tmp_path, rows, "--list-classifications")

    printed = capsys.readouterr().out
    assert code == 0
    assert "       2  C20" in printed and "       1  B" in printed and "(blank)" in printed


# -- 3: --active-only reads the status ----------------------------------------

def test_active_only_drops_a_licence_whose_status_is_not_clear(tmp_path, capsys):
    rows = [row(1), row(2, status="Contr Bond Susp"), row(3, status="Work Comp Susp"),
            row(4, status=""), row(5, status="clear"), row(6, expires="01/01/2020")]

    code, out = run(tmp_path, rows, "--active-only")

    assert code == 0
    assert [lead["license_number"] for lead in out] == ["900001", "900005"]
    printed = capsys.readouterr().out
    assert "3 status not CLEAR" in printed and "1 expired or no date" in printed


def test_without_active_only_the_status_is_not_read(tmp_path):
    code, out = run(tmp_path, [row(1), row(2, status="Contr Bond Susp")])

    assert code == 0 and len(out) == 2


def test_another_status_can_be_named_as_active(tmp_path):
    rows = [row(1), row(2, status="Pending Review"), row(3, status="Work Comp Susp")]

    code, out = run(tmp_path, rows, "--active-only", "--active-status", "Pending Review")

    assert code == 0
    assert [lead["license_number"] for lead in out] == ["900001", "900002"]


def test_active_only_with_no_status_column_says_so(tmp_path, capsys):
    src = tmp_path / "bare.csv"
    src.write_text("LicenseNo,BusinessName,BusinessPhone,ExpirationDate\n"
                   "900001,SAMPLE AIR 1 INC,9165550101,12/31/2028\n", encoding="utf-8")

    code = cslb.main([str(src), "-o", str(tmp_path / "out.csv"), "--active-only"])

    assert code == 0
    assert "no status column found; --active-only read the expiration date only" in \
        capsys.readouterr().out


# -- 4: the business type -----------------------------------------------------

def test_sole_owners_are_counted_and_can_be_left_out(tmp_path, capsys):
    rows = [row(1), row(2, kind="Sole Owner"), row(3, kind="Limited Liability"),
            row(4, kind="sole  owner")]

    code, out = run(tmp_path, rows)
    assert code == 0 and len(out) == 4
    assert [lead["entity_type"] for lead in out][1] == "Sole Owner"
    assert ("2 of 4 rows are Sole Owner: the phone a sole owner registers may be a personal "
            "one") in capsys.readouterr().out

    code, out = run(tmp_path, rows, "--exclude-business-type", "Sole Owner")
    assert code == 0
    assert [lead["license_number"] for lead in out] == ["900001", "900003"]
    assert "2 business type" in capsys.readouterr().out


def test_excluding_a_business_type_needs_the_column(tmp_path, capsys):
    src = tmp_path / "bare.csv"
    src.write_text("LicenseNo,BusinessName,BusinessPhone\n900001,SAMPLE AIR 1 INC,9165550101\n",
                   encoding="utf-8")

    code = cslb.main([str(src), "-o", str(tmp_path / "out.csv"),
                      "--exclude-business-type", "Sole Owner"])

    assert code == 2 and "no business type column" in capsys.readouterr().err


def test_the_texas_script_still_refuses_this_file(tmp_path, capsys):
    from scripts import tdlr_to_vectorae as tdlr

    src = tmp_path / "master.csv"
    src.write_text(",".join(REAL_HEADER) + "\n", encoding="utf-8")

    assert tdlr.main([str(src), "-o", str(tmp_path / "out.csv")]) == 2


def test_a_row_whose_country_column_names_another_country_is_left_out(tmp_path, capsys):
    abroad = {**row(2), "country": "CANADA", "State": "BC", "ZIPCode": "V0V 0V0"}
    home = {**row(3), "country": "USA"}

    code, out = run(tmp_path, [row(1), abroad, home])

    assert code == 0
    assert [lead["license_number"] for lead in out] == ["900001", "900003"]
    assert "1 outside the US" in capsys.readouterr().out


def test_the_trade_can_be_written_in_words_instead_of_the_code(tmp_path, capsys):
    rows = [row(1, classes="B| C20"), row(2, classes="C36")]

    code, out = run(tmp_path, rows, "--classification", "C20",
                    "--license-type-as", "Air conditioning  contractor")

    assert code == 0
    assert [lead["license_type"] for lead in out] == ["Air conditioning contractor"]
    assert "classification codes" not in capsys.readouterr().out


def test_without_it_the_script_says_the_codes_will_match_no_industry_word(tmp_path, capsys):
    code, out = run(tmp_path, [row(1)])

    assert code == 0 and out[0]["license_type"] == "C20"
    assert "a code matches no word" in capsys.readouterr().out
