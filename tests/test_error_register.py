"""Tests for the Run Pipeline v2 error register (agent REG).

Offline, deterministic, no network, no sleeps (R-G6). Every date is pinned with
`--today` rather than read from the system clock (MEMORY.md M-69), so these
tests cannot start failing on a later calendar day with no code change.

All data is synthetic (R-S5): invented agent ids and example.com addresses only.
"""

from __future__ import annotations

import csv
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "program" / "error_register.py"

_spec = importlib.util.spec_from_file_location("error_register", SCRIPT)
assert _spec is not None and _spec.loader is not None
error_register = importlib.util.module_from_spec(_spec)
sys.modules["error_register"] = error_register
_spec.loader.exec_module(error_register)

TODAY = "2026-12-13"
LATER = "2026-12-14"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


@pytest.fixture()
def register(tmp_path: Path) -> Path:
    return tmp_path / "ERROR-REGISTER.csv"


def run(*argv: str) -> int:
    return error_register.main(list(argv))


def add(
    register: Path,
    defect_id: str,
    *,
    severity: str = "medium",
    confidence: str = "plausible",
    today: str = TODAY,
    found_by: str = "E1",
    extra: tuple[str, ...] = (),
) -> int:
    argv = [
        "add",
        "--csv",
        str(register),
        "--today",
        today,
        "--id",
        defect_id,
        "--found-by",
        found_by,
        "--phase",
        "P3",
        "--area",
        "app/services/pipeline_run.py",
        "--location",
        "app/services/pipeline_run.py:120 (run)",
        "--summary",
        "A synthetic defect for the register's own tests",
        "--failure-scenario",
        "owner@example.com runs the pipeline with no ICP -> the batch is queued empty",
        "--severity",
        severity,
        "--confidence",
        confidence,
        "--introduced-by",
        "PRE-EXISTING",
        *extra,
    ]
    return error_register.main(argv)


def rows_of(register: Path) -> list[dict[str, str]]:
    with register.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def row_of(register: Path, defect_id: str) -> dict[str, str]:
    return next(r for r in rows_of(register) if r["id"] == defect_id)


# --------------------------------------------------------------------------
# happy paths
# --------------------------------------------------------------------------


def test_add_creates_the_register_with_the_schema_header(register: Path) -> None:
    assert add(register, "E-0001") == 0
    with register.open(newline="", encoding="utf-8") as fh:
        header = next(csv.reader(fh))
    assert header == error_register.FIELDS


def test_add_stamps_the_pinned_date_and_opens_the_defect(register: Path) -> None:
    assert add(register, "E-0001") == 0
    row = row_of(register, "E-0001")
    assert row["found_at"] == TODAY
    assert row["status"] == "open"
    assert row["assigned_to"] == ""
    assert row["fixed_at"] == ""
    assert row["fix_evidence"] == ""
    assert row["verified_by"] == ""


def test_assign_sets_status_and_owner(register: Path) -> None:
    add(register, "E-0001")
    assert run("assign", "--csv", str(register), "--id", "E-0001", "--to", "F2") == 0
    row = row_of(register, "E-0001")
    assert row["status"] == "assigned"
    assert row["assigned_to"] == "F2"


def test_resolve_with_evidence_marks_it_fixed_and_dates_it(register: Path) -> None:
    add(register, "E-0001")
    run("assign", "--csv", str(register), "--id", "E-0001", "--to", "F2")
    assert (
        run(
            "resolve",
            "--csv",
            str(register),
            "--today",
            LATER,
            "--id",
            "E-0001",
            "--evidence",
            "tests/test_pipeline_run.py::test_empty_icp red (exit 1) before, green (exit 0) after",
        )
        == 0
    )
    row = row_of(register, "E-0001")
    assert row["status"] == "fixed"
    assert row["fixed_at"] == LATER
    assert "exit 0" in row["fix_evidence"]


def test_verify_records_the_verifier_on_a_fixed_defect(register: Path) -> None:
    add(register, "E-0001")
    run(
        "resolve",
        "--csv",
        str(register),
        "--id",
        "E-0001",
        "--evidence",
        "one test, red then green",
    )
    assert run("verify", "--csv", str(register), "--id", "E-0001", "--by", "V2") == 0
    assert row_of(register, "E-0001")["verified_by"] == "V2"


def test_reject_records_not_real_with_the_reason(register: Path) -> None:
    add(register, "E-0001")
    assert (
        run(
            "reject",
            "--csv",
            str(register),
            "--today",
            TODAY,
            "--id",
            "E-0001",
            "--reason",
            "the guard already refuses this input; probe returned the refusal",
            "--by",
            "V2",
        )
        == 0
    )
    row = row_of(register, "E-0001")
    assert row["status"] == "not_real"
    assert row["verified_by"] == "V2"
    assert row["fix_evidence"].startswith(f"NOT REAL ({TODAY}):")


# --------------------------------------------------------------------------
# refusals
# --------------------------------------------------------------------------


def test_resolve_is_refused_without_fix_evidence(register: Path, capsys) -> None:
    add(register, "E-0001")
    assert run("resolve", "--csv", str(register), "--id", "E-0001") != 0
    err = capsys.readouterr().err
    assert "fix_evidence" in err
    assert "Traceback" not in err
    assert row_of(register, "E-0001")["status"] == "open"


def test_resolve_is_refused_when_evidence_is_only_whitespace(register: Path) -> None:
    add(register, "E-0001")
    assert run("resolve", "--csv", str(register), "--id", "E-0001", "--evidence", "   ") != 0
    assert row_of(register, "E-0001")["status"] == "open"


def test_verify_is_refused_unless_the_defect_is_fixed(register: Path, capsys) -> None:
    add(register, "E-0001")
    assert run("verify", "--csv", str(register), "--id", "E-0001", "--by", "V2") != 0
    err = capsys.readouterr().err
    assert "not fixed" in err
    assert row_of(register, "E-0001")["verified_by"] == ""


def test_assign_is_refused_for_an_already_fixed_defect(register: Path, capsys) -> None:
    add(register, "E-0001")
    run("resolve", "--csv", str(register), "--id", "E-0001", "--evidence", "red then green")
    assert run("assign", "--csv", str(register), "--id", "E-0001", "--to", "F2") != 0
    assert "already fixed" in capsys.readouterr().err


def test_assign_is_refused_for_an_unknown_defect(register: Path, capsys) -> None:
    add(register, "E-0001")
    assert run("assign", "--csv", str(register), "--id", "E-9999", "--to", "F2") != 0
    assert "no defect E-9999" in capsys.readouterr().err


def test_duplicate_id_is_refused_and_leaves_one_row(register: Path, capsys) -> None:
    assert add(register, "E-0001") == 0
    assert add(register, "E-0001", severity="big") != 0
    assert "duplicate id E-0001" in capsys.readouterr().err
    assert len(rows_of(register)) == 1
    assert row_of(register, "E-0001")["severity"] == "medium"


def test_invalid_severity_is_refused(register: Path, capsys) -> None:
    assert add(register, "E-0001", severity="critical") != 0
    err = capsys.readouterr().err
    assert "severity must be one of big, medium, small" in err
    assert not register.exists()


def test_invalid_confidence_is_refused(register: Path, capsys) -> None:
    assert add(register, "E-0001", confidence="maybe") != 0
    assert "confidence must be one of" in capsys.readouterr().err


def test_invalid_status_is_refused(register: Path, capsys) -> None:
    assert add(register, "E-0001", extra=("--status", "in_progress")) != 0
    assert "status must be one of" in capsys.readouterr().err


def test_a_defect_cannot_be_added_as_fixed(register: Path, capsys) -> None:
    assert add(register, "E-0001", extra=("--status", "fixed")) != 0
    assert "cannot be added as fixed" in capsys.readouterr().err


def test_confirmed_confidence_requires_proof(register: Path, capsys) -> None:
    assert add(register, "E-0001", confidence="confirmed") != 0
    assert "--proof" in capsys.readouterr().err
    assert add(register, "E-0001", confidence="confirmed", extra=("--proof", "pytest -q, exit 1")) == 0


def test_a_missing_csv_gives_a_clean_error_not_a_traceback(tmp_path: Path, capsys) -> None:
    missing = tmp_path / "nope.csv"
    assert run("unfixed", "--csv", str(missing)) != 0
    err = capsys.readouterr().err
    assert "no register at" in err
    assert "Traceback" not in err


def test_a_header_only_csv_is_readable_and_reports_nothing(register: Path, capsys) -> None:
    register.write_text(",".join(error_register.FIELDS) + "\n", encoding="utf-8")
    assert run("unfixed", "--csv", str(register)) == 0
    assert "No unfixed defects" in capsys.readouterr().out


def test_a_csv_missing_a_column_is_refused_by_name(register: Path, capsys) -> None:
    register.write_text("id,severity,status\n", encoding="utf-8")
    assert run("unfixed", "--csv", str(register)) != 0
    err = capsys.readouterr().err
    assert "missing column(s)" in err
    assert "fix_evidence" in err


def test_a_bad_today_is_refused(register: Path, capsys) -> None:
    assert add(register, "E-0001", today="13-12-2026") != 0
    assert "--today must be an ISO date" in capsys.readouterr().err


# --------------------------------------------------------------------------
# unfixed ranking and hand-off
# --------------------------------------------------------------------------


def test_unfixed_ranks_big_before_medium_before_small_then_oldest_first(
    register: Path, capsys
) -> None:
    add(register, "E-0001", severity="small", today="2026-12-01")
    add(register, "E-0002", severity="big", today="2026-12-10")
    add(register, "E-0003", severity="big", today="2026-12-02")
    add(register, "E-0004", severity="medium", today="2026-12-05")
    assert run("unfixed", "--csv", str(register)) == 0
    out = capsys.readouterr().out
    order = [line.split()[0] for line in out.splitlines() if line.startswith("E-")]
    assert order == ["E-0003", "E-0002", "E-0004", "E-0001"]


def test_unfixed_omits_fixed_rejected_and_wont_fix(register: Path, capsys) -> None:
    add(register, "E-0001", severity="big")
    add(register, "E-0002", severity="big")
    add(register, "E-0003", severity="big", extra=("--status", "wont_fix"))
    run("resolve", "--csv", str(register), "--id", "E-0001", "--evidence", "red then green")
    run("reject", "--csv", str(register), "--id", "E-0002", "--reason", "not reachable")
    capsys.readouterr()  # drop the setup commands' own output
    assert run("unfixed", "--csv", str(register)) == 0
    out = capsys.readouterr().out
    assert "E-0001" not in out
    assert "E-0002" not in out
    assert "E-0003" not in out
    assert "No unfixed defects" in out


def test_unfixed_names_the_agent_that_must_fix_each_one(register: Path, capsys) -> None:
    add(register, "E-0001", severity="big")
    add(register, "E-0002", severity="small")
    run("assign", "--csv", str(register), "--id", "E-0001", "--to", "F2")
    assert run("unfixed", "--csv", str(register)) == 0
    out = capsys.readouterr().out
    assert "HAND-OFF: agent F2 must fix E-0001 (big)." in out
    assert "HAND-OFF: agent UNASSIGNED must fix E-0002 (small)." in out
    assert "assign --id E-0002 --to <AGENT>" in out


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------


def test_report_counts_severity_status_and_lists_the_unfixed(register: Path, tmp_path: Path) -> None:
    add(register, "E-0001", severity="big")
    add(register, "E-0002", severity="medium")
    run("assign", "--csv", str(register), "--id", "E-0002", "--to", "F2")
    out_md = tmp_path / "ERROR-REGISTER.md"
    assert (
        run("report", "--csv", str(register), "--out", str(out_md), "--today", TODAY) == 0
    )
    text = out_md.read_text(encoding="utf-8")
    assert "Total defects on record: **2**" in text
    assert "| big | 1 |" in text
    assert "| medium | 1 |" in text
    assert "| open | 1 |" in text
    assert "| assigned | 1 |" in text
    assert "E-0001" in text and "E-0002" in text


def test_report_lists_a_fix_with_no_verifier(register: Path, tmp_path: Path) -> None:
    add(register, "E-0001")
    run("resolve", "--csv", str(register), "--id", "E-0001", "--evidence", "red then green")
    out_md = tmp_path / "r.md"
    run("report", "--csv", str(register), "--out", str(out_md), "--today", TODAY)
    body = out_md.read_text(encoding="utf-8")
    section = body.split("## Fixes claimed with no independent verifier")[1].split("##")[0]
    assert "E-0001" in section


def test_report_age_histogram_buckets_by_pinned_today(register: Path, tmp_path: Path) -> None:
    add(register, "E-0001", today="2026-12-13")  # 0 days
    add(register, "E-0002", today="2026-12-11")  # 2 days
    add(register, "E-0003", today="2026-10-01")  # over 30 days
    out_md = tmp_path / "r.md"
    run("report", "--csv", str(register), "--out", str(out_md), "--today", TODAY)
    text = out_md.read_text(encoding="utf-8")
    assert "| 0 days | 1 #" in text
    assert "| 1-3 days | 1 #" in text
    assert "| over 30 days | 1 #" in text


def test_fixed_without_proof_catches_a_hand_edited_row(register: Path, tmp_path: Path) -> None:
    # The CLI cannot create this row: `resolve` refuses without evidence. Simulate
    # someone editing the CSV directly, which is exactly what the section is for.
    add(register, "E-0001", severity="big")
    rows = rows_of(register)
    rows[0]["status"] = "fixed"
    rows[0]["fixed_at"] = TODAY
    rows[0]["fix_evidence"] = ""
    error_register.write_rows(register, rows)

    assert error_register.fixed_without_proof(rows) == [rows[0]]

    out_md = tmp_path / "r.md"
    assert run("report", "--csv", str(register), "--out", str(out_md), "--today", TODAY) == 0
    text = out_md.read_text(encoding="utf-8")
    section = text.split("## FIXED WITHOUT PROOF")[1]
    assert "E-0001" in section
    assert "hand-edit" in section


def test_report_says_none_when_every_fix_is_proved(register: Path, tmp_path: Path) -> None:
    add(register, "E-0001")
    run("resolve", "--csv", str(register), "--id", "E-0001", "--evidence", "red then green")
    out_md = tmp_path / "r.md"
    run("report", "--csv", str(register), "--out", str(out_md), "--today", TODAY)
    section = out_md.read_text(encoding="utf-8").split("## FIXED WITHOUT PROOF")[1]
    assert "None." in section


def test_report_tallies_who_introduced_what(register: Path, tmp_path: Path) -> None:
    add(register, "E-0001", severity="big", extra=("--introduced-by", "A9"))
    add(register, "E-0002", severity="small", extra=("--introduced-by", "A9"))
    add(register, "E-0003", severity="medium", extra=("--introduced-by", "PRE-EXISTING"))
    out_md = tmp_path / "r.md"
    assert run("report", "--csv", str(register), "--out", str(out_md), "--today", TODAY) == 0
    section = out_md.read_text(encoding="utf-8").split("## Who introduced what")[1].split("\n## ")[0]
    # A9 has the most defects, so it sorts first; its row is 2 defects, 1 big, 0 medium, 1 small.
    assert "| A9 | 2 | 1 | 0 | 1 |" in section
    assert "| PRE-EXISTING | 1 | 0 | 1 | 0 |" in section
    assert "A screen is not a verification." in section


def test_report_counts_a_blank_origin_as_unknown(register: Path, tmp_path: Path) -> None:
    add(register, "E-0001", extra=("--introduced-by", ""))
    out_md = tmp_path / "r.md"
    run("report", "--csv", str(register), "--out", str(out_md), "--today", TODAY)
    section = out_md.read_text(encoding="utf-8").split("## Who introduced what")[1].split("\n## ")[0]
    assert "| UNKNOWN | 1 |" in section


def test_report_refuses_a_missing_csv(tmp_path: Path, capsys) -> None:
    assert run("report", "--csv", str(tmp_path / "gone.csv"), "--out", str(tmp_path / "o.md")) != 0
    assert "no register at" in capsys.readouterr().err


# --------------------------------------------------------------------------
# schema conventions
# --------------------------------------------------------------------------


def test_the_schema_is_the_owners_agreed_columns_in_order() -> None:
    assert error_register.FIELDS == [
        "id",
        "found_at",
        "found_by",
        "phase",
        "area",
        "location",
        "summary",
        "failure_scenario",
        "severity",
        "confidence",
        "proof",
        "introduced_by",
        "status",
        "assigned_to",
        "fixed_at",
        "fix_evidence",
        "verified_by",
    ]


def test_the_vocabularies_are_exactly_the_owners_words() -> None:
    assert error_register.SEVERITIES == ("big", "medium", "small")
    assert error_register.CONFIDENCES == ("confirmed", "plausible")
    assert error_register.STATUSES == ("open", "assigned", "fixed", "wont_fix", "not_real")


def test_the_committed_register_parses_and_holds_only_valid_values() -> None:
    committed = error_register.DEFAULT_CSV
    if not committed.exists():
        pytest.skip("register not committed yet")
    for row in error_register.read_rows(committed):
        assert row["severity"] in error_register.SEVERITIES, row["id"]
        assert row["confidence"] in error_register.CONFIDENCES, row["id"]
        assert row["status"] in error_register.STATUSES, row["id"]
        assert row["id"].startswith("E-"), row["id"]
