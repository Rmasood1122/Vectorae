"""Guards that keep docs honest about the code they cite.

Two independent checks, both offline:

1. Every `path:line` citation in the LIVE agent-facing docs resolves
   (scripts/agent/check_doc_citations.py). M-64: PR #260 broke its own
   gap-register pointers by adding 15 lines to a file those pointers cited,
   and nothing caught it.
2. Every operation marked `deprecated=True` is listed in the deprecated-
   operations table in API_CONTRACTS.md, so a removal date cannot be forgotten
   (API_CONTRACTS.md section 7 requires the date in MEMORY.md).

Each check is paired with a test that plants a fault and proves the check
fails on it: a guard nobody has seen fire is not a guard.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "agent" / "check_doc_citations.py"


def _load(monkeypatch=None, root: Path | None = None, docs: list[str] | None = None):
    spec = importlib.util.spec_from_file_location("check_doc_citations", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if root is not None:
        mod.ROOT = root
    if docs is not None:
        mod.DOCS = docs
    return mod


# ── 1. the real repo passes ────────────────────────────────────────────────

def test_every_citation_in_the_agent_facing_docs_resolves():
    mod = _load()
    errors = mod.check()
    assert errors == [], "unresolved citations:\n  " + "\n  ".join(errors)


def test_the_checker_actually_reads_something():
    """A checker that silently matches nothing would also report success."""
    mod = _load()
    total = 0
    for doc in mod.DOCS:
        f = mod.ROOT / doc
        if f.is_file():
            total += len(mod.CITE.findall(f.read_text(encoding="utf-8", errors="replace")))
    assert total > 50, f"expected the agent docs to carry many citations, found {total}"


# ── 2. seen-it-fire: the checker catches each failure mode ─────────────────

def _planted(tmp_path: Path, citation: str) -> list[str]:
    (tmp_path / "app").mkdir(parents=True, exist_ok=True)
    (tmp_path / "app" / "real.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (tmp_path / "NOTES.md").write_text(f"see {citation} for detail\n", encoding="utf-8")
    return _load(root=tmp_path, docs=["NOTES.md"]).check()


def test_checker_catches_a_citation_to_a_file_that_does_not_exist(tmp_path):
    errors = _planted(tmp_path, "app/deleted_module.py:12")
    assert len(errors) == 1 and "no such file" in errors[0], errors


def test_checker_catches_a_line_past_the_end_of_the_file(tmp_path):
    """The #260 failure mode: the file still exists, the line no longer does."""
    errors = _planted(tmp_path, "app/real.py:99")
    assert len(errors) == 1 and "has 3 lines" in errors[0], errors


def test_checker_catches_a_range_whose_end_overshoots(tmp_path):
    errors = _planted(tmp_path, "app/real.py:2-40")
    assert len(errors) == 1 and "has 3 lines" in errors[0], errors


def test_checker_accepts_a_citation_that_resolves(tmp_path):
    assert _planted(tmp_path, "app/real.py:2") == []


def test_checker_reports_a_doc_it_cannot_read(tmp_path):
    errors = _load(root=tmp_path, docs=["NOPE.md"]).check()
    assert len(errors) == 1 and "missing" in errors[0]


def _planted_src(tmp_path: Path, src: str, citation: str) -> list[str]:
    (tmp_path / "app").mkdir(parents=True, exist_ok=True)
    (tmp_path / "app" / "mod.py").write_text(src, encoding="utf-8")
    (tmp_path / "NOTES.md").write_text(f"see {citation}\n", encoding="utf-8")
    return _load(root=tmp_path, docs=["NOTES.md"]).check()


# The #260 shape: the cited line still exists, but the code moved and left a
# closing brace or a blank line behind. Checks 1 and 2 cannot see this.
DRIFTED = "def f():\n    call_me()\n    if x:\n        go()\n}\n\nafter\n"


def test_checker_catches_a_citation_that_drifted_onto_a_closing_brace(tmp_path):
    errors = _planted_src(tmp_path, DRIFTED, "app/mod.py:5")
    assert len(errors) == 1 and "blank or structural" in errors[0], errors


def test_checker_catches_a_citation_that_drifted_onto_a_blank_line(tmp_path):
    errors = _planted_src(tmp_path, DRIFTED, "app/mod.py:6")
    assert len(errors) == 1 and "blank or structural" in errors[0], errors


def test_a_citation_onto_real_code_is_accepted(tmp_path):
    assert _planted_src(tmp_path, DRIFTED, "app/mod.py:2") == []


def test_the_structural_rule_is_what_catches_real_drift(tmp_path):
    """Guard the guard: line 5 is IN RANGE, so only rule 3 can catch it.

    This is the exact gap that let #260 through -- its drifted citations all
    stayed inside the file."""
    mod = _load(root=tmp_path, docs=["NOTES.md"])
    (tmp_path / "app").mkdir(parents=True, exist_ok=True)
    (tmp_path / "app" / "mod.py").write_text(DRIFTED, encoding="utf-8")
    (tmp_path / "NOTES.md").write_text("see app/mod.py:5\n", encoding="utf-8")
    n = len((tmp_path / "app" / "mod.py").read_text().splitlines())
    assert 5 <= n, "the planted citation must be in range, or this proves nothing"
    assert mod.check(), "a drifted-but-in-range citation must still be caught"


# -- anchored citations: the only exact rule --------------------------------

ANCHORED = "a\nb\ndef target_symbol():\n    pass\ne\nf\ng\nh\ni\nj\nk\nl\nm\n"


def test_anchor_accepted_when_the_symbol_is_at_the_cited_line(tmp_path):
    assert _planted_src(tmp_path, ANCHORED, "app/mod.py:3 (target_symbol)") == []


def test_anchor_accepted_within_the_window(tmp_path):
    assert _planted_src(tmp_path, ANCHORED, "app/mod.py:7 (target_symbol)") == []


def test_anchor_rejected_once_the_symbol_moves_out_of_the_window(tmp_path):
    errors = _planted_src(tmp_path, ANCHORED, "app/mod.py:13 (target_symbol)")
    assert len(errors) == 1 and "is not within" in errors[0], errors


def test_anchor_rejected_when_the_symbol_is_absent(tmp_path):
    errors = _planted_src(tmp_path, ANCHORED, "app/mod.py:3 (gone_symbol)")
    assert len(errors) == 1 and "is not within" in errors[0], errors


# These docs write citations as `path:line`, so the closing backtick lands
# between the line number and the anchor. The anchor group must tolerate it:
# an anchor that is silently unparsed is worse than no anchor, because M-33
# tells agents to rely on the anchored form as the exact rule.
# Reported as Major on PR #262 and reproduced before fixing.

def test_anchor_is_enforced_when_the_citation_is_backticked(tmp_path):
    errors = _planted_src(tmp_path, ANCHORED, "`app/mod.py:3` (gone_symbol)")
    assert len(errors) == 1 and "is not within" in errors[0], (
        "a backticked citation must still have its anchor enforced, not silently skipped")


def test_backticked_anchor_accepted_when_the_symbol_is_there(tmp_path):
    assert _planted_src(tmp_path, ANCHORED, "`app/mod.py:3` (target_symbol)") == []


def test_anchor_enforced_with_the_backtick_inside_the_citation(tmp_path):
    errors = _planted_src(tmp_path, ANCHORED, "`app/mod.py:3 (gone_symbol)`")
    assert len(errors) == 1 and "is not within" in errors[0], errors


@pytest.mark.parametrize("spelling", [
    "app/mod.py:3 (target_symbol)",
    "`app/mod.py:3` (target_symbol)",
    "`app/mod.py:3 (target_symbol)`",
])
def test_every_accepted_spelling_actually_captures_the_anchor(spelling, tmp_path):
    """Guard the guard: prove the regex CAPTURED the anchor rather than
    falling through to the weaker blank/structural heuristic, which would
    pass for the wrong reason."""
    mod = _load()
    m = mod.CITE.search(spelling)
    assert m is not None, f"citation not matched at all: {spelling}"
    assert m.group(4) == "target_symbol", (
        f"anchor not captured for {spelling!r}; group(4)={m.group(4)!r} - "
        "the citation would silently fall back to the weak heuristic")


# ── 3. a deprecated operation cannot lose its removal date ────────────────

def _deprecated_paths() -> set[str]:
    from app.main import app  # noqa: PLC0415
    found = set()
    for route in app.routes:
        if getattr(route, "deprecated", False) and getattr(route, "path", None):
            found.add(route.path)
    return found


def test_every_deprecated_operation_is_listed_in_api_contracts():
    """API_CONTRACTS section 7: deprecate, keep one SDK version, record the
    removal date in MEMORY.md. Without this, a deprecation is marked in code
    and then forgotten (advisory review of #261, Minor 2)."""
    contracts = (ROOT / "API_CONTRACTS.md").read_text(encoding="utf-8")
    missing = [p for p in _deprecated_paths() if p not in contracts]
    assert not missing, (
        "operations marked deprecated=True but absent from the deprecated-operations "
        f"table in API_CONTRACTS.md: {sorted(missing)}")


def test_the_deprecated_table_names_a_removal_date_for_each_entry():
    contracts = (ROOT / "API_CONTRACTS.md").read_text(encoding="utf-8")
    import re
    for path in sorted(_deprecated_paths()):
        row = next((ln for ln in contracts.splitlines() if path in ln and ln.startswith("|")), None)
        assert row is not None, f"{path} has no row in the deprecated-operations table"
        assert re.search(r"\b20\d{2}-\d{2}-\d{2}\b", row), (
            f"the deprecated-operations row for {path} names no removal date: {row}")


def test_known_deprecation_is_tracked_end_to_end():
    """The one deprecation that exists today, checked through all three places."""
    assert "/integrations/tools/postiq/drafts" in _deprecated_paths()
    assert "2026-12-15" in (ROOT / "API_CONTRACTS.md").read_text(encoding="utf-8")
    assert "2026-12-15" in (ROOT / "MEMORY.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("missing_from", ["API_CONTRACTS.md"])
def test_deprecation_check_fires_when_the_table_entry_is_absent(missing_from):
    """Seen-it-fire: strip the row and the assertion must fail."""
    contracts = (ROOT / missing_from).read_text(encoding="utf-8")
    stripped = contracts.replace("/integrations/tools/postiq/drafts", "REMOVED-FOR-TEST")
    missing = [p for p in _deprecated_paths() if p not in stripped]
    assert missing == ["/integrations/tools/postiq/drafts"], missing
