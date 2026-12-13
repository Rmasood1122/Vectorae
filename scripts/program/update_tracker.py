#!/usr/bin/env python3
"""Generate docs/program/run-pipeline-v2/TRACKER.md from STEPS.yaml.

STEPS.yaml is the single source of truth for the Run Pipeline v2 program.
TRACKER.md is GENERATED and must never be hand-edited: every run rewrites it
in full.

Usage
    python3 scripts/program/update_tracker.py            # rewrite TRACKER.md
    python3 scripts/program/update_tracker.py --check    # exit 1 if stale
    python3 scripts/program/update_tracker.py --set P1.2 shipped --evidence "PR #440, 31 tests"

Determinism
    The ONLY volatile line in the generated file is the "Generated:" line in
    the header (it carries a wall-clock UTC timestamp). Every other byte is a
    pure function of STEPS.yaml, so running the script twice produces a
    byte-identical file apart from that one line. `--check` masks exactly that
    line before comparing, which is why a fresh tracker does not go stale
    merely because time passed.

Known limitation of --set
    --set rewrites STEPS.yaml through PyYAML. Key order is preserved, but YAML
    COMMENTS IN STEPS.yaml ARE LOST, because PyYAML does not round-trip them.
    Keep prose that must survive in the step's own fields (`acceptance`,
    `evidence`), not in a comment, or edit the status by hand instead.

No new dependency (R-C3): stdlib plus PyYAML, which this repo already
installs. Nothing here touches the network, a database or production (R-S2).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import hashlib
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - environment problem, not logic
    print(
        "ERROR: PyYAML is not installed. Run: pip install pyyaml",
        file=sys.stderr,
    )
    raise SystemExit(1)

ROOT = Path(__file__).resolve().parents[2]
PROGRAM_DIR = ROOT / "docs" / "program" / "run-pipeline-v2"
DEFAULT_STEPS = PROGRAM_DIR / "STEPS.yaml"
DEFAULT_TRACKER = PROGRAM_DIR / "TRACKER.md"

# The six statuses A1's schema allows, in the order progress is reported.
STATUSES = ("shipped", "verified", "built", "in_progress", "blocked", "not_started")
# A step is "done" for the per-phase done/total column at these statuses.
DONE_STATUSES = ("verified", "shipped")
# These statuses are a CLAIM about finished work, so they require evidence.
EVIDENCE_REQUIRED = ("verified", "shipped")

STATUS_LABEL = {
    "shipped": "shipped",
    "verified": "verified",
    "built": "built",
    "in_progress": "in progress",
    "blocked": "blocked",
    "not_started": "not started",
}

GENERATED_PREFIX = "Generated:"
EMPTY = "—"


class TrackerError(Exception):
    """A problem the operator can act on. Printed as one line, never a traceback."""


# --------------------------------------------------------------------------
# Loading and validation
# --------------------------------------------------------------------------


def load_steps(path: Path) -> tuple[dict[str, Any], str]:
    """Return (parsed STEPS.yaml, sha256 of its bytes). Raises TrackerError."""
    if not path.exists():
        raise TrackerError(
            f"STEPS.yaml not found at {path}. "
            "The program's source of truth is missing; create it before generating the tracker."
        )
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except yaml.YAMLError as exc:
        raise TrackerError(f"STEPS.yaml at {path} is not valid YAML: {exc}") from None
    except UnicodeDecodeError as exc:
        raise TrackerError(f"STEPS.yaml at {path} is not valid UTF-8: {exc}") from None
    validate(data, path)
    return data, digest


def validate(data: Any, path: Path) -> None:
    """Check the fixed schema. Raises TrackerError with a pointed message."""
    where = f"STEPS.yaml at {path}"
    if data is None:
        raise TrackerError(f"{where} is empty.")
    if not isinstance(data, dict):
        raise TrackerError(f"{where} must be a mapping at the top level, got {type(data).__name__}.")
    phases = data.get("phases")
    if phases is None:
        raise TrackerError(f"{where} has no 'phases' key.")
    if not isinstance(phases, list):
        raise TrackerError(f"{where}: 'phases' must be a list, got {type(phases).__name__}.")

    seen_steps: set[str] = set()
    for i, phase in enumerate(phases):
        tag = f"{where}: phases[{i}]"
        if not isinstance(phase, dict):
            raise TrackerError(f"{tag} must be a mapping, got {type(phase).__name__}.")
        for key in ("id", "title", "status"):
            if not phase.get(key):
                raise TrackerError(f"{tag} is missing a non-empty '{key}'.")
        if phase["status"] not in STATUSES:
            raise TrackerError(
                f"{tag} ({phase['id']}) has status '{phase['status']}', "
                f"which is not one of: {', '.join(STATUSES)}."
            )
        blocked_by = phase.get("blocked_by") or []
        if not isinstance(blocked_by, list):
            raise TrackerError(f"{tag} ({phase['id']}): 'blocked_by' must be a list.")
        steps = phase.get("steps") or []
        if not isinstance(steps, list):
            raise TrackerError(f"{tag} ({phase['id']}): 'steps' must be a list.")
        for j, step in enumerate(steps):
            stag = f"{where}: phases[{i}].steps[{j}]"
            if not isinstance(step, dict):
                raise TrackerError(f"{stag} must be a mapping, got {type(step).__name__}.")
            for key in ("id", "title", "status"):
                if not step.get(key):
                    raise TrackerError(f"{stag} is missing a non-empty '{key}'.")
            if step["status"] not in STATUSES:
                raise TrackerError(
                    f"{stag} ({step['id']}) has status '{step['status']}', "
                    f"which is not one of: {', '.join(STATUSES)}."
                )
            if step["id"] in seen_steps:
                raise TrackerError(f"{stag}: duplicate step id '{step['id']}'.")
            seen_steps.add(step["id"])


def iter_steps(data: dict[str, Any]):
    """Yield (phase, step) in declaration order."""
    for phase in data.get("phases") or []:
        for step in phase.get("steps") or []:
            yield phase, step


# --------------------------------------------------------------------------
# Derived numbers — computed ONLY from the `status` fields
# --------------------------------------------------------------------------


def tally(data: dict[str, Any]) -> dict[str, int]:
    counts = {s: 0 for s in STATUSES}
    for _phase, step in iter_steps(data):
        counts[step["status"]] += 1
    return counts


def total_steps(data: dict[str, Any]) -> int:
    return sum(1 for _ in iter_steps(data))


def shipped_percent(data: dict[str, Any]) -> float:
    """Percentage of ALL steps that are shipped. Zero steps => 0.0, never a crash."""
    total = total_steps(data)
    if total == 0:
        return 0.0
    return round(100.0 * tally(data)["shipped"] / total, 1)


def claimed_without_evidence(data: dict[str, Any]) -> list[tuple[dict, dict]]:
    """Steps claiming verified/shipped with an empty `evidence` field.

    This is the owner's anti-bullshit control: it is computed, counted in the
    header and printed in its own section, so a claim cannot be hidden by
    being quiet about it.
    """
    out = []
    for phase, step in iter_steps(data):
        if step["status"] in EVIDENCE_REQUIRED and not str(step.get("evidence") or "").strip():
            out.append((phase, step))
    return out


def blocked_steps(data: dict[str, Any]) -> list[tuple[dict, dict, str]]:
    """Every blocked step with the blocker to report for it."""
    out = []
    for phase, step in iter_steps(data):
        if step["status"] == "blocked":
            blockers = [str(b) for b in (phase.get("blocked_by") or [])]
            blocker = ", ".join(blockers) if blockers else "not recorded in STEPS.yaml"
            out.append((phase, step, blocker))
    return out


def next_steps(data: dict[str, Any], limit: int = 5) -> list[tuple[dict, dict]]:
    """The next unblocked not_started steps, in dependency order.

    Dependency order = declaration order of phases and steps (A1 writes STEPS.yaml
    in the order the work must happen). A step is excluded when its phase is
    waiting on another phase that is not yet verified or shipped.
    """
    done_phases = {
        p["id"] for p in (data.get("phases") or []) if p.get("status") in DONE_STATUSES
    }
    out = []
    for phase, step in iter_steps(data):
        if step["status"] != "not_started":
            continue
        waiting = [str(b) for b in (phase.get("blocked_by") or []) if str(b) not in done_phases]
        if waiting:
            continue
        out.append((phase, step))
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def cell(value: Any) -> str:
    """One markdown table cell: never empty, never breaks the table."""
    if isinstance(value, (list, tuple)):
        text = ", ".join(str(v) for v in value)
    elif value is None:
        text = ""
    else:
        text = str(value)
    text = text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()
    return text or EMPTY


def render(data: dict[str, Any], digest: str, generated_at: str) -> str:
    phases = data.get("phases") or []
    counts = tally(data)
    total = total_steps(data)
    pct = shipped_percent(data)
    no_evidence = claimed_without_evidence(data)
    blocked = blocked_steps(data)
    upcoming = next_steps(data)

    lines: list[str] = []
    add = lines.append

    # --- header -----------------------------------------------------------
    add("# Run Pipeline v2 — Tracker")
    add("")
    add("<!-- GENERATED FILE. DO NOT EDIT BY HAND. -->")
    add("<!-- Rebuild: python3 scripts/program/update_tracker.py -->")
    add("<!-- Source of truth: docs/program/run-pipeline-v2/STEPS.yaml -->")
    add("")
    add(f"{GENERATED_PREFIX} {generated_at}")
    add(f"STEPS.yaml sha256: `{digest}`")
    add(f"STEPS.yaml says updated: {cell(data.get('updated'))}")
    add(f"Program: {cell(data.get('program'))}")
    add(f"Claimed without evidence: **{len(no_evidence)}**")
    add("")

    # --- progress ---------------------------------------------------------
    add("## Progress")
    add("")
    add(f"**{counts['shipped']} of {total} steps shipped ({pct}%).**")
    add("")
    add("| Status | Steps |")
    add("|---|---|")
    for status in STATUSES:
        add(f"| {STATUS_LABEL[status]} | {counts[status]} |")
    add(f"| **total** | **{total}** |")
    add("")
    add(
        f"Blocked steps: {len(blocked)}. "
        f"Steps claiming verified/shipped with no evidence: {len(no_evidence)}."
    )
    add("")

    # --- phases -----------------------------------------------------------
    add("## Phases")
    add("")
    add("| Phase | Title | Status | Steps done/total | Blocked by | Legal gate |")
    add("|---|---|---|---|---|---|")
    if not phases:
        add(f"| {EMPTY} | no phases in STEPS.yaml | {EMPTY} | 0/0 | {EMPTY} | {EMPTY} |")
    for phase in phases:
        steps = phase.get("steps") or []
        done = sum(1 for s in steps if s["status"] in DONE_STATUSES)
        legal = "YES" if phase.get("legal_gate") else "no"
        add(
            f"| {cell(phase['id'])} | {cell(phase['title'])} "
            f"| {cell(STATUS_LABEL.get(phase['status'], phase['status']))} "
            f"| {done}/{len(steps)} | {cell(phase.get('blocked_by'))} | {legal} |"
        )
    add("")

    # --- steps per phase --------------------------------------------------
    add("## Steps")
    add("")
    for phase in phases:
        legal = " — **LEGAL GATE**" if phase.get("legal_gate") else ""
        add(f"### {cell(phase['id'])} {cell(phase['title'])}{legal}")
        add("")
        req = str(phase.get("owner_requirement") or "").strip()
        if req:
            add(f"Owner requirement: {cell(req)}")
            add("")
        add("| Step | Title | Status | Evidence | Tests | Agent | Completed |")
        add("|---|---|---|---|---|---|---|")
        steps = phase.get("steps") or []
        if not steps:
            add(f"| {EMPTY} | no steps yet | {EMPTY} | {EMPTY} | {EMPTY} | {EMPTY} | {EMPTY} |")
        for step in steps:
            add(
                f"| {cell(step['id'])} | {cell(step['title'])} "
                f"| {cell(STATUS_LABEL.get(step['status'], step['status']))} "
                f"| {cell(step.get('evidence'))} | {cell(step.get('tests'))} "
                f"| {cell(step.get('agent'))} | {cell(step.get('completed'))} |"
            )
        add("")

    # --- blocked ----------------------------------------------------------
    add("## BLOCKED")
    add("")
    if not blocked:
        add("No blocked steps.")
    else:
        add("| Step | Title | Phase | Blocked by |")
        add("|---|---|---|---|")
        for phase, step, blocker in blocked:
            add(
                f"| {cell(step['id'])} | {cell(step['title'])} "
                f"| {cell(phase['id'])} | {cell(blocker)} |"
            )
    add("")

    # --- the anti-bullshit control ---------------------------------------
    add("## CLAIMED WITHOUT EVIDENCE")
    add("")
    add(
        "Steps marked verified or shipped whose `evidence` field is empty. "
        "A step here is a claim with nothing behind it — ask for the evidence package."
    )
    add("")
    if not no_evidence:
        add("None. Every verified or shipped step carries evidence.")
    else:
        add("| Step | Title | Status | Phase | Agent |")
        add("|---|---|---|---|---|")
        for phase, step in no_evidence:
            add(
                f"| {cell(step['id'])} | {cell(step['title'])} "
                f"| {cell(STATUS_LABEL.get(step['status'], step['status']))} "
                f"| {cell(phase['id'])} | {cell(step.get('agent'))} |"
            )
    add("")

    # --- next -------------------------------------------------------------
    add("## NEXT 5 STEPS")
    add("")
    add("The next unblocked not-started steps, in dependency order.")
    add("")
    if not upcoming:
        add("Nothing queued: every step is started, done or blocked.")
    else:
        add("| # | Step | Title | Phase | Acceptance |")
        add("|---|---|---|---|---|")
        for n, (phase, step) in enumerate(upcoming, start=1):
            add(
                f"| {n} | {cell(step['id'])} | {cell(step['title'])} "
                f"| {cell(phase['id'])} | {cell(step.get('acceptance'))} |"
            )
    add("")

    return "\n".join(lines) + "\n"


def mask_volatile(text: str) -> str:
    """Blank the one volatile line so two generations can be compared."""
    out = []
    for line in text.splitlines():
        out.append(GENERATED_PREFIX if line.startswith(GENERATED_PREFIX) else line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_write(steps_path: Path, tracker_path: Path) -> int:
    data, digest = load_steps(steps_path)
    text = render(data, digest, _now())
    tracker_path.parent.mkdir(parents=True, exist_ok=True)
    tracker_path.write_text(text, encoding="utf-8")
    counts = tally(data)
    print(
        f"Wrote {tracker_path.relative_to(ROOT) if tracker_path.is_relative_to(ROOT) else tracker_path}"
        f" — {counts['shipped']}/{total_steps(data)} steps shipped"
        f" ({shipped_percent(data)}%), {len(claimed_without_evidence(data))} claimed without evidence."
    )
    return 0


def cmd_check(steps_path: Path, tracker_path: Path) -> int:
    data, digest = load_steps(steps_path)
    fresh = render(data, digest, _now())
    if not tracker_path.exists():
        print(
            f"STALE: {tracker_path} does not exist. "
            "Run: python3 scripts/program/update_tracker.py",
            file=sys.stderr,
        )
        return 1
    on_disk = tracker_path.read_text(encoding="utf-8")
    if mask_volatile(on_disk) == mask_volatile(fresh):
        print("TRACKER.md is current.")
        return 0
    diff = difflib.unified_diff(
        mask_volatile(on_disk).splitlines(),
        mask_volatile(fresh).splitlines(),
        fromfile="TRACKER.md (on disk)",
        tofile="TRACKER.md (regenerated)",
        lineterm="",
    )
    print("STALE: TRACKER.md does not match STEPS.yaml.", file=sys.stderr)
    for line in diff:
        print(line, file=sys.stderr)
    print(
        "\nRun: python3 scripts/program/update_tracker.py",
        file=sys.stderr,
    )
    return 1


def cmd_set(
    steps_path: Path,
    tracker_path: Path,
    step_id: str,
    status: str,
    evidence: str | None,
    agent: str | None,
    today: str,
) -> int:
    data, _digest = load_steps(steps_path)
    if status not in STATUSES:
        raise TrackerError(
            f"'{status}' is not a valid status. Use one of: {', '.join(STATUSES)}."
        )
    target = None
    for _phase, step in iter_steps(data):
        if step["id"] == step_id:
            target = step
            break
    if target is None:
        known = ", ".join(s["id"] for _p, s in iter_steps(data)) or "(none)"
        raise TrackerError(f"No step with id '{step_id}' in {steps_path}. Known ids: {known}.")

    new_evidence = evidence if evidence is not None else str(target.get("evidence") or "")
    if status in EVIDENCE_REQUIRED and not new_evidence.strip():
        raise TrackerError(
            f"Refusing to set {step_id} to '{status}' with no evidence. "
            "Pass --evidence \"<commands run, exit codes, test counts, commit>\"."
        )

    target["status"] = status
    if evidence is not None:
        target["evidence"] = evidence
    if agent is not None:
        target["agent"] = agent
    if status in EVIDENCE_REQUIRED:
        target["completed"] = today

    steps_path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False, width=100),
        encoding="utf-8",
    )
    print(f"{step_id} -> {status}" + (f" (completed {today})" if status in EVIDENCE_REQUIRED else ""))
    return cmd_write(steps_path, tracker_path)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="update_tracker.py",
        description="Generate docs/program/run-pipeline-v2/TRACKER.md from STEPS.yaml.",
    )
    p.add_argument("--steps", type=Path, default=DEFAULT_STEPS, help="path to STEPS.yaml")
    p.add_argument("--tracker", type=Path, default=DEFAULT_TRACKER, help="path to TRACKER.md")
    p.add_argument(
        "--check",
        action="store_true",
        help="do not write; exit 1 with a diff if TRACKER.md is stale",
    )
    p.add_argument(
        "--set",
        nargs=2,
        metavar=("STEP_ID", "STATUS"),
        help="set one step's status in STEPS.yaml, then regenerate TRACKER.md",
    )
    p.add_argument("--evidence", help="evidence for the step (required for verified/shipped)")
    p.add_argument("--agent", help="agent that did the work")
    p.add_argument(
        "--today",
        default=None,
        help="date stamped into `completed` (YYYY-MM-DD). Defaults to today; "
        "set it only to pin the clock in a test.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.check and args.set:
        print("ERROR: --check and --set cannot be combined.", file=sys.stderr)
        return 1
    today = args.today or _dt.date.today().isoformat()
    try:
        if args.set:
            return cmd_set(
                args.steps,
                args.tracker,
                args.set[0],
                args.set[1],
                args.evidence,
                args.agent,
                today,
            )
        if args.check:
            return cmd_check(args.steps, args.tracker)
        return cmd_write(args.steps, args.tracker)
    except TrackerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
