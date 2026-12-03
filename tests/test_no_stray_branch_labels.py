"""Regression guard for the M-66/M-88 stray-branch-label merge pattern.

A merge conflict resolved by deleting the ``<<<<<<<`` / ``=======`` /
``>>>>>>>`` markers but LEAVING the branch-name labels produces a bare
line git never flags again (MEMORY.md M-66). It reached master this way
twice: #292-295's `scripts/activate_with_keys.py` (an `IndentationError`
that broke production activation) and PR #375's merge into
`frontend/src/app/(app)/campaigns/page.tsx` (two lines that broke
`npm run type-check`, two more INSIDE JSX that compiled fine but rendered
as visible garbage text on the live Campaigns page -- the quieter and
worse failure mode, since nothing catches it).

This is what makes the fix permanent: it runs in the offline suite, so
the CI `gate` job (which runs the whole suite) fails if the pattern
comes back anywhere in the repo's Python or TypeScript source.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

STRAY_LABEL = re.compile(
    r"^[ \t]*(master|claude/[A-Za-z0-9._-]+|feature/[A-Za-z0-9._/-]+)[ \t]*$"
)


def _tracked_source_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "*.py", "*.ts", "*.tsx"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return [line for line in out.stdout.splitlines() if line]


def test_the_repository_has_no_stray_branch_label_line():
    problems = []
    for relpath in _tracked_source_files():
        path = ROOT / relpath
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if STRAY_LABEL.match(line):
                problems.append(f"{relpath}:{lineno}: {line!r}")
    assert not problems, (
        f"{len(problems)} stray branch-label line(s) left behind by a conflict "
        "resolution that stripped the markers but not the labels (M-66/M-88):\n"
        + "\n".join(problems[:40])
    )


def test_the_pattern_itself_catches_the_historical_shapes():
    assert STRAY_LABEL.match(" master")
    assert STRAY_LABEL.match("claude/retry-deployment")
    assert STRAY_LABEL.match("  feature/some-thing_2")
    assert not STRAY_LABEL.match("const master = 1;")
    assert not STRAY_LABEL.match("# master branch notes")
