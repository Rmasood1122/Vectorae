"""Tests for scripts/program/step_report.py (agent REP).

Offline, deterministic, no network, no sleeps (R-G6). Every fixture is
synthetic (R-S5) and every date is pinned with --today rather than taken from
the system clock, because a test that measures against the real clock passes
the day it is written and fails later (MEMORY.md M-69).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "program" / "step_report.py"
TEMPLATE = REPO_ROOT / "docs" / "program" / "run-pipeline-v2" / "REPORT-TEMPLATE.md"

TODAY = "2026-12-13"
LAST_WEEK = "2026-12-01"


def _load_module():
    spec = importlib.util.spec_from_file_location("step_report_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


step_report = _load_module()


STEPS_YAML = """
phases:
  - id: P1
    title: Make the run honest
    owner_requirement: |
      I click Run Pipeline and it tells me what it did.
      No silent failures.
    status: in_progress
    legal_gate: none
    blocked_by: []
    steps:
      - id: P1-S1
        title: Report what the run did
        status: shipped
        files:
          - app/services/pipeline_run.py
        tests:
          - tests/test_pipeline_run.py
        rules:
          - R-C1
        acceptance:
          - The route returns a per-stage summary.
        estimate_lines: 120
        evidence:
          - pytest output
        agent: B1
        completed: true
      - id: P1-S2
        title: Surface the summary in the app
        status: planned
        files:
          - frontend/src/app/pipeline/page.tsx
        tests: []
        rules: []
        acceptance: []
        estimate_lines: 80
        evidence: []
        agent: B2
        completed: false
  - id: P2
    title: Weekly update
    owner_requirement: The Owner and the Manager get a weekly update for every run.
    status: blocked
    legal_gate: CAN-SPAM review
    blocked_by: ["legal review"]
    steps:
      - id: P2-S1
        title: Build the weekly update
        status: blocked
        files: []
        tests: []
        rules: []
        acceptance: []
        estimate_lines: 200
        evidence: []
        agent: B3
        completed: false
"""


@pytest.fixture()
def program(tmp_path: Path) -> dict[str, Path]:
    """A synthetic programme directory: STEPS.yaml, the real template, empty reports."""
    steps = tmp_path / "STEPS.yaml"
    steps.write_text(STEPS_YAML, encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    return {"steps": steps, "reports": reports, "template": TEMPLATE, "ledger": tmp_path / "COST-LEDGER.csv"}


def run(program: dict[str, Path], *args: str) -> int:
    return step_report.main(
        [
            *args,
            "--steps",
            str(program["steps"]),
            "--template",
            str(program["template"]),
            "--reports-dir",
            str(program["reports"]),
            "--cost-ledger",
            str(program["ledger"]),
        ]
    )


# --------------------------------------------------------------------------- #
# Scaffolding
# --------------------------------------------------------------------------- #


def test_scaffold_writes_a_report_with_the_step_facts(program, capsys):
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 0
    target = program["reports"] / "P1-S1.md"
    assert target.exists()
    text = target.read_text(encoding="utf-8")

    assert text.startswith("# P1-S1 — Report what the run did")
    # the owner's own words, verbatim, both lines of them
    assert "> I click Run Pipeline and it tells me what it did." in text
    assert "> No silent failures." in text
    assert "Phase: `P1` — Make the run honest" in text
    assert "`app/services/pipeline_run.py`" in text
    assert "`tests/test_pipeline_run.py`" in text
    assert "`R-C1`" in text
    assert "scaffolded=2026-12-13" in text
    # the next step is pre-filled from STEPS.yaml order
    assert "`P1-S2` — Surface the summary in the app" in text
    # a shipped step scaffolds with a DONE status line echoing the yaml status
    assert "**STATUS: DONE**  (STEPS.yaml status: `shipped`)" in text


def test_every_evidence_slot_is_present_as_a_todo(program):
    assert run(program, "--scaffold", "P1-S2", "--today", TODAY) == 0
    text = (program["reports"] / "P1-S2.md").read_text(encoding="utf-8")

    for heading in (
        "### 1. Changed files (path + purpose)",
        "### 2. Commands executed verbatim with exit codes",
        "### 3. Test output (counts, failures, runtime)",
        "### 4. `promote.py` result",
        "### 5. Pre-fix failing state of new tests (or why it can't be shown)",
        "### 6. Remaining failures / limitations",
        "### 7. Out-of-scope discoveries — reported, not fixed",
        "### 8. Commit SHA + CI run URL",
    ):
        assert heading in text, heading

    # eight evidence slots, plus owner-impact, owner-decision and WHAT I DID NOT DO
    assert len(step_report.todo_lines(text)) >= 11
    assert "## WHAT I DID NOT DO" in text
    assert "**STATUS: NOT DONE**  (STEPS.yaml status: `planned`)" in text


def test_scaffold_refuses_to_overwrite_without_force(program, capsys):
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 0
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 2
    assert "already exists" in capsys.readouterr().err
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY, "--force") == 0


def test_scaffold_without_today_is_refused_rather_than_guessing_the_date(program, capsys):
    assert run(program, "--scaffold", "P1-S1") == 2
    assert "--today" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# --check
# --------------------------------------------------------------------------- #


def _fill(path: Path) -> None:
    """Replace every TODO marker so the report reads as finished."""
    text = path.read_text(encoding="utf-8")
    out = []
    for line in text.splitlines():
        out.append("filled in." if step_report.TODO_MARKER in line else line)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def test_check_fails_a_shipped_step_whose_report_still_has_todos(program, capsys):
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 0
    assert run(program, "--check", "P1-S1") == 1
    err = capsys.readouterr().err
    assert "FAIL P1-S1" in err
    assert "TODO marker" in err


def test_check_passes_a_shipped_step_whose_report_is_filled(program, capsys):
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 0
    _fill(program["reports"] / "P1-S1.md")
    assert run(program, "--check", "P1-S1") == 0
    assert "OK P1-S1" in capsys.readouterr().out


def test_check_allows_todos_while_the_step_is_not_yet_complete(program, capsys):
    assert run(program, "--scaffold", "P1-S2", "--today", TODAY) == 0
    assert run(program, "--check", "P1-S2") == 0
    assert "still open" in capsys.readouterr().out


def test_check_fails_a_shipped_step_with_no_report_at_all(program, capsys):
    assert run(program, "--check", "P1-S1") == 1
    assert "does not exist" in capsys.readouterr().err


def test_check_fails_a_filled_report_that_dropped_what_i_did_not_do(program, capsys):
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 0
    target = program["reports"] / "P1-S1.md"
    _fill(target)
    target.write_text(
        target.read_text(encoding="utf-8").replace("## WHAT I DID NOT DO", "## Wins"),
        encoding="utf-8",
    )
    assert run(program, "--check", "P1-S1") == 1
    assert "WHAT I DID NOT DO" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# --weekly
# --------------------------------------------------------------------------- #


def test_weekly_rolls_up_shipped_blocked_and_decisions(program, capsys):
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 0
    assert run(program, "--scaffold", "P2-S1", "--today", TODAY) == 0
    target = program["reports"] / "P1-S1.md"
    _fill(target)
    target.write_text(
        target.read_text(encoding="utf-8").replace(
            "## What the owner must decide or do next\n\nfilled in.",
            "## What the owner must decide or do next\n\nApprove the send window.",
        ),
        encoding="utf-8",
    )

    assert run(program, "--weekly", "--today", TODAY) == 0
    out = capsys.readouterr().out
    assert "2026-12-07 to 2026-12-13" in out
    assert "## Steps shipped" in out
    assert "- `P1-S1`" in out
    assert "## Steps blocked" in out
    assert "`P2-S1`" in out
    assert "Approve the send window." in out
    # the build/product distinction is stated in the digest itself
    assert "NOT the product's weekly update" in out


def test_weekly_names_a_complete_step_whose_report_is_unfinished(program, capsys):
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 0
    assert run(program, "--weekly", "--today", TODAY) == 0
    out = capsys.readouterr().out
    assert "UNFINISHED report" in out
    assert "- `P1-S1`" in out


def test_weekly_excludes_a_report_scaffolded_before_the_window(program, capsys):
    assert run(program, "--scaffold", "P1-S1", "--today", LAST_WEEK) == 0
    _fill(program["reports"] / "P1-S1.md")
    assert run(program, "--weekly", "--today", TODAY) == 0
    out = capsys.readouterr().out
    assert "Reports in window: 0" in out
    assert "## Steps shipped\n\n- none" in out


def test_weekly_tolerates_an_absent_cost_ledger(program, capsys):
    assert not program["ledger"].exists()
    assert run(program, "--weekly", "--today", TODAY) == 0
    assert "cost so far unknown" in capsys.readouterr().out.lower()


def test_weekly_sums_a_cost_ledger_when_one_exists(program, capsys):
    program["ledger"].write_text(
        "date,agent,actions_minutes,cost_usd\n"
        "2026-12-13,REP,12,1.50\n"
        "2026-12-13,A1,8,2.25\n",
        encoding="utf-8",
    )
    assert run(program, "--weekly", "--today", TODAY) == 0
    out = capsys.readouterr().out
    assert "2 row(s)" in out
    assert "cost_usd: 3.75" in out
    assert "actions_minutes: 20" in out


def test_weekly_skips_a_per_unit_rate_column_and_says_the_sums_are_naive(program, capsys):
    """Summing a per-unit rate is meaningless, and 'of which' rows double-count."""
    program["ledger"].write_text(
        "date,units,unit_cost_usd,cost_usd\n"
        "2026-12-13,100,0.006,0.60\n"
        "2026-12-13,40,0.006,0.24\n",
        encoding="utf-8",
    )
    assert run(program, "--weekly", "--today", TODAY) == 0
    out = capsys.readouterr().out
    assert "cost_usd: 0.84" in out
    assert "unit_cost_usd" not in out.split("## Cost so far", 1)[1].split("- naive")[0].replace(
        "columns: date, units, unit_cost_usd, cost_usd.", ""
    )
    assert "counted twice" in out


def test_weekly_without_today_is_refused(program, capsys):
    assert run(program, "--weekly") == 2
    assert "--today" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# Failure modes: a plain message and a non-zero exit, never a traceback
# --------------------------------------------------------------------------- #


def test_unknown_step_id_is_refused_and_lists_the_known_ids(program, capsys):
    assert run(program, "--scaffold", "P9-S9", "--today", TODAY) == 2
    err = capsys.readouterr().err
    assert "unknown step id 'P9-S9'" in err
    assert "P1-S1" in err


def test_missing_steps_yaml_gives_a_clean_error(tmp_path, capsys):
    rc = step_report.main(
        [
            "--scaffold",
            "P1-S1",
            "--today",
            TODAY,
            "--steps",
            str(tmp_path / "nope.yaml"),
            "--template",
            str(TEMPLATE),
            "--reports-dir",
            str(tmp_path / "reports"),
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "does not exist" in err
    assert "Traceback" not in err


def test_malformed_steps_yaml_gives_a_clean_error(program, capsys):
    program["steps"].write_text("phases:\n  - id: P1\n   title: bad indent\n", encoding="utf-8")
    assert run(program, "--scaffold", "P1-S1", "--today", TODAY) == 2
    err = capsys.readouterr().err
    assert "not valid YAML" in err
    assert "Traceback" not in err


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        ("", "empty"),
        ("- a\n- b\n", "must be a mapping"),
        ("steps: []\n", "no 'phases' key"),
        ("phases: {}\n", "must be a list"),
        ("phases:\n  - title: no id\n", "has no 'id'"),
        ("phases:\n  - id: P1\n    steps:\n      - title: no id\n", "has no 'id'"),
    ],
)
def test_structurally_wrong_steps_yaml_is_refused(program, capsys, content, fragment):
    program["steps"].write_text(content, encoding="utf-8")
    assert run(program, "--weekly", "--today", TODAY) == 2
    err = capsys.readouterr().err
    assert fragment in err
    assert "Traceback" not in err


def test_missing_template_gives_a_clean_error(program, capsys):
    rc = step_report.main(
        [
            "--scaffold",
            "P1-S1",
            "--today",
            TODAY,
            "--steps",
            str(program["steps"]),
            "--template",
            str(program["reports"] / "no-template.md"),
            "--reports-dir",
            str(program["reports"]),
        ]
    )
    assert rc == 2
    assert "does not exist" in capsys.readouterr().err


def test_the_real_template_carries_the_claude_md_evidence_package_verbatim():
    """The template must quote CLAUDE.md's evidence list word for word."""
    claude_md = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    block = claude_md.split("## Evidence package every task returns", 1)[1]
    block = block.split("Missing items", 1)[0]
    template = TEMPLATE.read_text(encoding="utf-8")
    for line in block.strip().splitlines():
        assert f"> {line}" in template, line
    assert "> Missing items ⇒ the work is NOT VERIFIED." in template
