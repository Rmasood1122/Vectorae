"""The release-gate adapter must NAME every failing test (GAP-GATE-08).

`evals/run_evals.py` runs pytest with capture_output=True on purpose -- a
gating signal must never cross a pipe -- and reports rates. So when
full_suite_pass_rate came back 0.999935 on PRs #464/#466/#467, that was one
red test in 15,497 with NO name anywhere: pytest's output was captured and
discarded, and the junit file died with the CI runner. Diagnosing it took
hours and a shallow clone.

These tests pin the two things that fix it: the adapter turns a junit
classname into an id that can be pasted straight back into pytest, and it
prints one line per failing or errored test. Offline, no network, no model.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _adapter():
    spec = importlib.util.spec_from_file_location(
        "run_evals_under_test", REPO / "evals/run_evals.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


run_evals = _adapter()


def case(file: str, name: str, status: str = "failed") -> dict:
    return {"file": file, "name": name, "status": status}


class TestTheIdCanBePastedBackIntoPytest:
    def test_a_class_based_test_keeps_its_class(self):
        got = run_evals.pytest_id(
            case("tests/test_run_evals_naming/TestTheIdCanBePastedBackIntoPytest",
                 "test_a_class_based_test_keeps_its_class"))
        assert got == ("tests/test_run_evals_naming.py::"
                       "TestTheIdCanBePastedBackIntoPytest::"
                       "test_a_class_based_test_keeps_its_class")

    def test_a_module_level_test_has_no_class_segment(self):
        got = run_evals.pytest_id(case("tests/test_run_evals_naming", "test_x"))
        assert got == "tests/test_run_evals_naming.py::test_x"

    def test_an_unresolvable_classname_is_reported_as_is_not_guessed(self):
        got = run_evals.pytest_id(case("tests/no_such_module/Klass", "test_y"))
        assert got == "tests/no_such_module/Klass::test_y"

    def test_pytest_really_collects_the_id_it_produces(self):
        """The point of the whole change: the printed line must RUN."""
        test_id = run_evals.pytest_id(
            case("tests/test_run_evals_naming/TestTheIdCanBePastedBackIntoPytest",
                 "test_a_module_level_test_has_no_class_segment"))
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q", test_id],
            cwd=REPO, capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "1 test" in r.stdout or "1 tests" in r.stdout, r.stdout


class TestEveryRedTestIsNamed:
    def test_failed_and_errored_are_named_and_the_rest_are_not(self):
        cases = [
            case("tests/test_run_evals_naming", "test_a", "passed"),
            case("tests/test_run_evals_naming", "test_b", "skipped"),
            case("tests/test_run_evals_naming", "test_c", "failed"),
            case("tests/test_run_evals_naming", "test_d", "error"),
        ]
        got = run_evals.failing_ids(cases)
        assert got == ["tests/test_run_evals_naming.py::test_c",
                       "tests/test_run_evals_naming.py::test_d"]

    def test_a_green_run_names_nothing(self):
        assert run_evals.failing_ids(
            [case("tests/test_run_evals_naming", "test_a", "passed")]) == []

    def test_a_flood_is_capped_and_says_how_many_it_left_out(self):
        cases = [case("tests/test_run_evals_naming", f"test_{i}") for i in range(30)]
        got = run_evals.failing_ids(cases, limit=25)
        assert len(got) == 26
        assert got[-1] == "... and 5 more"

    @pytest.mark.parametrize("status", ["failed", "error"])
    def test_one_red_test_in_a_large_green_suite_is_still_named(self, status):
        """The measured shape: 0.999935 == 1 of 15,497."""
        cases = ([case("tests/test_run_evals_naming", f"test_{i}", "passed")
                  for i in range(15_496)]
                 + [case("tests/test_run_evals_naming", "test_the_one", status)])
        assert run_evals.failing_ids(cases) == [
            "tests/test_run_evals_naming.py::test_the_one"]
