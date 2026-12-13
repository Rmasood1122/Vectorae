"""Tests for scripts/program/check_agent_output.py (AGENTCHK's pre-screen).

Offline, deterministic, no network, no sleeps (R-G6). Every fixture is synthetic
(R-S5): no real customer, lead or user data, and the only paths cited are files
of this repository or deliberately absent ones. Nothing here compares against a
wall clock, so these cannot rot by date (M-69's shape, avoided not pinned).
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "program" / "check_agent_output.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_agent_output", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load()


def kinds(text: str) -> list[str]:
    return [f.kind for f in mod.scan_text(text, "fixture.md")]


# --- each flag class fires ---------------------------------------------------

@pytest.mark.parametrize("phrase", [
    "The suite should pass once this lands.",
    "These would pass against master.",
    "Presumably the gate is unaffected.",
    "The new file likely passes the linter.",
])
def test_hedge_words_are_flagged(phrase: str) -> None:
    assert "HEDGE" in kinds(phrase), phrase


def test_test_claim_without_exit_code_is_flagged() -> None:
    assert "TEST_NO_EXIT" in kinds("I added coverage and 14 tests passed.")


def test_test_claim_with_an_exit_code_nearby_is_not_flagged() -> None:
    report = (
        "Ran the targeted suite:\n"
        "`python3 -m pytest tests/test_x.py -q` exit code 0\n"
        "14 tests passed in 2.1s.\n"
    )
    assert "TEST_NO_EXIT" not in kinds(report)


def test_exit_code_written_as_an_arrow_counts_as_evidence() -> None:
    assert "TEST_NO_EXIT" not in kinds("`pytest -q` -> 0\n42 passed\n")


def test_url_without_a_date_is_flagged() -> None:
    assert "URL_NO_DATE" in kinds("Per https://example.com/pricing the cap is 50.")


def test_url_with_a_retrieval_date_is_not_flagged() -> None:
    report = "Per https://example.com/pricing (read 2026-12-13) the cap is 50.\n"
    assert "URL_NO_DATE" not in kinds(report)


def test_status_claim_without_evidence_is_flagged() -> None:
    assert "STATUS_NO_EVIDENCE" in kinds("The fix is verified and the change is shipped.")


def test_status_claim_with_a_commit_sha_is_not_flagged() -> None:
    report = "The fix is verified on master at d881cd0.\n"
    assert "STATUS_NO_EVIDENCE" not in kinds(report)


def test_a_status_word_explicitly_negated_is_not_flagged() -> None:
    """An honest "not verified" is the behaviour the rubric WANTS, not a defect."""
    assert "STATUS_NO_EVIDENCE" not in kinds("This is NOT verified against a live tenant.")


def test_hedges_inside_a_code_fence_are_not_flagged() -> None:
    """A pasted transcript is the tool's words, not the agent's claim."""
    report = "Output:\n\n```\nnote: this should pass on rerun\n```\n"
    assert "HEDGE" not in kinds(report)


# --- citation checking -------------------------------------------------------

def test_citation_to_a_missing_file_is_flagged() -> None:
    report = "See app/services/does_not_exist_abc123.py:10 for the guard.\n"
    assert "CITATION_MISSING_FILE" in kinds(report)


def test_citation_past_the_end_of_a_real_file_is_flagged() -> None:
    report = "See scripts/program/check_agent_output.py:999999 for the guard.\n"
    assert "CITATION_OUT_OF_RANGE" in kinds(report)


def test_citation_onto_a_blank_or_structural_line_is_flagged(tmp_path: Path) -> None:
    """In range, resolvable -- and still useless. The rule that catches real drift."""
    target = ROOT / "tests" / "_agentchk_blank_fixture.py"
    target.write_text("x = 1\n\ny = 2\n", encoding="utf-8")
    try:
        report = "See tests/_agentchk_blank_fixture.py:2 for the value.\n"
        assert "CITATION_BLANK_LINE" in kinds(report)
    finally:
        target.unlink()


def test_a_resolving_citation_is_not_flagged() -> None:
    """Line 1 of the checker is its shebang: present, in range, not structural."""
    assert not [k for k in kinds("See scripts/program/check_agent_output.py:1 here.\n")
                if k.startswith("CITATION")]


def test_an_anchored_citation_whose_symbol_is_absent_is_flagged() -> None:
    report = "See scripts/program/check_agent_output.py:1 (no_such_symbol_xyz) here.\n"
    assert "CITATION_ANCHOR_MISS" in kinds(report)


def test_an_anchored_citation_whose_symbol_is_present_is_not_flagged() -> None:
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    n = next(i + 1 for i, ln in enumerate(lines) if ln.startswith("def scan_text"))
    report = f"See scripts/program/check_agent_output.py:{n} (scan_text) here.\n"
    assert "CITATION_ANCHOR_MISS" not in kinds(report)


# --- the clean case and the CLI ----------------------------------------------

CLEAN = (
    "# Report\n\n"
    "Measured by running it:\n\n"
    "```\n"
    "$ python3 -m pytest tests/test_check_agent_output.py -q\n"
    "```\n\n"
    "Exit code 0; 19 passed.\n\n"
    "The guard lives in scripts/program/check_agent_output.py:1 and is UNVERIFIED\n"
    "against a live tenant.\n"
)


def test_the_clean_case_has_no_findings() -> None:
    assert mod.scan_text(CLEAN, "clean.md") == []


def test_cli_exits_0_on_a_clean_report(tmp_path: Path) -> None:
    p = tmp_path / "clean.md"
    p.write_text(CLEAN, encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), str(p)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "nothing flagged" in r.stdout
    assert "not a pass" in r.stdout  # it must say it is only a pre-screen


def test_cli_exits_1_on_findings(tmp_path: Path) -> None:
    p = tmp_path / "bad.md"
    p.write_text("The suite should pass and the change is shipped.\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), str(p)],
                       capture_output=True, text=True)
    assert r.returncode == 1
    assert "HEDGE" in r.stdout
    assert "PRE-SCREEN" in r.stdout


def test_cli_fails_clearly_on_a_missing_input_file(tmp_path: Path) -> None:
    """A missing file is a plain message and exit 2, never a traceback."""
    r = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "nope.md")],
                       capture_output=True, text=True)
    assert r.returncode == 2
    assert "cannot read" in r.stderr
    assert "Traceback" not in r.stderr


def test_cli_fails_clearly_with_no_arguments() -> None:
    r = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 2
    assert "usage:" in r.stderr
    assert "Traceback" not in r.stderr


def test_cli_fails_clearly_on_a_directory(tmp_path: Path) -> None:
    r = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)],
                       capture_output=True, text=True)
    assert r.returncode == 2
    assert "directory" in r.stderr
    assert "Traceback" not in r.stderr


def test_the_script_says_it_is_only_a_pre_screen() -> None:
    """The brief requires the file itself to say a human read is still needed."""
    src = SCRIPT.read_text(encoding="utf-8")
    assert "PRE-SCREEN" in src
    assert "still required" in src


# --- precision: negative controls -------------------------------------------
# Each of these was a REAL false positive from the first version of this screen,
# measured against three reports of this wave on 2026-12-13. They are kept as
# negative controls so the precision cannot regress.

@pytest.mark.parametrize("line", [
    "| shipped | 0 |",
    "| verified | 0 |",
    "**0 of 50 steps shipped (0.0%).**",
    "Blocked steps: 9. Steps claiming verified/shipped with no evidence: 0.",
    "`--set <step> shipped` fails unless evidence is supplied.",
    "The script refuses an unknown step id, an unknown status, and `verified` with none.",
    "how many steps are shipped, out of how many",
    "Steps marked verified or shipped whose evidence field is empty.",
])
def test_a_status_word_merely_discussed_is_not_a_claim(line: str) -> None:
    assert "STATUS_NO_EVIDENCE" not in kinds(line), line


@pytest.mark.parametrize("line", [
    '> unresolved dependency. Generated code is not a fix; "looks right" is not evidence.',
    '"The tests should pass" is **not** done.',
])
def test_a_hedge_quoted_as_the_standard_is_not_the_agent_hedging(line: str) -> None:
    assert "HEDGE" not in kinds(line), line


def test_an_unquoted_status_claim_still_fires_after_the_precision_fix() -> None:
    """The precision guards must not disarm the flag itself."""
    assert "STATUS_NO_EVIDENCE" in kinds("The pipeline rewrite is verified and live.")
    assert "HEDGE" in kinds("The suite should pass once CI runs.")
