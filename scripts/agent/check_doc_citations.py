#!/usr/bin/env python3
"""Check that `path:line` citations in the LIVE agent-facing docs still resolve.

WHY THIS EXISTS
---------------
M-64: docs that name a line number drift silently when the cited file changes.
This cost real time three times in one session: PR #260 added 15 lines to
app/api/tool_integrations.py and thereby broke its own gap-register pointers
(GAP-RT-01/02, fixed in #261) and the health-check references in
docs/program/help-center-factcheck.md. Nothing caught any of it.

SCOPE, AND WHY IT IS NARROW
---------------------------
Only the documents an agent NAVIGATES BY are checked. A repo-wide sweep finds
~4,000 citations with a high false-positive rate, and dated records such as
help-center-factcheck.md are snapshots of code at a past date: their line
numbers are evidence of what was checked then, not live pointers, so renumbering
them would misstate the record. Those stay out (GAP-RT-11 tracks the backlog).

WHAT IT CHECKS
--------------
1. The cited file exists.
2. The cited line (or the end of the cited range) is inside it.
3. The cited line is not blank and not purely structural ("}", ")", "],").
   Measured against the real regression: when #260 shifted
   app/api/tool_integrations.py, its cited lines :88 and :131 became "}" and a
   blank line. Checks 1 and 2 missed that -- both were still in range -- so this
   is the rule that actually catches drift.
4. Where a citation carries an anchor -- `path:line (symbol)` -- the symbol must
   appear within ANCHOR_WINDOW lines of the cited line. This is the only exact
   rule, and the one to prefer for a citation that must keep resolving.

Checks 1-3 are heuristics: a citation can still point at a real line that no
longer shows what the prose claims (#260 also shifted :199 from a health_check
call to "if not cfg:", which nothing here detects). Anchored citations are the
fix; GAP-RT-11 tracks migrating to them.

Frontend paths are written both ways in this repo ("app/layout.tsx" and
"frontend/src/app/layout.tsx"), so a path that misses at the repo root is
retried under frontend/src/.

Usage:  python3 scripts/agent/check_doc_citations.py [--list]
Exit:   0 every citation resolves, 1 at least one does not.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Live, agent-facing documents only. Dated records are excluded on purpose.
DOCS = [
    "CLAUDE.md", "MEMORY.md", "STATUS.md", "API_CONTRACTS.md", "ERRORS.md",
    "ARCHITECTURE.md", "GLOSSARY.md", "CONTRIBUTING.ai.md", "AGENTS.md",
    "evals/vectorae/gap_register.csv",
]

CITE = re.compile(
    r"\b((?:app|scripts|evals|tests|alembic|sdk|native)/[A-Za-z0-9_./-]+"
    r"\.(?:py|ts|tsx|yaml|yml|json|sh|md|csv|toml|cpp|rs)):(\d+)(?:-(\d+))?"
    # The closing backtick is optional because these docs write citations as
    # `path:line`, which would otherwise put a backtick between the line number
    # and the anchor and make the anchor silently unparsed -- a guard that does
    # not apply is worse than none, because M-33 tells agents to rely on it.
    r"(?:`?\s*\(([A-Za-z_][A-Za-z0-9_]*)\))?"
)

# How far an anchor symbol may sit from its cited line before it counts as drift.
ANCHOR_WINDOW = 6

# A cited line that is only one of these carries no information: the citation
# has drifted onto a closing bracket or a blank line.
STRUCTURAL = {"", "}", ")", "]", "};", ");", "];", "},", "),", "],", "{", "("}

# A citation may legitimately point at code that no longer exists (or at a line
# past the end of a file that shrank) when the citing row RECORDS A GAP THAT WAS
# CLOSED BY DELETING THAT CODE. The exemption is keyed by the gap id on the
# citing line rather than by the module path, for two reasons: the justification
# really is "this row is a historical record", not "this file is special; and
# naming a removed third-party module here would itself breach the sealed
# provider guard (tests/test_linkedin_guard.py), which is how this list was
# first written and why it failed.
HISTORICAL_ROWS = {
    "GAP-LI-01": "closed by deleting the integration modules the row cites",
    "GAP-LI-03": "closed by deleting the routes the row cites; the file then shrank",
    "GAP-LI-05": "records legacy schema and modules kept or removed at closure",
}
REGISTER = "evals/vectorae/gap_register.csv"


def _historical(doc: str, line: str) -> bool:
    """True only for a gap-register ROW whose own id is exempt.

    Deliberately not "any line mentioning the id": a STATUS.md or MEMORY.md
    sentence that cross-references GAP-LI-01 is not a historical record and
    must not inherit the exemption.
    """
    if doc != REGISTER:
        return False
    first_field = line.split(",", 1)[0].strip().strip('"')
    return first_field in HISTORICAL_ROWS


def resolve(rel: str) -> Path | None:
    for cand in (ROOT / rel, ROOT / "frontend" / "src" / rel, ROOT / "frontend" / rel):
        if cand.is_file():
            return cand
    return None


def check() -> list[str]:
    errors: list[str] = []
    for doc in DOCS:
        f = ROOT / doc
        if not f.is_file():
            errors.append(f"{doc}: listed for checking but missing")
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        doc_lines = text.splitlines()
        for m in CITE.finditer(text):
            rel, start = m.group(1), int(m.group(2))
            end = int(m.group(3)) if m.group(3) else start
            idx = text.count("\n", 0, m.start())
            citing_line = doc_lines[idx] if idx < len(doc_lines) else ""
            target = resolve(rel)
            if target is None:
                if _historical(doc, citing_line):
                    continue
                errors.append(f"{doc}: cites {m.group(0)} but no such file "
                              f"(tried repo root and frontend/src/)")
                continue
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            n = len(lines)
            if start < 1 or end > n:
                if _historical(doc, citing_line):
                    continue
                errors.append(f"{doc}: cites {m.group(0)} but "
                              f"{target.relative_to(ROOT)} has {n} lines")
                continue
            anchor = m.group(4)
            if anchor:
                lo = max(0, start - 1 - ANCHOR_WINDOW)
                hi = min(n, end + ANCHOR_WINDOW)
                if not any(anchor in ln for ln in lines[lo:hi]):
                    errors.append(
                        f"{doc}: cites {m.group(0)} but {anchor!r} is not within "
                        f"{ANCHOR_WINDOW} lines of {rel}:{start}")
                continue
            if lines[start - 1].strip() in STRUCTURAL:
                errors.append(
                    f"{doc}: cites {m.group(0)} but {rel}:{start} is blank or "
                    f"structural ({lines[start - 1].strip()!r}) - the citation has drifted")
    return errors


def main() -> int:
    if "--list" in sys.argv:
        for doc in DOCS:
            f = ROOT / doc
            if f.is_file():
                hits = CITE.findall(f.read_text(encoding="utf-8", errors="replace"))
                print(f"{doc}: {len(hits)} citation(s)")
    errs = check()
    for e in errs:
        print(f"citation: {e}")
    if errs:
        print(f"\n{len(errs)} unresolved citation(s). Cite a symbol instead of a line "
              f"number where the target moves (M-64), or add a reasoned allowlist entry.")
        return 1
    print("doc citations: OK (every cited file and line resolves)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
