"""Tests for the Run Pipeline v2 plan-adherence checker.

Offline, deterministic, no network, no sleeps (R-G6). Every fixture is synthetic
(R-S5): no real customer, lead or user data, and the phase text is invented for
the test rather than copied from a live account. No wall-clock value is compared,
so there is no clock to pin (M-69); the checker reads two files and compares text.

Run: python3 -m pytest tests/test_plan_adherence.py -q
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECKER = REPO_ROOT / "scripts/program/check_plan_adherence.py"

EXIT_CLEAN = 0
EXIT_DRIFT = 1
EXIT_INPUT = 2

# A two-phase synthetic plan of record in the real file's format. The "owner" here
# is a fictional one and the words are invented for the test.
PLAN = """# Synthetic plan of record

## Phase 1 — Pick a thing

- **Phase ID:** `P1`
- **Verbatim owner requirement:** `first ask me to pick a thing`

**Restatement.** A picker appears.

**Acceptance test.** A picker appears.

**Ambiguities.**

- `P1-A1` **ESCALATE TO OWNER** — how many things may be picked at once?
  `assumption_markers:` `multi-select`, `pick them all`
- `P1-A2` **RESOLVED IN REPO** — the route already exists.
  `assumption_markers:` `existing route`

## Phase 2 — Tell two people

- **Phase ID:** `P2`
- **Verbatim owner requirement:** `then tell two people what happen`

**Restatement.** Two people are told.

**Acceptance test.** Two people are told.

**Ambiguities.**

- `P2-A1` **ESCALATE TO OWNER** — one message or two?
  `assumption_markers:` `single message`
"""

CLEAN_STEPS = """program: synthetic
updated: "2026-01-01"
phases:
  - id: P1
    title: "Pick a thing"
    owner_requirement: "first ask me to pick a thing"
    status: not_started
    legal_gate: false
    blocked_by: ["owner must answer P1-A1: how many things may be picked"]
    steps:
      - id: P1.1
        title: "Add the picker"
        status: not_started
  - id: P2
    title: "Tell two people"
    owner_requirement: "then tell two people what happen"
    status: not_started
    legal_gate: false
    blocked_by: []
    steps:
      - id: P2.1
        title: "Send the notification"
        status: not_started
"""


def write(tmp_path: Path, plan: str | None = PLAN, steps: str | None = CLEAN_STEPS) -> tuple[Path, Path]:
    plan_path = tmp_path / "PLAN-OF-RECORD.md"
    steps_path = tmp_path / "STEPS.yaml"
    if plan is not None:
        plan_path.write_text(plan, encoding="utf-8")
    if steps is not None:
        steps_path.write_text(steps, encoding="utf-8")
    return plan_path, steps_path


def run(plan_path: Path, steps_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--plan", str(plan_path), "--steps", str(steps_path)],
        capture_output=True,
        text=True,
        check=False,
    )


class TestCleanCase:
    def test_a_faithful_steps_file_exits_zero(self, tmp_path: Path) -> None:
        result = run(*write(tmp_path))
        assert result.returncode == EXIT_CLEAN, result.stdout + result.stderr
        assert "No drift" in result.stdout

    def test_an_escalation_recorded_in_blocked_by_is_not_an_assumption(self, tmp_path: Path) -> None:
        """blocked_by naming the ambiguity is correct behaviour, not drift.

        Pins the real false positive found on 2026-12-13: a phase that REFUSED
        automated LinkedIn reading under R-L3, naming it in blocked_by, was
        reported as having ASSUMED LinkedIn.
        """
        steps = CLEAN_STEPS.replace(
            'blocked_by: ["owner must answer P1-A1: how many things may be picked"]',
            'blocked_by: ["owner must answer P1-A1: multi-select is not approved; pick them all is refused"]',
        )
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_CLEAN, result.stdout
        assert "assumed-scope" not in result.stdout


class TestDroppedScope:
    def test_a_phase_absent_from_steps_is_dropped_scope(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS.split("  - id: P2")[0]
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_DRIFT
        assert "[dropped-scope] P2" in result.stdout
        assert "no phase with this id" in result.stdout

    def test_a_phase_present_with_no_steps_is_dropped_scope(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS.replace(
            """    steps:
      - id: P2.1
        title: "Send the notification"
        status: not_started
""",
            "    steps: []\n",
        )
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_DRIFT
        assert "[dropped-scope] P2" in result.stdout
        assert "no steps" in result.stdout


class TestInventedScope:
    def test_a_phase_the_owner_never_asked_for_is_invented_scope(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS + """  - id: P99
    title: "A refactor nobody asked for"
    owner_requirement: "none"
    status: not_started
    legal_gate: false
    blocked_by: []
    steps:
      - id: P99.1
        title: "Rewrite everything"
        status: not_started
"""
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_DRIFT
        assert "[invented-scope] P99" in result.stdout
        assert "the owner asked for no such phase" in result.stdout

    def test_a_blocked_invented_phase_is_still_drift_and_is_reported_as_blocked(
        self, tmp_path: Path
    ) -> None:
        """A1 held its invented P0 at `blocked` pending the owner's approval.

        That must not clear the finding - invented scope sitting in the plan is
        drift until the owner approves the phase itself, and a status field an
        agent sets cannot un-flag the agent's own invention. But the finding has
        to describe the phase truthfully: before this, every invented phase was
        reported as "phase is being built", so a reader checking that one claim
        against a phase plainly marked `blocked` would have found the checker
        wrong about the only fact they verified, and dismissed a true finding.
        """
        steps = CLEAN_STEPS + """  - id: P99
    title: "A refactor nobody asked for"
    owner_requirement: "none"
    status: blocked
    legal_gate: false
    blocked_by: ["OWNER-DECISION: invented scope, nothing may start"]
    steps:
      - id: P99.1
        title: "Rewrite everything"
        status: blocked
"""
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_DRIFT
        assert "[invented-scope] P99" in result.stdout
        assert "'blocked'" in result.stdout
        assert "being built" not in result.stdout


class TestSilentParaphrase:
    def test_a_reworded_owner_requirement_is_caught(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS.replace(
            'owner_requirement: "then tell two people what happen"',
            'owner_requirement: "notify both stakeholders of what occurred"',
        )
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_DRIFT
        assert "[silent-paraphrase] P2" in result.stdout
        assert "then tell two people what happen" in result.stdout

    def test_tidying_the_owners_grammar_is_still_a_paraphrase(self, tmp_path: Path) -> None:
        """"what happen" -> "what happened" is one letter and is still drift."""
        steps = CLEAN_STEPS.replace(
            'owner_requirement: "then tell two people what happen"',
            'owner_requirement: "then tell two people what happened"',
        )
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_DRIFT
        assert "[silent-paraphrase] P2" in result.stdout

    def test_the_verbatim_words_may_carry_extra_context_around_them(self, tmp_path: Path) -> None:
        """Quoting the owner and adding context is allowed; replacing them is not."""
        steps = CLEAN_STEPS.replace(
            'owner_requirement: "then tell two people what happen"',
            'owner_requirement: "then tell two people what happen (owner + manager)"',
        )
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_CLEAN, result.stdout

    def test_reflowed_whitespace_is_not_a_paraphrase(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS.replace(
            'owner_requirement: "then tell two people what happen"',
            'owner_requirement: "then   tell two people\\n  what happen"',
        )
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_CLEAN, result.stdout


class TestAssumedScope:
    def test_answering_an_escalated_ambiguity_without_the_owner_is_drift(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS.replace(
            'title: "Add the picker"',
            'title: "Add the picker with multi-select"',
        )
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_DRIFT
        assert "[assumed-scope] P1 ambiguity P1-A1" in result.stdout
        assert "multi-select" in result.stdout

    def test_an_owner_answer_clears_the_assumption(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS.replace(
            'title: "Add the picker"',
            'title: "Add the picker with multi-select"',
        ) + """owner_answers:
  P1-A1:
    answer: "multi-select is approved"
    answered_by: owner
    date: "2026-01-02"
"""
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_CLEAN, result.stdout

    def test_an_agent_cannot_answer_on_the_owners_behalf(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS.replace(
            'title: "Add the picker"',
            'title: "Add the picker with multi-select"',
        ) + """owner_answers:
  P1-A1:
    answer: "multi-select is approved"
    answered_by: agent-A1
    date: "2026-01-02"
"""
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_DRIFT
        assert "[assumed-scope] P1 ambiguity P1-A1" in result.stdout

    def test_a_resolved_in_repo_ambiguity_is_not_escalated(self, tmp_path: Path) -> None:
        steps = CLEAN_STEPS.replace(
            'title: "Add the picker"',
            'title: "Add the picker on the existing route"',
        )
        result = run(*write(tmp_path, steps=steps))
        assert result.returncode == EXIT_CLEAN, result.stdout


class TestMissingInputs:
    def test_a_missing_plan_is_a_clean_error_not_a_traceback(self, tmp_path: Path) -> None:
        plan_path, steps_path = write(tmp_path, plan=None)
        result = run(plan_path, steps_path)
        assert result.returncode == EXIT_INPUT
        assert "Traceback" not in result.stderr
        assert "plan of record not found" in result.stderr

    def test_a_missing_steps_file_is_a_clean_error_not_a_traceback(self, tmp_path: Path) -> None:
        plan_path, steps_path = write(tmp_path, steps=None)
        result = run(plan_path, steps_path)
        assert result.returncode == EXIT_INPUT
        assert "Traceback" not in result.stderr
        assert "STEPS.yaml not found" in result.stderr

    def test_unparseable_yaml_is_a_clean_error(self, tmp_path: Path) -> None:
        result = run(*write(tmp_path, steps="phases: [this: is: not: yaml\n"))
        assert result.returncode == EXIT_INPUT
        assert "Traceback" not in result.stderr
        assert "not valid YAML" in result.stderr

    def test_steps_without_a_phases_list_is_a_clean_error(self, tmp_path: Path) -> None:
        result = run(*write(tmp_path, steps="program: synthetic\n"))
        assert result.returncode == EXIT_INPUT
        assert "no 'phases' list" in result.stderr

    def test_a_phase_with_no_id_is_a_clean_error(self, tmp_path: Path) -> None:
        result = run(*write(tmp_path, steps='phases:\n  - title: "nameless"\n'))
        assert result.returncode == EXIT_INPUT
        assert "no 'id'" in result.stderr

    @pytest.mark.parametrize("empty", ["", "   \n"])
    def test_an_empty_input_is_a_clean_error(self, tmp_path: Path, empty: str) -> None:
        result = run(*write(tmp_path, plan=empty))
        assert result.returncode == EXIT_INPUT
        assert "is empty" in result.stderr


class TestTheRealPlanOfRecord:
    """The live plan of record must stay machine-readable and complete."""

    LIVE_PLAN = REPO_ROOT / "docs/program/run-pipeline-v2/PLAN-OF-RECORD.md"

    def test_it_parses_into_exactly_fourteen_phases(self) -> None:
        sys.path.insert(0, str(REPO_ROOT / "scripts/program"))
        try:
            import check_plan_adherence as checker
        finally:
            sys.path.pop(0)
        phases = checker.load_plan(self.LIVE_PLAN)
        assert len(phases) == 14
        assert [p.pid for p in phases] == [f"P{n}" for n in range(1, 15)]
        for phase in phases:
            assert phase.verbatim.strip(), f"{phase.pid} has no verbatim owner requirement"

    def test_every_phase_carries_at_least_one_escalation_or_resolution(self) -> None:
        sys.path.insert(0, str(REPO_ROOT / "scripts/program"))
        try:
            import check_plan_adherence as checker
        finally:
            sys.path.pop(0)
        for phase in checker.load_plan(self.LIVE_PLAN):
            assert phase.ambiguities, f"{phase.pid} records no ambiguities at all"
