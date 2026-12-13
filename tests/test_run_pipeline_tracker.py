"""Tests for scripts/program/update_tracker.py (the Run Pipeline v2 tracker).

Offline and deterministic (R-G6): no network, no sleeps, no shared state, no
order dependence. Every clock the assertions compare against is pinned by the
test itself via --today (M-69: a test with a fixed clock must pin every
timestamp it compares, never let the system supply one). All data is synthetic
(R-S5).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "program" / "update_tracker.py"

# The script lives outside any package, so load it by path rather than import.
_spec = importlib.util.spec_from_file_location("update_tracker_under_test", SCRIPT)
assert _spec and _spec.loader
tracker = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = tracker
_spec.loader.exec_module(tracker)

PINNED_TODAY = "2026-01-15"


def _steps_doc(phases: list[dict]) -> dict:
    return {"program": "run-pipeline-v2", "updated": "2026-01-10", "phases": phases}


def _step(step_id: str, status: str = "not_started", **over) -> dict:
    step = {
        "id": step_id,
        "title": f"Step {step_id}",
        "status": status,
        "files": [],
        "tests": [],
        "rules": [],
        "acceptance": f"Acceptance for {step_id}",
        "estimate_lines": 0,
        "evidence": "",
        "agent": "",
        "completed": "",
    }
    step.update(over)
    return step


def _phase(phase_id: str, steps: list[dict], **over) -> dict:
    phase = {
        "id": phase_id,
        "title": f"Phase {phase_id}",
        "owner_requirement": f"Owner wants {phase_id}",
        "status": "not_started",
        "legal_gate": False,
        "blocked_by": [],
        "steps": steps,
    }
    phase.update(over)
    return phase


@pytest.fixture()
def program(tmp_path: Path):
    """A writable, isolated STEPS.yaml + TRACKER.md pair."""

    class Program:
        def __init__(self) -> None:
            self.steps = tmp_path / "STEPS.yaml"
            self.tracker = tmp_path / "TRACKER.md"

        def write(self, doc) -> None:
            if isinstance(doc, str):
                self.steps.write_text(doc, encoding="utf-8")
            else:
                self.steps.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")

        def run(self, *argv: str) -> int:
            return tracker.main(
                ["--steps", str(self.steps), "--tracker", str(self.tracker), *argv]
            )

        def read(self) -> str:
            return self.tracker.read_text(encoding="utf-8")

        def reload(self) -> dict:
            return yaml.safe_load(self.steps.read_text(encoding="utf-8"))

    return Program()


# --------------------------------------------------------------------------
# Generation
# --------------------------------------------------------------------------


def test_generates_every_required_section(program):
    program.write(
        _steps_doc(
            [
                _phase(
                    "P1",
                    [
                        _step("P1.1", "shipped", evidence="PR #1, 12 tests, exit 0"),
                        _step("P1.2", "in_progress"),
                    ],
                    status="in_progress",
                    legal_gate=True,
                ),
                _phase("P2", [_step("P2.1")], blocked_by=["P1"]),
            ]
        )
    )
    assert program.run() == 0
    text = program.read()

    for heading in (
        "# Run Pipeline v2 — Tracker",
        "## Progress",
        "## Phases",
        "## Steps",
        "## BLOCKED",
        "## CLAIMED WITHOUT EVIDENCE",
        "## NEXT 5 STEPS",
    ):
        assert heading in text, heading

    assert "DO NOT EDIT BY HAND" in text
    assert "Generated:" in text
    assert "STEPS.yaml sha256: `" in text
    # per-phase table carries done/total, blocked-by and the legal-gate flag
    assert "| P1 | Phase P1 | in progress | 1/2 | — | YES |" in text
    assert "| P2 | Phase P2 | not started | 0/1 | P1 | no |" in text
    # the full step table carries evidence
    assert "PR #1, 12 tests, exit 0" in text


def test_hash_in_header_is_the_hash_of_steps_yaml(program):
    import hashlib

    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run() == 0
    digest = hashlib.sha256(program.steps.read_bytes()).hexdigest()
    assert f"STEPS.yaml sha256: `{digest}`" in program.read()


def test_only_the_timestamp_line_is_volatile(program):
    program.write(_steps_doc([_phase("P1", [_step("P1.1", "built")])]))
    assert program.run() == 0
    first = program.read()
    assert program.run() == 0
    second = program.read()
    assert tracker.mask_volatile(first) == tracker.mask_volatile(second)
    volatile = [
        line for line in first.splitlines() if line.startswith(tracker.GENERATED_PREFIX)
    ]
    assert len(volatile) == 1


# --------------------------------------------------------------------------
# Percentage maths — computed from `status` alone, shipped over TOTAL
# --------------------------------------------------------------------------


def test_percentage_is_of_steps_shipped_not_steps_touched(program):
    # 1 shipped, 1 verified, 1 built, 1 in_progress => 25.0%, not 100%.
    program.write(
        _steps_doc(
            [
                _phase(
                    "P1",
                    [
                        _step("P1.1", "shipped", evidence="e"),
                        _step("P1.2", "verified", evidence="e"),
                        _step("P1.3", "built"),
                        _step("P1.4", "in_progress"),
                    ],
                )
            ]
        )
    )
    data, _ = tracker.load_steps(program.steps)
    assert tracker.total_steps(data) == 4
    assert tracker.shipped_percent(data) == 25.0
    assert tracker.tally(data) == {
        "shipped": 1,
        "verified": 1,
        "built": 1,
        "in_progress": 1,
        "blocked": 0,
        "not_started": 0,
    }
    assert program.run() == 0
    assert "**1 of 4 steps shipped (25.0%).**" in program.read()


def test_percentage_denominator_includes_untouched_steps(program):
    """shipped / ALL steps, never shipped / steps-we-have-got-round-to.

    1 shipped beside 3 not_started is 25%: a program that reported 100% here
    would be measuring its own activity, not the owner's progress.
    """
    program.write(
        _steps_doc(
            [
                _phase(
                    "P1",
                    [
                        _step("P1.1", "shipped", evidence="e"),
                        _step("P1.2"),
                        _step("P1.3"),
                        _step("P1.4"),
                    ],
                )
            ]
        )
    )
    data, _ = tracker.load_steps(program.steps)
    assert tracker.shipped_percent(data) == 25.0
    assert program.run() == 0
    assert "**1 of 4 steps shipped (25.0%).**" in program.read()


def test_zero_steps_is_zero_percent_and_does_not_divide_by_zero(program):
    program.write(_steps_doc([_phase("P1", [])]))
    data, _ = tracker.load_steps(program.steps)
    assert tracker.total_steps(data) == 0
    assert tracker.shipped_percent(data) == 0.0
    assert program.run() == 0
    assert "**0 of 0 steps shipped (0.0%).**" in program.read()


def test_no_phases_at_all_still_renders(program):
    program.write(_steps_doc([]))
    assert program.run() == 0
    text = program.read()
    assert "**0 of 0 steps shipped (0.0%).**" in text
    assert "no phases in STEPS.yaml" in text


# --------------------------------------------------------------------------
# CLAIMED WITHOUT EVIDENCE — the owner's anti-bullshit control
# --------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["verified", "shipped"])
def test_claim_without_evidence_is_listed_and_counted(program, status):
    program.write(
        _steps_doc(
            [
                _phase(
                    "P1",
                    [
                        _step("P1.1", status, evidence="", agent="A9"),
                        _step("P1.2", status, evidence="PR #2, exit 0"),
                    ],
                )
            ]
        )
    )
    data, _ = tracker.load_steps(program.steps)
    flagged = tracker.claimed_without_evidence(data)
    assert [s["id"] for _p, s in flagged] == ["P1.1"]

    assert program.run() == 0
    text = program.read()
    assert "Claimed without evidence: **1**" in text  # counted in the header
    section = text.split("## CLAIMED WITHOUT EVIDENCE")[1].split("## NEXT 5 STEPS")[0]
    assert "P1.1" in section
    assert "A9" in section
    assert "P1.2" not in section  # the one with evidence is not flagged


def test_whitespace_only_evidence_still_counts_as_no_evidence(program):
    program.write(_steps_doc([_phase("P1", [_step("P1.1", "shipped", evidence="   ")])]))
    data, _ = tracker.load_steps(program.steps)
    assert len(tracker.claimed_without_evidence(data)) == 1


def test_clean_program_says_so(program):
    program.write(_steps_doc([_phase("P1", [_step("P1.1", "shipped", evidence="PR #3")])]))
    assert program.run() == 0
    text = program.read()
    assert "Claimed without evidence: **0**" in text
    assert "None. Every verified or shipped step carries evidence." in text


def test_unstarted_steps_are_not_claims(program):
    program.write(
        _steps_doc([_phase("P1", [_step("P1.1", "built"), _step("P1.2", "in_progress")])])
    )
    data, _ = tracker.load_steps(program.steps)
    assert tracker.claimed_without_evidence(data) == []


# --------------------------------------------------------------------------
# BLOCKED and NEXT 5
# --------------------------------------------------------------------------


def test_blocked_section_names_the_blocker(program):
    program.write(
        _steps_doc(
            [
                _phase("P1", [_step("P1.1", "shipped", evidence="e")]),
                _phase("P2", [_step("P2.1", "blocked")], blocked_by=["P1", "legal review"]),
            ]
        )
    )
    assert program.run() == 0
    section = program.read().split("## BLOCKED")[1].split("## CLAIMED WITHOUT EVIDENCE")[0]
    assert "P2.1" in section
    assert "P1, legal review" in section


def test_blocked_step_with_no_recorded_blocker_says_so(program):
    program.write(_steps_doc([_phase("P1", [_step("P1.1", "blocked")])]))
    assert program.run() == 0
    section = program.read().split("## BLOCKED")[1].split("## CLAIMED WITHOUT EVIDENCE")[0]
    assert "not recorded in STEPS.yaml" in section


def test_next_five_are_unblocked_not_started_in_order(program):
    program.write(
        _steps_doc(
            [
                _phase(
                    "P1",
                    [
                        _step("P1.1", "shipped", evidence="e"),
                        _step("P1.2"),
                        _step("P1.3"),
                        _step("P1.4"),
                        _step("P1.5"),
                        _step("P1.6"),
                        _step("P1.7"),
                    ],
                ),
                # waiting on P1, which is not verified/shipped => excluded
                _phase("P2", [_step("P2.1")], blocked_by=["P1"]),
            ]
        )
    )
    data, _ = tracker.load_steps(program.steps)
    assert [s["id"] for _p, s in tracker.next_steps(data)] == [
        "P1.2",
        "P1.3",
        "P1.4",
        "P1.5",
        "P1.6",
    ]
    assert program.run() == 0
    section = program.read().split("## NEXT 5 STEPS")[1]
    assert "P2.1" not in section


def test_next_five_includes_a_phase_whose_blocker_is_done(program):
    program.write(
        _steps_doc(
            [
                _phase("P1", [_step("P1.1", "shipped", evidence="e")], status="shipped"),
                _phase("P2", [_step("P2.1")], blocked_by=["P1"]),
            ]
        )
    )
    data, _ = tracker.load_steps(program.steps)
    assert [s["id"] for _p, s in tracker.next_steps(data)] == ["P2.1"]


def test_next_five_empty_when_nothing_queued(program):
    program.write(_steps_doc([_phase("P1", [_step("P1.1", "built")])]))
    assert program.run() == 0
    assert "Nothing queued" in program.read().split("## NEXT 5 STEPS")[1]


# --------------------------------------------------------------------------
# --check
# --------------------------------------------------------------------------


def test_check_passes_on_a_fresh_tracker(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run() == 0
    capsys.readouterr()
    assert program.run("--check") == 0
    assert "current" in capsys.readouterr().out


def test_check_fails_with_a_diff_when_steps_moved_on(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run() == 0
    program.write(_steps_doc([_phase("P1", [_step("P1.1", "shipped", evidence="PR #4")])]))
    capsys.readouterr()
    assert program.run("--check") == 1
    err = capsys.readouterr().err
    assert "STALE" in err
    assert "---" in err and "+++" in err  # a unified diff, not just a verdict


def test_check_fails_when_the_tracker_was_hand_edited(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run() == 0
    program.tracker.write_text(
        program.read().replace("0 of 1 steps shipped", "1 of 1 steps shipped"),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert program.run("--check") == 1
    assert "STALE" in capsys.readouterr().err


def test_check_fails_when_the_tracker_is_missing(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run("--check") == 1
    assert "STALE" in capsys.readouterr().err


# --------------------------------------------------------------------------
# --set
# --------------------------------------------------------------------------


def test_set_rejects_an_unknown_step_id(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run("--set", "P9.9", "built") == 1
    err = capsys.readouterr().err
    assert "No step with id 'P9.9'" in err
    assert "P1.1" in err  # tells the owner what the ids actually are
    assert not program.tracker.exists()


def test_set_rejects_an_invalid_status(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run("--set", "P1.1", "nearly_done") == 1
    err = capsys.readouterr().err
    assert "not a valid status" in err
    assert program.reload()["phases"][0]["steps"][0]["status"] == "not_started"


@pytest.mark.parametrize("status", ["verified", "shipped"])
def test_set_refuses_a_claim_with_no_evidence(program, capsys, status):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run("--set", "P1.1", status) == 1
    assert "Refusing to set P1.1" in capsys.readouterr().err
    assert program.reload()["phases"][0]["steps"][0]["status"] == "not_started"


@pytest.mark.parametrize("status", ["verified", "shipped"])
def test_set_stamps_completed_with_the_given_date(program, status):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert (
        program.run(
            "--set",
            "P1.1",
            status,
            "--evidence",
            "pytest tests/test_x.py -q -> exit 0, 12 passed",
            "--agent",
            "A2",
            "--today",
            PINNED_TODAY,
        )
        == 0
    )
    step = program.reload()["phases"][0]["steps"][0]
    assert step["status"] == status
    assert step["completed"] == PINNED_TODAY
    assert step["agent"] == "A2"
    assert "exit 0" in step["evidence"]
    # and the tracker was regenerated in the same run
    assert PINNED_TODAY in program.read()
    assert program.run("--check") == 0


def test_set_to_a_non_claim_status_does_not_stamp_completed(program):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run("--set", "P1.1", "in_progress", "--today", PINNED_TODAY) == 0
    step = program.reload()["phases"][0]["steps"][0]
    assert step["status"] == "in_progress"
    assert step["completed"] == ""


def test_set_keeps_existing_evidence_when_none_is_passed(program):
    program.write(
        _steps_doc([_phase("P1", [_step("P1.1", "verified", evidence="PR #5, exit 0")])])
    )
    assert program.run("--set", "P1.1", "shipped", "--today", PINNED_TODAY) == 0
    assert program.reload()["phases"][0]["steps"][0]["evidence"] == "PR #5, exit 0"


def test_check_and_set_cannot_be_combined(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1")])]))
    assert program.run("--check", "--set", "P1.1", "built") == 1
    assert "cannot be combined" in capsys.readouterr().err


# --------------------------------------------------------------------------
# Bad input: a clear message and a non-zero exit, never a traceback
# --------------------------------------------------------------------------


def test_missing_steps_yaml_is_a_clear_error(program, capsys):
    assert program.run() == 1
    err = capsys.readouterr().err
    assert err.startswith("ERROR: STEPS.yaml not found")
    assert "Traceback" not in err


def test_malformed_yaml_is_a_clear_error(program, capsys):
    program.write("phases: [unclosed\n  - nope: :\n")
    assert program.run() == 1
    err = capsys.readouterr().err
    assert err.startswith("ERROR:")
    assert "not valid YAML" in err
    assert "Traceback" not in err


def test_empty_steps_yaml_is_a_clear_error(program, capsys):
    program.write("")
    assert program.run() == 1
    assert "is empty" in capsys.readouterr().err


def test_steps_yaml_without_phases_is_a_clear_error(program, capsys):
    program.write("program: run-pipeline-v2\nupdated: '2026-01-10'\n")
    assert program.run() == 1
    assert "has no 'phases' key" in capsys.readouterr().err


def test_a_step_with_an_unknown_status_is_refused(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1", "almost")])]))
    assert program.run() == 1
    err = capsys.readouterr().err
    assert "P1.1" in err
    assert "not one of" in err


def test_a_phase_missing_a_title_is_refused(program, capsys):
    phase = _phase("P1", [_step("P1.1")])
    phase["title"] = ""
    program.write(_steps_doc([phase]))
    assert program.run() == 1
    assert "missing a non-empty 'title'" in capsys.readouterr().err


def test_duplicate_step_ids_are_refused(program, capsys):
    program.write(_steps_doc([_phase("P1", [_step("P1.1"), _step("P1.1")])]))
    assert program.run() == 1
    assert "duplicate step id 'P1.1'" in capsys.readouterr().err


def test_a_pipe_in_a_title_cannot_break_the_table(program):
    program.write(_steps_doc([_phase("P1", [_step("P1.1", title="a | b")])]))
    assert program.run() == 0
    assert "a \\| b" in program.read()


def test_the_real_steps_file_if_present_generates(program):
    """If A1's STEPS.yaml is on disk it must satisfy the schema this reads."""
    real = tracker.DEFAULT_STEPS
    if not real.exists():
        pytest.skip("STEPS.yaml not written yet (agent A1 owns it)")
    data, digest = tracker.load_steps(real)
    out = tracker.render(data, digest, "2026-01-15T00:00:00Z")
    assert "## CLAIMED WITHOUT EVIDENCE" in out
