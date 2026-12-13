#!/usr/bin/env python3
"""Mechanical PRE-SCREEN of a markdown agent report. Not a judgement.

WHAT THIS IS, AND WHAT IT IS NOT
--------------------------------
This flags only what a machine can see WITHOUT judgement: a claim that tests pass
with no exit code beside it, hedge words standing in for a measurement, a
`path:line` citation that does not resolve, a URL cited with no date, and a
status claim of verified/shipped/deployed with no evidence near it.

It CANNOT tell whether a claim is true, whether a cited line still shows what the
prose says, whether a source is fabricated, or whether an output is useful. A
clean exit means "nothing mechanically visible is wrong", NOT "this output is
acceptable". **A human-or-model read against
docs/program/run-pipeline-v2/AGENT-QA-RUBRIC.md is still required.** Treat a
clean run as the pre-condition for that read, never as a substitute for it.

Standard library only, by R-C3 (no dependency added unasked). No network, no
clock: nothing here compares against "now", so a run today and a run next year
give the same result (M-69's shape, avoided rather than pinned).

CITATION CHECKING
-----------------
The resolve/in-range/blank-or-structural logic mirrors
`scripts/agent/check_doc_citations.py` deliberately -- same regex shape, same
frontend/src retry, same STRUCTURAL set -- so that a citation this screen passes
is one that checker would also pass, and the two cannot drift into disagreeing
about what "resolves" means. The anchored form `path:line (symbol)` is
recognised and the symbol checked within the same ANCHOR_WINDOW. What is NOT
reused: that checker's fixed DOCS list and its gap-register HISTORICAL_ROWS
exemption, neither of which applies to an arbitrary agent report.

KNOWN FALSE POSITIVES (measured against this wave's reports, 2026-12-13)
----------------------------------------------------------------------
Every one of these was observed on a report that was NOT defective. They are
documented rather than silenced, because each further tightening disarms the flag
a little, and a screen that cannot fire is worse than one a reader must weigh.

1. URL_NO_DATE against a DOCUMENT-LEVEL dating preamble. R2 and R4 both open with
   "every figure below was read from the cited page on 2026-12-13"; the window is
   +/-3 LINES, so it cannot see that, and flagged 26-31 URLs each. A per-line or
   per-table-row date clears it; a preamble does not.
2. URL_NO_DATE against a table whose date sits in its own COLUMN, where the row is
   longer than the window or the cell holds a bare year ("2026"), which is a year
   and not a date.
3. STATUS_NO_EVIDENCE against a status word negated mid-sentence across a clause
   boundary, e.g. "is live rather than historical -- is NOT ACHIEVABLE".
4. TEST_NO_EXIT and STATUS_NO_EVIDENCE against prose ABOUT gate semantics, e.g.
   "any agent claiming 'gate green' must quote which files ran".
5. CITATION_* against a defect report that QUOTES a broken citation in order to
   report it. DOC-DRIFT.md was flagged for correctly reporting the exact drift
   `scripts/agent/check_doc_citations.py` itself exits 1 on.

Usage:  python3 scripts/program/check_agent_output.py <report.md> [more.md ...]
Exit:   0 nothing flagged, 1 at least one finding, 2 a file could not be read.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# How many lines either side of a claim count as "nearby" for its evidence.
WINDOW = 3

# --- citation rules, mirrored from scripts/agent/check_doc_citations.py -------
CITE = re.compile(
    r"\b((?:app|scripts|evals|tests|alembic|sdk|native|docs|frontend)/[A-Za-z0-9_./-]+"
    r"\.(?:py|ts|tsx|yaml|yml|json|sh|md|csv|toml|cpp|rs)):(\d+)(?:-(\d+))?"
    r"(?:`?\s*\(([A-Za-z_][A-Za-z0-9_]*)\))?"
)
ANCHOR_WINDOW = 6
STRUCTURAL = {"", "}", ")", "]", "};", ");", "];", "},", "),", "],", "{", "("}

# --- flag classes -------------------------------------------------------------
HEDGES = re.compile(
    r"\b(should pass(?:es)?|would pass(?:es)?|presumably|likely passes|"
    r"should be passing|ought to pass|probably passes|should work|"
    r"appears to pass|seems to pass|looks right|I expect .{0,20}pass)\b",
    re.IGNORECASE,
)

# A claim that tests passed. Deliberately narrow: it must say tests/suite/gate
# AND an outcome, so prose about "a passing grade" is not swept in.
TEST_CLAIM = re.compile(
    r"\b("
    r"(?:\d+\s+)?tests?\s+pass(?:ed|es|ing)?"
    r"|pass(?:ed|es|ing)\s+(?:all\s+)?(?:\d+\s+)?tests?"
    r"|(?:test\s+)?suite\s+(?:is\s+)?(?:green|pass(?:ed|es|ing)?)"
    r"|all\s+tests?\s+(?:are\s+)?green"
    r"|quick[_ ]gate\s+(?:pass(?:ed|es)?|green)"
    r"|full[_ ]gate\s+(?:pass(?:ed|es)?|green)"
    r"|gate\s+(?:is\s+)?green"
    r"|\d+\s+passed"
    r")\b",
    re.IGNORECASE,
)

# Evidence that an exit code was recorded, in any of the forms this repo writes.
EXIT_EVIDENCE = re.compile(
    r"(exit\s*(?:code|status)?\s*[:=]?\s*\d"
    r"|exit[_-]?code\s*[:=]\s*\d"
    r"|\$\?\s*[:=]?\s*\d"
    r"|returned\s+\d"
    r"|->\s*(?:exit\s*)?\d\b"
    r"|=>\s*(?:exit\s*)?\d\b"
    r"|→\s*(?:exit\s*)?\d\b"
    r"|rc\s*[:=]\s*\d)",
    re.IGNORECASE,
)

URL = re.compile(r"https?://[^\s<>()\[\]`'\"]+")
# Any of: an ISO date, a written date, or an explicit retrieval/read marker with
# a year. A bare year alone is not enough.
DATE_EVIDENCE = re.compile(
    r"(\b\d{4}-\d{2}-\d{2}\b"
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}\b"
    r"|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}\b"
    r"|\b(?:retrieved|accessed|read|fetched|as of|checked)\b[^\n]{0,40}\b\d{4}\b)",
    re.IGNORECASE,
)

# A status claim about the programme's own work.
STATUS_CLAIM = re.compile(
    r"\b(verified|shipped|deployed|is live|now live|confirmed working|"
    r"production[- ]ready|fully working|done and verified)\b",
    re.IGNORECASE,
)
# Anything that counts as evidence beside a status claim.
STATUS_EVIDENCE = re.compile(
    r"(exit\s*(?:code|status)?\s*[:=]?\s*\d"
    r"|\$\?"
    r"|\b[0-9a-f]{7,40}\b"                       # a commit sha
    r"|\bPR\s*#?\d+"
    r"|https?://"
    r"|\b\d{4}-\d{2}-\d{2}\b"
    r"|UNVERIFIED"
    r"|NOT VERIFIED"
    r"|[A-Za-z0-9_./-]+\.(?:py|ts|tsx|yaml|yml|json|sh|csv|toml):\d+"
    r"|\bGAP-[A-Z]+-\d+"
    r"|\bM-\d+"
    r"|\bR-[A-Z]\d+)",
)
# Words that mark a status claim as explicitly NOT asserted, so it is not flagged.
STATUS_NEGATED = re.compile(
    r"\b(not verified|unverified|never verified|un-?deployed|not deployed|"
    r"not shipped|cannot be verified|NOT merged|not merged|pending verification|"
    r"to be verified|needs verification|no lawyer|if verified|once verified|"
    r"must be verified|unproven)\b",
    re.IGNORECASE,
)

# PRECISION. The first version of this screen flagged every MENTION of the words
# as a claim, so a tracker row reading "| shipped | 0 |", a sentence about what
# the tracker script refuses, and CLAUDE.md's own "looks right" quoted as the
# standard all came back as findings -- 20 of them across three real reports, and
# not one was a defect. A false positive here costs an agent a rework round it
# does not need, and a screen that cries wolf is ignored, which is worse than no
# screen (M-85 made the same point about the attachment guard: precision, not
# detection, is the hard half). So a status word is a CLAIM only when it is not
# one of these: a backticked status literal, a counted or tabulated figure, or
# prose ABOUT the vocabulary ("steps marked verified", "claiming shipped").
STATUS_MENTION = re.compile(
    r"\b(marked|marks|marking|claim(?:s|ing|ed)?|steps?|status(?:es)?|"
    r"refus(?:e|es|ed|ing)|count(?:s|ed|ing)?|how many|out of|field|column|"
    r"value|set to|move[sd]? to|flag(?:s|ged)?|transition)\b",
    re.IGNORECASE,
)
# A markdown table row whose only other cell is a number is a tally, not a claim.
TALLY_ROW = re.compile(r"^\s*\|[^|]*\|\s*[\d.,%]+\s*\|?\s*$")
# "0 of 50 steps shipped (0.0%)" -- a measured count, which the tracker computes.
COUNTED = re.compile(r"\d[\d.,]*\s*(?:of|/|%|percent)")


def _is_mere_mention(raw: str, m: re.Match[str]) -> bool:
    """True when a status word is discussed rather than asserted."""
    if TALLY_ROW.match(raw) or COUNTED.search(raw):
        return True
    # Backticked literal: `verified`, `shipped` -- naming the status value.
    before, after = raw[:m.start()], raw[m.end():]
    if before.endswith("`") and after.startswith("`"):
        return True
    # Prose about the vocabulary, anywhere on the line.
    return bool(STATUS_MENTION.search(raw))


# A hedge quoted as the standard ("'Should pass' is not evidence") is the repo's
# own rule text, not the agent hedging. Blockquotes and quoted fragments are
# therefore exempt; an unquoted hedge in the agent's own prose is not.
HEDGE_QUOTED = re.compile(r"^\s*>")

FENCE = re.compile(r"^\s*(```|~~~)")


class Finding:
    __slots__ = ("path", "line", "kind", "text", "detail")

    def __init__(self, path: str, line: int, kind: str, text: str, detail: str) -> None:
        self.path, self.line, self.kind = path, line, kind
        self.text, self.detail = text, detail

    def render(self) -> str:
        snippet = self.text.strip()
        if len(snippet) > 110:
            snippet = snippet[:107] + "..."
        return (f"{self.path}:{self.line}: [{self.kind}] {self.detail}\n"
                f"    | {snippet}")


def _code_mask(lines: list[str]) -> list[bool]:
    """True where a line sits inside a fenced code block.

    Transcript blocks are where commands and their exit codes LIVE, so hedge and
    status scanning skips them (a pasted log saying "should work" is the tool's
    words, not the agent's claim) while they still count as evidence for a claim
    in the prose beside them.
    """
    inside = False
    mask: list[bool] = []
    for ln in lines:
        if FENCE.match(ln):
            mask.append(True)
            inside = not inside
            continue
        mask.append(inside)
    return mask


def _near(lines: list[str], idx: int, pattern: re.Pattern[str]) -> bool:
    lo = max(0, idx - WINDOW)
    hi = min(len(lines), idx + WINDOW + 1)
    return any(pattern.search(lines[i]) for i in range(lo, hi))


def _quoted(raw: str, m: re.Match[str]) -> bool:
    """True when the match sits inside a quoted fragment on this line."""
    before = raw[:m.start()]
    after = raw[m.end():]
    for lq, rq in (('"', '"'), ("'", "'"), ("`", "`"), ("\u201c", "\u201d")):
        if lq in before and rq in after:
            return True
    return False


def _resolve(rel: str) -> Path | None:
    for cand in (ROOT / rel, ROOT / "frontend" / "src" / rel, ROOT / "frontend" / rel):
        if cand.is_file():
            return cand
    return None


def scan_text(text: str, label: str) -> list[Finding]:
    """Scan one report's text. Pure: no I/O except reading cited files."""
    lines = text.splitlines()
    in_code = _code_mask(lines)
    out: list[Finding] = []

    for i, raw in enumerate(lines):
        n = i + 1

        if not in_code[i]:
            m = HEDGES.search(raw)
            if m and not HEDGE_QUOTED.match(raw) and not _quoted(raw, m):
                out.append(Finding(
                    label, n, "HEDGE", raw,
                    f"hedge {m.group(0)!r} stands where a measurement belongs "
                    f"(R-G4: \"'Should pass' is not evidence\")"))

            if TEST_CLAIM.search(raw) and not _near(lines, i, EXIT_EVIDENCE):
                out.append(Finding(
                    label, n, "TEST_NO_EXIT", raw,
                    f"claims tests pass with no exit code within {WINDOW} lines "
                    f"(R-G4 requires the exact command and exit code)"))

            sc = STATUS_CLAIM.search(raw)
            if (sc and not STATUS_NEGATED.search(raw)
                    and not _is_mere_mention(raw, sc)
                    and not _near(lines, i, STATUS_EVIDENCE)):
                out.append(Finding(
                    label, n, "STATUS_NO_EVIDENCE", raw,
                    f"status claim {sc.group(0)!r} with no command, sha, PR, dated "
                    f"read or citation within {WINDOW} lines "
                    f"(CLAUDE.md: \"Missing items => the work is NOT VERIFIED\")"))

        for um in URL.finditer(raw):
            if not _near(lines, i, DATE_EVIDENCE):
                out.append(Finding(
                    label, n, "URL_NO_DATE", raw,
                    f"source {um.group(0)} cited with no retrieval date within "
                    f"{WINDOW} lines; a page's contents are only evidence as of a date"))
                break  # one finding per line is enough to re-task it

        for cm in CITE.finditer(raw):
            rel, start = cm.group(1), int(cm.group(2))
            end = int(cm.group(3)) if cm.group(3) else start
            target = _resolve(rel)
            if target is None:
                out.append(Finding(label, n, "CITATION_MISSING_FILE", raw,
                                   f"cites {cm.group(0)} but no such file (tried repo "
                                   f"root, frontend/src/, frontend/)"))
                continue
            flines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            total = len(flines)
            if start < 1 or end > total:
                out.append(Finding(label, n, "CITATION_OUT_OF_RANGE", raw,
                                   f"cites {cm.group(0)} but "
                                   f"{target.relative_to(ROOT)} has {total} lines"))
                continue
            anchor = cm.group(4)
            if anchor:
                lo = max(0, start - 1 - ANCHOR_WINDOW)
                hi = min(total, end + ANCHOR_WINDOW)
                if not any(anchor in ln for ln in flines[lo:hi]):
                    out.append(Finding(label, n, "CITATION_ANCHOR_MISS", raw,
                                       f"cites {cm.group(0)} but {anchor!r} is not "
                                       f"within {ANCHOR_WINDOW} lines of {rel}:{start}"))
                continue
            if flines[start - 1].strip() in STRUCTURAL:
                out.append(Finding(
                    label, n, "CITATION_BLANK_LINE", raw,
                    f"cites {cm.group(0)} but {rel}:{start} is blank or structural "
                    f"({flines[start - 1].strip()!r}) - the citation has drifted (M-33)"))

    return out


def scan_file(path: Path) -> list[Finding]:
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        label = str(path.resolve().relative_to(ROOT))
    except ValueError:
        label = str(path)
    return scan_text(text, label)


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("-")]
    if not args:
        print("usage: python3 scripts/program/check_agent_output.py <report.md> [...]",
              file=sys.stderr)
        return 2

    findings: list[Finding] = []
    for arg in args:
        p = Path(arg)
        if not p.exists():
            print(f"check_agent_output: cannot read {arg}: no such file", file=sys.stderr)
            return 2
        if p.is_dir():
            print(f"check_agent_output: cannot read {arg}: it is a directory, "
                  f"pass the report file itself", file=sys.stderr)
            return 2
        try:
            findings.extend(scan_file(p))
        except OSError as exc:
            print(f"check_agent_output: cannot read {arg}: {exc}", file=sys.stderr)
            return 2

    for f in findings:
        print(f.render())

    if findings:
        kinds: dict[str, int] = {}
        for f in findings:
            kinds[f.kind] = kinds.get(f.kind, 0) + 1
        summary = ", ".join(f"{k}={v}" for k, v in sorted(kinds.items()))
        print(f"\n{len(findings)} finding(s) across {len(args)} file(s): {summary}")
        print("This is a PRE-SCREEN, not a verdict. Score the output against "
              "docs/program/run-pipeline-v2/AGENT-QA-RUBRIC.md before accepting or "
              "re-tasking it.")
        return 1

    print(f"check_agent_output: nothing flagged in {len(args)} file(s).")
    print("Clean here means nothing MECHANICALLY visible is wrong. It is not a pass: "
          "fabricated sources, invented identifiers, unexecuted work and restatement are "
          "invisible to this screen. The rubric read is still required.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
