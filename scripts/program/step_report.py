#!/usr/bin/env python3
"""Step reports for the Run Pipeline v2 programme (agent REP).

One report per step, scaffolded from
`docs/program/run-pipeline-v2/REPORT-TEMPLATE.md` with the step's known facts
pre-filled and every evidence slot left as an explicit `TODO:` marker, so an
unfilled slot is visible rather than silently absent.

    python3 scripts/program/step_report.py --scaffold <step-id>
    python3 scripts/program/step_report.py --check <step-id>
    python3 scripts/program/step_report.py --weekly --today 2026-12-13

`--check` exits 1 when the step's status in STEPS.yaml is `verified` or
`shipped` while its report still carries a TODO marker: a step cannot be
reported complete on an unfinished report.

`--weekly` is a digest of the BUILD PROGRAMME for the owner of the build. It is
NOT the product's weekly update to the Owner and Manager promised by product
requirement P2 -- that is application code and is not built here. See the top of
REPORT-TEMPLATE.md.

pyyaml only (already in this repo's documented install line, CLAUDE.md
"Commands", and used by `evals/tools/registry_lint.py` and
`scripts/gate/quick_gate.py`): no new dependency (R-C3). No network, no wall
clock -- `--today` pins every date a test compares against (MEMORY.md M-69).
Every failure mode gives a plain one-line message and a non-zero exit, never a
traceback.

Reads `docs/program/run-pipeline-v2/COST-LEDGER.csv` when it exists; never
writes it (agent COST owns that file).
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - environment without the documented install
    print(
        "error: pyyaml is not installed. Run the install line in CLAUDE.md "
        "(pip install -r requirements.txt fakeredis pyyaml pytest pytest-asyncio pytest-mock)",
        file=sys.stderr,
    )
    raise SystemExit(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
PROGRAM_DIR = REPO_ROOT / "docs" / "program" / "run-pipeline-v2"
DEFAULT_STEPS = PROGRAM_DIR / "STEPS.yaml"
DEFAULT_TEMPLATE = PROGRAM_DIR / "REPORT-TEMPLATE.md"
DEFAULT_REPORTS = PROGRAM_DIR / "reports"
DEFAULT_COST_LEDGER = PROGRAM_DIR / "COST-LEDGER.csv"

BODY_BEGIN = "<!-- TEMPLATE BODY BEGINS -->"
BODY_END = "<!-- TEMPLATE BODY ENDS -->"
TODO_MARKER = "TODO:"

#: Statuses that mean "this step is finished", so its report may hold no TODO.
COMPLETE_STATUSES = {"verified", "shipped"}
#: Statuses that mean the step cannot proceed.
BLOCKED_STATUSES = {"blocked"}

DECISION_HEADING = "## What the owner must decide or do next"
NOT_DONE_HEADINGS = "## WHAT I DID NOT DO"
NO_DECISION = {"nothing", "nothing.", "none", "none."}


class ReportError(Exception):
    """A failure the user should read as one plain line, not a traceback."""


# --------------------------------------------------------------------------- #
# STEPS.yaml
# --------------------------------------------------------------------------- #


def load_steps(path: Path) -> dict[str, Any]:
    """Return the parsed STEPS.yaml, or raise ReportError with a plain message."""
    if not path.exists():
        raise ReportError(
            f"{path} does not exist. Agent A1 owns STEPS.yaml; nothing can be "
            "scaffolded until it lands."
        )
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReportError(f"cannot read {path}: {exc}") from exc
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        first = str(exc).splitlines()[0] if str(exc) else "unparseable YAML"
        raise ReportError(f"{path} is not valid YAML: {first}") from exc
    if data is None:
        raise ReportError(f"{path} is empty; it must hold a 'phases' list.")
    if not isinstance(data, dict):
        raise ReportError(f"{path} must be a mapping with a 'phases' key, not {type(data).__name__}.")
    phases = data.get("phases")
    if phases is None:
        raise ReportError(f"{path} has no 'phases' key.")
    if not isinstance(phases, list):
        raise ReportError(f"{path}: 'phases' must be a list, not {type(phases).__name__}.")
    return data


def index_steps(data: dict[str, Any], path: Path) -> list[dict[str, Any]]:
    """Flatten phases -> steps into an ordered list, each carrying its phase."""
    flat: list[dict[str, Any]] = []
    for pos, phase in enumerate(data.get("phases") or []):
        if not isinstance(phase, dict):
            raise ReportError(f"{path}: phase #{pos + 1} is not a mapping.")
        phase_id = str(phase.get("id", "")).strip()
        if not phase_id:
            raise ReportError(f"{path}: phase #{pos + 1} has no 'id'.")
        steps = phase.get("steps") or []
        if not isinstance(steps, list):
            raise ReportError(f"{path}: phase {phase_id} 'steps' must be a list.")
        for spos, step in enumerate(steps):
            if not isinstance(step, dict):
                raise ReportError(f"{path}: step #{spos + 1} of phase {phase_id} is not a mapping.")
            step_id = str(step.get("id", "")).strip()
            if not step_id:
                raise ReportError(f"{path}: step #{spos + 1} of phase {phase_id} has no 'id'.")
            flat.append({"step": step, "phase": phase, "step_id": step_id, "phase_id": phase_id})
    return flat


def find_step(flat: list[dict[str, Any]], step_id: str) -> dict[str, Any]:
    for pos, entry in enumerate(flat):
        if entry["step_id"] == step_id:
            entry = dict(entry)
            nxt = flat[pos + 1] if pos + 1 < len(flat) else None
            entry["next"] = nxt
            return entry
    known = ", ".join(e["step_id"] for e in flat) or "(none)"
    raise ReportError(f"unknown step id '{step_id}'. Known step ids: {known}")


# --------------------------------------------------------------------------- #
# Template
# --------------------------------------------------------------------------- #


def load_template_body(path: Path) -> str:
    if not path.exists():
        raise ReportError(f"{path} does not exist; the report template is required.")
    text = path.read_text(encoding="utf-8")
    if BODY_BEGIN not in text or BODY_END not in text:
        raise ReportError(
            f"{path} has no '{BODY_BEGIN}' / '{BODY_END}' pair; the template body "
            "cannot be located."
        )
    body = text.split(BODY_BEGIN, 1)[1].split(BODY_END, 1)[0]
    return body.strip("\n")


def _as_lines(value: Any) -> str:
    """Render a YAML scalar or list as markdown list items, or an explicit marker."""
    if value is None or value == [] or value == "":
        return "- (none recorded in STEPS.yaml)"
    if isinstance(value, (list, tuple)):
        return "\n".join(f"- `{item}`" if isinstance(item, str) else f"- {item}" for item in value)
    return f"- {value}"


def render(entry: dict[str, Any], body: str, today: date) -> str:
    step = entry["step"]
    phase = entry["phase"]
    step_id = entry["step_id"]
    title = str(step.get("title", "")).strip() or "(no title in STEPS.yaml)"
    phase_title = str(phase.get("title", "")).strip() or "(no title in STEPS.yaml)"
    status = str(step.get("status", "")).strip() or "(no status in STEPS.yaml)"
    requirement = phase.get("owner_requirement")
    legal_gate = phase.get("legal_gate")
    blocked_by = phase.get("blocked_by")

    done = "DONE" if status in COMPLETE_STATUSES else "NOT DONE"

    out = body
    out = out.replace("# <step-id> — <step title>", f"# {step_id} — {title}")
    out = out.replace(
        "**STATUS: DONE | NOT DONE**",
        f"**STATUS: {done}**  (STEPS.yaml status: `{status}`)",
    )
    out = out.replace(
        "> TODO: owner_requirement, copied verbatim from STEPS.yaml",
        _quote(requirement)
        if requirement
        else "> TODO: owner_requirement is absent from STEPS.yaml for this phase — ask agent A1",
    )
    out = out.replace(
        "Phase: `<phase-id>` — <phase title>",
        f"Phase: `{entry['phase_id']}` — {phase_title}",
    )

    nxt = entry.get("next")
    next_text = (
        f"`{nxt['step_id']}` — {str(nxt['step'].get('title', '')).strip()}"
        if nxt
        else "none — this is the last step in STEPS.yaml"
    )
    out = out.replace(
        "TODO: the next step id and title, or \"none — phase complete\"", next_text
    )

    facts = [
        "## Step facts from STEPS.yaml (pre-filled, check them)",
        "",
        f"- Step id: `{step_id}`",
        f"- Status in STEPS.yaml: `{status}`",
        f"- Agent: `{step.get('agent', '(unassigned)')}`",
        f"- Estimated lines: `{step.get('estimate_lines', '(none)')}`",
        f"- Legal gate on this phase: `{legal_gate if legal_gate not in (None, '') else 'none recorded'}`",
        f"- Phase blocked_by: `{blocked_by if blocked_by not in (None, [], '') else 'nothing recorded'}`",
        "",
        "**Files this step was scoped to touch**",
        "",
        _as_lines(step.get("files")),
        "",
        "**Tests this step was scoped to carry**",
        "",
        _as_lines(step.get("tests")),
        "",
        "**Rules cited**",
        "",
        _as_lines(step.get("rules")),
        "",
        "**Acceptance**",
        "",
        _as_lines(step.get("acceptance")),
        "",
        "**Evidence required by STEPS.yaml**",
        "",
        _as_lines(step.get("evidence")),
        "",
    ]

    marker = "## Evidence package"
    out = out.replace(marker, "\n".join(facts) + "\n" + marker, 1)

    trailer = (
        f"\n\n<!-- step-report: id={step_id} scaffolded={today.isoformat()} "
        f"status={status} -->\n"
    )
    return out.rstrip("\n") + trailer


def _quote(text: Any) -> str:
    lines = str(text).strip().splitlines() or [""]
    return "\n".join(f"> {line}".rstrip() for line in lines)


# --------------------------------------------------------------------------- #
# Reports on disk
# --------------------------------------------------------------------------- #


def report_path(reports_dir: Path, step_id: str) -> Path:
    return reports_dir / f"{step_id}.md"


def todo_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if TODO_MARKER in line]


def trailer_date(text: str) -> date | None:
    for line in text.splitlines():
        if "<!-- step-report:" in line and "scaffolded=" in line:
            token = line.split("scaffolded=", 1)[1].split()[0].strip("-> ")
            try:
                return date.fromisoformat(token)
            except ValueError:
                return None
    return None


def section_body(text: str, heading: str) -> str:
    if heading not in text:
        return ""
    rest = text.split(heading, 1)[1]
    collected: list[str] = []
    for line in rest.splitlines()[1:]:
        if line.startswith("## ") or line.startswith("<!-- step-report:"):
            break
        collected.append(line.rstrip())
    return "\n".join(collected).strip()


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def cmd_scaffold(args: argparse.Namespace, today: date) -> int:
    data = load_steps(args.steps)
    flat = index_steps(data, args.steps)
    entry = find_step(flat, args.scaffold)
    body = load_template_body(args.template)
    target = report_path(args.reports_dir, entry["step_id"])
    if target.exists() and not args.force:
        print(f"error: {target} already exists. Pass --force to overwrite it.", file=sys.stderr)
        return 2
    try:
        args.reports_dir.mkdir(parents=True, exist_ok=True)
        target.write_text(render(entry, body, today), encoding="utf-8")
    except OSError as exc:
        print(f"error: cannot write {target}: {exc}", file=sys.stderr)
        return 2
    count = len(todo_lines(target.read_text(encoding="utf-8")))
    print(f"wrote {target} ({count} TODO marker(s) to fill)")
    return 0


def cmd_check(args: argparse.Namespace, today: date) -> int:
    data = load_steps(args.steps)
    flat = index_steps(data, args.steps)
    entry = find_step(flat, args.check)
    status = str(entry["step"].get("status", "")).strip()
    target = report_path(args.reports_dir, entry["step_id"])
    must_be_clean = status in COMPLETE_STATUSES

    if not target.exists():
        if must_be_clean:
            print(
                f"FAIL {entry['step_id']}: status is '{status}' but {target} does not exist.",
                file=sys.stderr,
            )
            return 1
        print(f"OK {entry['step_id']}: status '{status}', no report yet (not required).")
        return 0

    text = target.read_text(encoding="utf-8")
    todos = todo_lines(text)
    if must_be_clean and todos:
        print(
            f"FAIL {entry['step_id']}: status is '{status}' but {target} still carries "
            f"{len(todos)} TODO marker(s):",
            file=sys.stderr,
        )
        for line in todos:
            print(f"  {line}", file=sys.stderr)
        return 1
    if must_be_clean and NOT_DONE_HEADINGS not in text:
        print(
            f"FAIL {entry['step_id']}: {target} has no '{NOT_DONE_HEADINGS}' section.",
            file=sys.stderr,
        )
        return 1
    if todos:
        print(
            f"OK {entry['step_id']}: status '{status}', {len(todos)} TODO marker(s) "
            "still open (allowed until the step is verified or shipped)."
        )
        return 0
    print(f"OK {entry['step_id']}: status '{status}', report complete, no TODO markers.")
    return 0


def _short(path: Path) -> str:
    """Repo-relative where possible, absolute otherwise (tests run in a tmp dir)."""
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _blocker(value: Any) -> str:
    """One readable line for a phase's blocked_by, however it is spelled."""
    if value in (None, [], ""):
        return "no reason recorded"
    if isinstance(value, (list, tuple)):
        items = [str(v).strip() for v in value if str(v).strip()]
        if not items:
            return "no reason recorded"
        head = items[0]
        extra = f" (+{len(items) - 1} more)" if len(items) > 1 else ""
        return head + extra
    return str(value).strip()


def read_cost_ledger(path: Path) -> list[str]:
    """Summarise the cost ledger. Read-only; agent COST owns this file."""
    if not path.exists():
        return [f"No cost ledger at {_short(path)} — cost so far unknown."]
    try:
        rows = list(csv.DictReader(path.read_text(encoding="utf-8").splitlines()))
    except (OSError, csv.Error) as exc:
        return [f"Cost ledger {path.name} could not be read: {exc}"]
    if not rows:
        return [f"Cost ledger {path.name} has a header and no rows."]
    fields = [f for f in (rows[0].keys()) if f]
    lines = [f"Cost ledger {path.name}: {len(rows)} row(s), columns: {', '.join(fields)}."]
    for field in fields:
        lowered = field.lower()
        if any(key in lowered for key in ("unit_cost", "per_unit", "rate")):
            continue  # a per-unit rate: summing it would be meaningless
        if not any(key in lowered for key in ("usd", "cost", "minute", "token", "credit")):
            continue
        total = 0.0
        counted = 0
        for row in rows:
            value = (row.get(field) or "").strip().replace("$", "").replace(",", "")
            if not value:
                continue
            try:
                total += float(value)
            except ValueError:
                continue
            counted += 1
        if counted:
            lines.append(f"- {field}: {total:g} across {counted} row(s)")
    if len(lines) == 1:
        lines.append("- no numeric cost column recognised; read the ledger directly.")
    else:
        lines.append(
            "- naive column sums: a ledger row that breaks an earlier row down "
            "is counted twice. Read the ledger for the real total."
        )
    return lines


def cmd_weekly(args: argparse.Namespace, today: date) -> int:
    data = load_steps(args.steps)
    flat = index_steps(data, args.steps)
    start = today - timedelta(days=6)

    if not args.reports_dir.exists():
        print(f"error: {args.reports_dir} does not exist; there are no reports to roll up.", file=sys.stderr)
        return 2

    in_window: list[tuple[str, str, str]] = []  # (step_id, status, text)
    undated: list[str] = []
    for entry in flat:
        target = report_path(args.reports_dir, entry["step_id"])
        if not target.exists():
            continue
        text = target.read_text(encoding="utf-8")
        when = trailer_date(text)
        status = str(entry["step"].get("status", "")).strip()
        if when is None:
            undated.append(entry["step_id"])
            continue
        if start <= when <= today:
            in_window.append((entry["step_id"], status, text))

    shipped = [(sid, t) for sid, st, t in in_window if st in COMPLETE_STATUSES and not todo_lines(t)]
    incomplete = [(sid, st) for sid, st, t in in_window if st in COMPLETE_STATUSES and todo_lines(t)]
    blocked = [
        (e["step_id"], str(e["step"].get("status", "")).strip(), e["phase"].get("blocked_by"))
        for e in flat
        if str(e["step"].get("status", "")).strip() in BLOCKED_STATUSES
        or (e["phase"].get("blocked_by") not in (None, [], ""))
    ]

    decisions: list[tuple[str, str]] = []
    for sid, _st, text in in_window:
        body = section_body(text, DECISION_HEADING)
        if not body or body.lower() in NO_DECISION:
            continue
        decisions.append((sid, body))

    out: list[str] = []
    out.append(f"# Run Pipeline v2 — build-programme weekly digest, {start.isoformat()} to {today.isoformat()}")
    out.append("")
    out.append(
        "This is a digest of the BUILD PROGRAMME, for the owner of the build. It is "
        "NOT the product's weekly update to the Owner and Manager (requirement P2) — "
        "that is application code and is not built by this script."
    )
    out.append("")
    out.append(f"Reports in window: {len(in_window)}. Steps in STEPS.yaml: {len(flat)}.")
    out.append("")
    out.append("## Steps shipped")
    out.append("")
    out.extend([f"- `{sid}`" for sid, _ in shipped] or ["- none"])
    if incomplete:
        out.append("")
        out.append("## Steps marked complete on an UNFINISHED report (--check fails these)")
        out.append("")
        out.extend(f"- `{sid}` (status `{st}`)" for sid, st in incomplete)
    out.append("")
    out.append("## Steps blocked")
    out.append("")
    out.extend(
        [f"- `{sid}` (status `{st}`) — {_blocker(by)}" for sid, st, by in blocked] or ["- none"]
    )
    out.append("")
    out.append("## Decisions awaiting the owner")
    out.append("")
    if decisions:
        for sid, body in decisions:
            out.append(f"- `{sid}`: {body.splitlines()[0]}")
    else:
        out.append("- none")
    out.append("")
    out.append("## Cost so far")
    out.append("")
    out.extend(f"{line}" if line.startswith("-") else line for line in read_cost_ledger(args.cost_ledger))
    if undated:
        out.append("")
        out.append("## Reports with no scaffold date (not counted in the window)")
        out.append("")
        out.extend(f"- `{sid}`" for sid in undated)
    out.append("")
    print("\n".join(out))
    return 0


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="step_report.py",
        description=(
            "Scaffold, check and roll up Run Pipeline v2 step reports. "
            "--weekly digests the BUILD programme, not the product's P2 weekly update."
        ),
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scaffold", metavar="STEP_ID", help="write reports/<step-id>.md from the template")
    mode.add_argument("--check", metavar="STEP_ID", help="refuse a verified/shipped step whose report has TODOs")
    mode.add_argument("--weekly", action="store_true", help="roll the last seven days of reports into one digest")
    parser.add_argument("--steps", type=Path, default=DEFAULT_STEPS, help="path to STEPS.yaml")
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE, help="path to REPORT-TEMPLATE.md")
    parser.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS, help="directory of step reports")
    parser.add_argument("--cost-ledger", type=Path, default=DEFAULT_COST_LEDGER, help="path to COST-LEDGER.csv (read only)")
    parser.add_argument(
        "--today",
        default=None,
        help="pin the date as YYYY-MM-DD (required for --scaffold and --weekly; no wall clock is read)",
    )
    parser.add_argument("--force", action="store_true", help="overwrite an existing report")
    return parser


def resolve_today(raw: str | None, needed: bool) -> date:
    if raw is None:
        if needed:
            raise ReportError(
                "--scaffold and --weekly need --today YYYY-MM-DD; this script never "
                "reads the wall clock."
            )
        return date(1970, 1, 1)
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ReportError(f"--today must be YYYY-MM-DD, got '{raw}'.") from None


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        today = resolve_today(args.today, needed=bool(args.weekly or args.scaffold))
        if args.scaffold:
            return cmd_scaffold(args, today)
        if args.check:
            return cmd_check(args, today)
        return cmd_weekly(args, today)
    except ReportError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
