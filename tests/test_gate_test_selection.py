"""GAP-GATE-07: the quick gate must not silently skip the diff's own tests.

`select_tests` ended with `sorted(selected)[:MAX_SELECTED_TEST_FILES]`, an
ALPHABETICAL cut. On a diff touching a widely-imported module the importer
sweep returns far more than the cap, so the cut landed before the author's own
new test files and the gate printed an unqualified PASS for work it had never
run. Measured on the Microsoft 365 send branch, 2026-12-10: 179 files selected,
119 dropped, four of the five test files IN THE DIFF among them -- including
tests/test_plumbing.py and tests/test_sender_account_priority.py, the two
suites that cover what that branch changed.

Two rules are asserted here: a changed test file is never dropped, and what the
cap does leave out is reported rather than swallowed.
"""

from __future__ import annotations

import sys
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "scripts" / "gate"
if str(GATE) not in sys.path:
    sys.path.insert(0, str(GATE))

import quick_gate  # noqa: E402


def _repo(tmp_path: Path, importer_count: int, changed_tests: list[str]) -> Path:
    """A tree whose importer sweep finds `importer_count` files, named so that
    they sort BEFORE any of `changed_tests` -- the shape that hid the bug."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "evals").mkdir()
    (tmp_path / "evals" / "compliance_testset.yaml").write_text(
        "files:\n  - tests/test_sealed.py\n", encoding="utf-8")
    (tmp_path / "tests" / "test_sealed.py").write_text("", encoding="utf-8")
    for i in range(importer_count):
        (tmp_path / "tests" / f"test_aaa_{i:03d}.py").write_text(
            "from app.services import foo\n", encoding="utf-8")
    for name in changed_tests:
        (tmp_path / "tests" / Path(name).name).write_text("", encoding="utf-8")
    return tmp_path


class TestAChangedTestFileIsNeverDropped:
    def test_the_diffs_own_test_file_survives_the_cap(self, tmp_path):
        """The defect: zzz sorts last, so the alphabetical cut ate it."""
        root = _repo(tmp_path, importer_count=200, changed_tests=["tests/test_zzz_new.py"])
        kept, dropped = quick_gate.select_tests_with_dropped(
            root, ["app/services/foo.py", "tests/test_zzz_new.py"])
        assert "tests/test_zzz_new.py" in kept
        assert "tests/test_zzz_new.py" not in dropped

    def test_the_public_entry_point_keeps_it_too(self, tmp_path):
        """The defect through select_tests itself -- this is what the gate calls,
        and on the unfixed code it returns 60 files with the author's own
        test file absent and no warning anywhere."""
        root = _repo(tmp_path, importer_count=200, changed_tests=["tests/test_zzz_new.py"])
        assert "tests/test_zzz_new.py" in quick_gate.select_tests(
            root, ["app/services/foo.py", "tests/test_zzz_new.py"])

    def test_every_changed_test_file_survives(self, tmp_path):
        changed = [f"tests/test_zzz_{i}.py" for i in range(5)]
        root = _repo(tmp_path, importer_count=200, changed_tests=changed)
        kept, _ = quick_gate.select_tests_with_dropped(root, ["app/services/foo.py", *changed])
        assert set(changed) <= set(kept)

    def test_changed_test_files_are_kept_even_past_the_cap(self, tmp_path):
        """More changed test files than the cap: the author's tests still win."""
        changed = [f"tests/test_zzz_{i:03d}.py"
                   for i in range(quick_gate.MAX_SELECTED_TEST_FILES + 10)]
        root = _repo(tmp_path, importer_count=50, changed_tests=changed)
        kept, _ = quick_gate.select_tests_with_dropped(root, ["app/services/foo.py", *changed])
        assert set(changed) <= set(kept)


class TestTheSweepIsRankedByRelevance:
    def test_the_suite_named_after_a_changed_module_beats_the_alphabet(self, tmp_path):
        """tests/test_plumbing.py covers app/integrations/plumbing.py, and sorts
        after 200 test_aaa_* importers. An alphabetical cut dropped it on the
        very branch that found GAP-GATE-07, while the gate reported PASS."""
        root = _repo(tmp_path, importer_count=200, changed_tests=[])
        (root / "tests" / "test_plumbing.py").write_text(
            "from app.integrations import plumbing\n", encoding="utf-8")
        kept, dropped = quick_gate.select_tests_with_dropped(
            root, ["app/integrations/plumbing.py", "app/services/foo.py"])
        assert "tests/test_plumbing.py" in kept
        assert "tests/test_plumbing.py" not in dropped

    def test_an_unrelated_importer_does_not_get_that_priority(self, tmp_path):
        """Control: the rule is name affinity, not "keep whatever I like"."""
        root = _repo(tmp_path, importer_count=200, changed_tests=[])
        (root / "tests" / "test_zzz_unrelated.py").write_text(
            "from app.services import foo\n", encoding="utf-8")
        kept, dropped = quick_gate.select_tests_with_dropped(
            root, ["app/integrations/plumbing.py", "app/services/foo.py"])
        assert "tests/test_zzz_unrelated.py" in dropped
        assert "tests/test_zzz_unrelated.py" not in kept


class TestADeletedTestFileIsNotPinned:
    def test_a_test_file_the_diff_deleted_is_not_handed_to_pytest(self, tmp_path):
        """Pinning a path that is no longer on disk errors the whole tests step,
        so a deletion must not be pinned. Found while building the pinning rule."""
        root = _repo(tmp_path, importer_count=3, changed_tests=[])
        kept, dropped = quick_gate.select_tests_with_dropped(
            root, ["app/services/foo.py", "tests/test_deleted.py"])
        assert "tests/test_deleted.py" not in kept
        assert all((root / k).exists() for k in kept)


class TestTheCapIsReported:
    def test_what_the_cap_leaves_out_is_returned(self, tmp_path):
        root = _repo(tmp_path, importer_count=200, changed_tests=["tests/test_zzz_new.py"])
        kept, dropped = quick_gate.select_tests_with_dropped(
            root, ["app/services/foo.py", "tests/test_zzz_new.py"])
        assert dropped, "the cap dropped files and said nothing"
        assert len(dropped) == 200 - (quick_gate.MAX_SELECTED_TEST_FILES - 1)
        assert not (set(kept) & set(dropped))

    def test_nothing_is_reported_dropped_when_everything_fits(self, tmp_path):
        root = _repo(tmp_path, importer_count=3, changed_tests=["tests/test_zzz_new.py"])
        kept, dropped = quick_gate.select_tests_with_dropped(
            root, ["app/services/foo.py", "tests/test_zzz_new.py"])
        assert dropped == []
        assert len(kept) == 3 + 1 + 1  # importers + changed + sealed

    def test_a_sealed_file_past_the_cap_is_not_called_dropped(self, tmp_path):
        """Sealed files are appended after the cap, so they always run."""
        root = _repo(tmp_path, importer_count=200, changed_tests=[])
        (root / "evals" / "compliance_testset.yaml").write_text(
            "files:\n  - tests/test_aaa_199.py\n", encoding="utf-8")
        kept, dropped = quick_gate.select_tests_with_dropped(root, ["app/services/foo.py"])
        assert "tests/test_aaa_199.py" in kept
        assert "tests/test_aaa_199.py" not in dropped


class TestTheCapStillBoundsTheSweep:
    def test_the_importer_sweep_is_still_capped(self, tmp_path):
        """The cap exists for runtime; this change must not remove it."""
        root = _repo(tmp_path, importer_count=200, changed_tests=[])
        kept, dropped = quick_gate.select_tests_with_dropped(root, ["app/services/foo.py"])
        importers = [p for p in kept if "test_aaa_" in p]
        assert len(importers) == quick_gate.MAX_SELECTED_TEST_FILES
        assert len(dropped) == 200 - quick_gate.MAX_SELECTED_TEST_FILES


class TestTheOldEntryPointIsUnchanged:
    def test_select_tests_returns_the_kept_list(self, tmp_path):
        root = _repo(tmp_path, importer_count=200, changed_tests=["tests/test_zzz_new.py"])
        changed = ["app/services/foo.py", "tests/test_zzz_new.py"]
        assert quick_gate.select_tests(root, changed) == \
            quick_gate.select_tests_with_dropped(root, changed)[0]
