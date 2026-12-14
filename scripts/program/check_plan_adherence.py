#!/usr/bin/env python3
"""Plan-adherence checker for the Run Pipeline v2 programme.

Reads the owner's PLAN OF RECORD and the fleet's STEPS.yaml and reports drift
between what the owner asked for and what is actually being built.

The owner's requirement is: "one check on every Step are you working according to
main Plan not moving to a new Plan". This script is that check. It enforces R-C1
(solve only the stated requirement) mechanically, in four classes:

    dropped-scope      a phase the owner asked for that nothing is building
    invented-scope     a phase being built that the owner never asked for
    silent-paraphrase  a phase whose owner_requirement no longer carries the
                       owner's verbatim words
    assumed-scope      an ESCALATE TO OWNER ambiguity that has been answered in
                       STEPS.yaml without the owner answering it

Exit codes: 0 no drift, 1 drift found, 2 an input is missing or unreadable.

No new dependency (R-C3): pyyaml is already in the repo's documented install line
(CLAUDE.md "one-time per clone"); this script verifies it is importable and fails
with a sentence rather than a traceback if it is not.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PLAN = REPO_ROOT / "docs/program/run-pipeline-v2/PLAN-OF-RECORD.md"
DEFAULT_STEPS = REPO_ROOT / "docs/program/run-pipeline-v2/STEPS.yaml"

EXIT_CLEAN = 0
EXIT_DRIFT = 1
EXIT_INPUT = 2

DROPPED = "dropped-scope"
INVENTED = "invented-scope"
PARAPHRASE = "silent-paraphrase"
ASSUMED = "assumed-scope"

_PHASE_HEADING = re.compile(r"^##\s+Phase\s+\d+\s+[—-]\s+(?P<title>.+?)\s*$", re.M)
_PHASE_ID = re.compile(r"^-\s+\*\*Phase ID:\*\*\s+`(?P<pid>[^`]+)`", re.M)
_VERBATIM = re.compile(
    r"^-\s+\*\*Verbatim owner requirement:\*\*\s+`(?P<text>.+)`\s*$", re.M
)
_AMBIGUITY = re.compile(
    r"^-\s+`(?P<aid>[A-Za-z0-9_-]+)`\s+\*\*(?P<klass>ESCALATE TO OWNER|RESOLVED IN REPO)\*\*",
    re.M,
)
_MARKERS = re.compile(r"`assumption_markers:`\s*(?P<markers>.+)")


def _squash(text: str) -> str:
    """Collapse runs of whitespace so a reflowed YAML block still matches."""
    return " ".join(text.split())


def _carries_verbatim(verbatim: str, stated: str) -> bool:
    """True when `stated` quotes `verbatim` whole, at word boundaries.

    A plain substring test is not enough: the owner wrote "what happen", and
    "what happened" CONTAINS it, so tidying the owner's grammar - the first step
    of drift this check exists to catch - would pass. Found by this checker's own
    test, 2026-12-13. Surrounding context is still allowed, so a phase may quote
    the owner and add its own words around the quote.
    """
    pattern = (
        r"(?<![0-9A-Za-z])" + re.escape(_squash(verbatim)) + r"(?![0-9A-Za-z])"
    )
    return re.search(pattern, _squash(stated)) is not None


@dataclass(frozen=True)
class Ambiguity:
    aid: str
    escalated: bool
    markers: tuple[str, ...]


@dataclass
class Phase:
    pid: str
    title: str
    verbatim: str
    ambiguities: list[Ambiguity] = field(default_factory=list)


@dataclass(frozen=True)
class Drift:
    klass: str
    where: str
    plan_says: str
    built_says: str

    def render(self) -> str:
        return (
            f"[{self.klass}] {self.where}\n"
            f"    plan of record : {self.plan_says}\n"
            f"    STEPS.yaml     : {self.built_says}"
        )


class InputError(Exception):
    """An input file is missing, empty or structurally unusable."""


def load_plan(path: Path) -> list[Phase]:
    """Parse the plan of record into phases with their ambiguities."""
    if not path.exists():
        raise InputError(
            f"plan of record not found at {path}. "
            "It is the owner's requirement and nothing can be checked without it."
        )
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise InputError(f"plan of record at {path} is empty.")

    # Split on phase headings so each phase's ambiguities stay with it.
    boundaries = [(m.start(), m.group("title")) for m in _PHASE_HEADING.finditer(text)]
    if not boundaries:
        raise InputError(
            f"plan of record at {path} declares no '## Phase N — ...' headings; "
            "it is not in the expected format."
        )

    phases: list[Phase] = []
    for index, (start, title) in enumerate(boundaries):
        end = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(text)
        block = text[start:end]

        pid_match = _PHASE_ID.search(block)
        verbatim_match = _VERBATIM.search(block)
        if pid_match is None or verbatim_match is None:
            raise InputError(
                f"phase '{title}' in {path} is missing its Phase ID or its "
                "Verbatim owner requirement line."
            )
        phase = Phase(
            pid=pid_match.group("pid").strip(),
            title=title.strip(),
            verbatim=verbatim_match.group("text").strip(),
        )

        for amb in _AMBIGUITY.finditer(block):
            tail_end = block.find("\n- ", amb.end())
            tail = block[amb.end() : tail_end if tail_end != -1 else len(block)]
            markers: tuple[str, ...] = ()
            marker_match = _MARKERS.search(tail)
            if marker_match is not None:
                markers = tuple(
                    m.strip() for m in re.findall(r"`([^`]+)`", marker_match.group("markers")) if m.strip()
                )
            phase.ambiguities.append(
                Ambiguity(
                    aid=amb.group("aid").strip(),
                    escalated=amb.group("klass") == "ESCALATE TO OWNER",
                    markers=markers,
                )
            )
        phases.append(phase)

    seen: set[str] = set()
    for phase in phases:
        if phase.pid in seen:
            raise InputError(f"plan of record at {path} declares phase id {phase.pid} twice.")
        seen.add(phase.pid)
    return phases


def load_steps(path: Path) -> dict:
    """Parse STEPS.yaml, failing with a sentence rather than a traceback."""
    try:
        import yaml  # noqa: PLC0415 - checked at call time so the message is readable
    except ImportError as exc:  # pragma: no cover - environment-dependent
        raise InputError(
            "pyyaml is not importable, so STEPS.yaml cannot be read. "
            "Install it with the repo's documented line: "
            "pip install -r requirements.txt fakeredis pyyaml ..."
        ) from exc

    if not path.exists():
        raise InputError(
            f"STEPS.yaml not found at {path}. "
            "Nothing is being built yet, or it has not been written to the agreed path."
        )
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        raise InputError(f"STEPS.yaml at {path} is empty.")
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise InputError(f"STEPS.yaml at {path} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise InputError(
            f"STEPS.yaml at {path} must be a mapping with a 'phases' key; "
            f"found {type(data).__name__}."
        )
    if "phases" not in data or not isinstance(data["phases"], list):
        raise InputError(f"STEPS.yaml at {path} has no 'phases' list.")
    for entry in data["phases"]:
        if not isinstance(entry, dict) or "id" not in entry:
            raise InputError(
                f"STEPS.yaml at {path} holds a phase with no 'id'; every phase needs one "
                "so it can be matched against the plan of record."
            )
    return data


def _answered_by_owner(data: dict, aid: str) -> bool:
    """True only when the owner themself is recorded as having answered aid."""
    answers = data.get("owner_answers")
    if not isinstance(answers, dict):
        return False
    entry = answers.get(aid)
    if entry is None:
        return False
    if isinstance(entry, dict):
        who = str(entry.get("answered_by", "")).strip().lower()
        return who in {"owner", "founder", "founders", "rehan", "ahmad"}
    return False


#: Fields that are NOT evidence an ambiguity was answered.
#:
#: owner_requirement legitimately carries the owner's verbatim words, which can
#: themselves contain a marker phrase; scanning it would flag every faithful
#: transcription as an assumption.
#:
#: blocked_by is where a phase records that an ambiguity is NOT answered - it is
#: the correct place to escalate, and it names the thing being escalated. Scanning
#: it reported a phase that refused automated LinkedIn reading under R-L3 as
#: having ASSUMED LinkedIn, i.e. it punished exactly the behaviour this check
#: exists to encourage. Measured on the real STEPS.yaml, 2026-12-13.
NOT_AN_ANSWER = frozenset({"owner_requirement", "blocked_by"})


def _searchable_text(phase: dict) -> str:
    """Every part of a STEPS.yaml phase except the fields in NOT_AN_ANSWER."""
    parts: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in NOT_AN_ANSWER:
                    continue
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif node is not None:
            parts.append(str(node))

    walk(phase)
    return " ".join(parts).lower()


def find_drift(phases: list[Phase], data: dict) -> list[Drift]:
    built = {str(entry["id"]).strip(): entry for entry in data["phases"]}
    planned = {phase.pid: phase for phase in phases}
    drifts: list[Drift] = []

    for phase in phases:
        entry = built.get(phase.pid)
        if entry is None:
            drifts.append(
                Drift(
                    DROPPED,
                    f"{phase.pid} ({phase.title})",
                    "the owner asked for this phase",
                    "no phase with this id",
                )
            )
            continue
        steps = entry.get("steps")
        if not isinstance(steps, list) or not steps:
            drifts.append(
                Drift(
                    DROPPED,
                    f"{phase.pid} ({phase.title})",
                    "the owner asked for this phase",
                    "phase is present but has no steps",
                )
            )

        stated = str(entry.get("owner_requirement", ""))
        if not _carries_verbatim(phase.verbatim, stated):
            drifts.append(
                Drift(
                    PARAPHRASE,
                    f"{phase.pid} ({phase.title})",
                    phase.verbatim,
                    str(entry.get("owner_requirement", "<missing>")),
                )
            )

        haystack = _searchable_text(entry)
        for amb in phase.ambiguities:
            if not amb.escalated or _answered_by_owner(data, amb.aid):
                continue
            hits = [m for m in amb.markers if m.lower() in haystack]
            if hits:
                drifts.append(
                    Drift(
                        ASSUMED,
                        f"{phase.pid} ambiguity {amb.aid}",
                        "ESCALATE TO OWNER - unanswered by the owner",
                        "answered in STEPS.yaml: " + ", ".join(sorted(hits)),
                    )
                )

    for pid, entry in built.items():
        if pid not in planned:
            drifts.append(
                Drift(
                    INVENTED,
                    f"{pid} ({entry.get('title', 'untitled')})",
                    "the owner asked for no such phase",
                    # The phase's own status, not a guess at it. A phase held at
                    # `blocked` pending the owner's approval is STILL drift - the
                    # finding stands either way - but reporting "being built" for a
                    # blocked phase misstates the one fact the owner would check,
                    # and a finding that misdescribes its subject gets dismissed.
                    f"in STEPS.yaml with status {entry.get('status', 'unset')!r}",
                )
            )
    return drifts


def report(drifts: list[Drift], plan: Path, steps: Path) -> str:
    lines = [
        "Run Pipeline v2 - plan-adherence check",
        f"  plan of record : {plan}",
        f"  steps          : {steps}",
        "",
    ]
    if not drifts:
        lines.append("No drift. Every phase of the plan of record is being built, nothing")
        lines.append("beyond it is, every owner_requirement carries the owner's verbatim words,")
        lines.append("and no escalated ambiguity has been answered without the owner.")
        return "\n".join(lines)

    counts: dict[str, int] = {}
    for drift in drifts:
        counts[drift.klass] = counts.get(drift.klass, 0) + 1
    summary = ", ".join(f"{count} {klass}" for klass, count in sorted(counts.items()))
    lines.append(f"DRIFT: {len(drifts)} finding(s) - {summary}")
    lines.append("")
    if any(d.klass == ASSUMED for d in drifts):
        lines.append(
            "An assumed-scope finding is a flag, not a verdict: it means a marker phrase for an"
        )
        lines.append(
            "unanswered ambiguity appears in STEPS.yaml outside owner_requirement and blocked_by."
        )
        lines.append("Confirm it is an answer and not a mention before logging it as drift.")
        lines.append("")
    for drift in drifts:
        lines.append(drift.render())
        lines.append("")
    lines.append("Record each finding in docs/program/run-pipeline-v2/DRIFT-LOG.md.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    parser.add_argument("--steps", type=Path, default=DEFAULT_STEPS)
    args = parser.parse_args(argv)

    try:
        phases = load_plan(args.plan)
        data = load_steps(args.steps)
    except InputError as exc:
        print(f"check_plan_adherence: {exc}", file=sys.stderr)
        return EXIT_INPUT

    drifts = find_drift(phases, data)
    print(report(drifts, args.plan, args.steps))
    return EXIT_DRIFT if drifts else EXIT_CLEAN


if __name__ == "__main__":
    raise SystemExit(main())
