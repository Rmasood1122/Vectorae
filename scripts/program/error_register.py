#!/usr/bin/env python3
"""Error register for the Run Pipeline v2 program (agent REG).

Keeps one row per defect found by any agent on the program: what is wrong, how
big it is, whether it is fixed, and -- when it is not -- which agent has been
asked to fix it. Deliberately mirrors the conventions of
`evals/vectorae/gap_register.csv` (CSV source of truth, a generated prose view
beside it, a `status` column that a reader can grep) so the two registers read
the same way. This file never touches that register, nor STATUS.md.

Standard library only (R-C3). No network, no clock reads outside `--today`
(R-G6): every command takes an explicit `--today` so a test can pin the date
(MEMORY.md M-69).

Usage:
    python3 scripts/program/error_register.py <command> [options]

Commands: add, assign, resolve, verify, reject, unfixed, report
Every command exits non-zero with a plain one-line message on bad input.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CSV = ROOT / "docs" / "program" / "run-pipeline-v2" / "ERROR-REGISTER.csv"
DEFAULT_MD = ROOT / "docs" / "program" / "run-pipeline-v2" / "ERROR-REGISTER.md"

FIELDS = [
    "id",
    "found_at",
    "found_by",
    "phase",
    "area",
    "location",
    "summary",
    "failure_scenario",
    "severity",
    "confidence",
    "proof",
    "introduced_by",
    "status",
    "assigned_to",
    "fixed_at",
    "fix_evidence",
    "verified_by",
]

# The owner's three words, exactly.
SEVERITIES = ("big", "medium", "small")
CONFIDENCES = ("confirmed", "plausible")
STATUSES = ("open", "assigned", "fixed", "wont_fix", "not_real")
UNFIXED_STATUSES = ("open", "assigned")

# Lower sorts first in `unfixed`.
SEVERITY_RANK = {"big": 0, "medium": 1, "small": 2}


class RegisterError(Exception):
    """A plain, reportable failure. Never surfaces as a traceback."""


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------


def read_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise RegisterError(
            f"no register at {path} -- create it with `add`, or pass --csv"
        )
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None:
            raise RegisterError(f"register at {path} is empty: no header row")
        missing = [f for f in FIELDS if f not in reader.fieldnames]
        if missing:
            raise RegisterError(
                f"register at {path} is missing column(s): {', '.join(missing)}"
            )
        return [{f: (row.get(f) or "").strip() for f in FIELDS} for row in reader]


def write_rows(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({f: row.get(f, "") for f in FIELDS})


def find(rows: list[dict[str, str]], defect_id: str) -> dict[str, str]:
    for row in rows:
        if row["id"] == defect_id:
            return row
    raise RegisterError(f"no defect {defect_id} in the register")


def today_of(args: argparse.Namespace) -> str:
    if getattr(args, "today", None):
        value = args.today
        try:
            date.fromisoformat(value)
        except ValueError:
            raise RegisterError(f"--today must be an ISO date (YYYY-MM-DD), got {value!r}")
        return value
    return date.today().isoformat()


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def cmd_add(args: argparse.Namespace) -> str:
    path = Path(args.csv)
    rows = read_rows(path) if path.exists() else []

    if not args.id:
        raise RegisterError("add needs --id (for example E-0001)")
    if any(r["id"] == args.id for r in rows):
        raise RegisterError(f"duplicate id {args.id}: ids are stable and never reused")
    if args.severity not in SEVERITIES:
        raise RegisterError(
            f"severity must be one of {', '.join(SEVERITIES)}, got {args.severity!r}"
        )
    if args.confidence not in CONFIDENCES:
        raise RegisterError(
            f"confidence must be one of {', '.join(CONFIDENCES)}, got {args.confidence!r}"
        )
    if args.status not in STATUSES:
        raise RegisterError(
            f"status must be one of {', '.join(STATUSES)}, got {args.status!r}"
        )
    if args.status == "fixed":
        raise RegisterError(
            "a defect cannot be added as fixed: add it, then prove the fix with `resolve`"
        )
    if args.confidence == "confirmed" and not args.proof:
        raise RegisterError(
            "confidence=confirmed means proved by execution: supply --proof "
            "(the command and its exit code)"
        )

    rows.append(
        {
            "id": args.id,
            "found_at": today_of(args),
            "found_by": args.found_by,
            "phase": args.phase,
            "area": args.area,
            "location": args.location,
            "summary": args.summary,
            "failure_scenario": args.failure_scenario,
            "severity": args.severity,
            "confidence": args.confidence,
            "proof": args.proof,
            "introduced_by": args.introduced_by,
            "status": args.status,
            "assigned_to": "",
            "fixed_at": "",
            "fix_evidence": "",
            "verified_by": "",
        }
    )
    write_rows(path, rows)
    return f"added {args.id} ({args.severity}, {args.confidence}, {args.status})"


def cmd_assign(args: argparse.Namespace) -> str:
    path = Path(args.csv)
    rows = read_rows(path)
    row = find(rows, args.id)
    if row["status"] == "fixed":
        raise RegisterError(
            f"{args.id} is already fixed: nothing to assign (reopen it by hand if the fix failed)"
        )
    if row["status"] in ("wont_fix", "not_real"):
        raise RegisterError(f"{args.id} is {row['status']}: reopen it before assigning")
    if not args.to:
        raise RegisterError("assign needs --to (the agent asked to fix it)")
    row["status"] = "assigned"
    row["assigned_to"] = args.to
    write_rows(path, rows)
    return f"assigned {args.id} to {args.to}"


def cmd_resolve(args: argparse.Namespace) -> str:
    path = Path(args.csv)
    rows = read_rows(path)
    row = find(rows, args.id)
    if not args.evidence or not args.evidence.strip():
        raise RegisterError(
            f"refusing to mark {args.id} fixed with no fix_evidence: name the test that "
            "failed before the fix and passes after, with exit codes "
            "(CLAUDE.md: generated code is not a fix)"
        )
    if row["status"] == "not_real":
        raise RegisterError(f"{args.id} is not_real: it cannot be fixed")
    row["status"] = "fixed"
    row["fixed_at"] = today_of(args)
    row["fix_evidence"] = args.evidence.strip()
    if args.by:
        row["assigned_to"] = args.by
    write_rows(path, rows)
    return f"fixed {args.id} on {row['fixed_at']}"


def cmd_verify(args: argparse.Namespace) -> str:
    path = Path(args.csv)
    rows = read_rows(path)
    row = find(rows, args.id)
    if row["status"] != "fixed":
        raise RegisterError(
            f"{args.id} is {row['status']}, not fixed: there is no fix to verify"
        )
    if not args.by:
        raise RegisterError("verify needs --by (the agent that verified the fix)")
    row["verified_by"] = args.by
    write_rows(path, rows)
    return f"{args.id} verified by {args.by}"


def cmd_reject(args: argparse.Namespace) -> str:
    path = Path(args.csv)
    rows = read_rows(path)
    row = find(rows, args.id)
    if not args.reason or not args.reason.strip():
        raise RegisterError(
            f"refusing to reject {args.id} with no reason: say what proved it is not real"
        )
    if row["status"] == "fixed":
        raise RegisterError(
            f"{args.id} is already fixed: a fixed defect was real enough to change code"
        )
    row["status"] = "not_real"
    row["verified_by"] = args.by or row["verified_by"]
    row["fix_evidence"] = f"NOT REAL ({today_of(args)}): {args.reason.strip()}"
    write_rows(path, rows)
    return f"{args.id} recorded as not_real"


def unfixed_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Open or assigned, ranked by severity then age (oldest first)."""
    pending = [r for r in rows if r["status"] in UNFIXED_STATUSES]
    return sorted(
        pending,
        key=lambda r: (SEVERITY_RANK.get(r["severity"], 9), r["found_at"], r["id"]),
    )


def cmd_unfixed(args: argparse.Namespace) -> str:
    rows = read_rows(Path(args.csv))
    pending = unfixed_rows(rows)
    lines: list[str] = []
    if not pending:
        lines.append("No unfixed defects: every row is fixed, wont_fix or not_real.")
        return "\n".join(lines)
    lines.append(f"{len(pending)} unfixed defect(s), worst and oldest first:")
    lines.append("")
    for row in pending:
        lines.append(
            f"{row['id']}  [{row['severity']}/{row['confidence']}]  found {row['found_at']}"
            f" by {row['found_by']}  phase {row['phase']}"
        )
        lines.append(f"    {row['summary']}")
        lines.append(f"    location: {row['location'] or '(none recorded)'}")
        if row["failure_scenario"]:
            lines.append(f"    fails when: {row['failure_scenario']}")
        owner = row["assigned_to"] or "UNASSIGNED"
        lines.append(f"    HAND-OFF: agent {owner} must fix {row['id']} ({row['severity']}).")
        if not row["assigned_to"]:
            lines.append(
                f"    -> nobody is on this yet. Assign it: error_register.py assign"
                f" --id {row['id']} --to <AGENT>"
            )
        lines.append("")
    return "\n".join(lines).rstrip()


def fixed_without_proof(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [r for r in rows if r["status"] == "fixed" and not r["fix_evidence"].strip()]


def age_days(found_at: str, today: str) -> int | None:
    try:
        return (date.fromisoformat(today) - date.fromisoformat(found_at)).days
    except ValueError:
        return None


def cmd_report(args: argparse.Namespace) -> str:
    path = Path(args.csv)
    rows = read_rows(path)
    today = today_of(args)
    md_path = Path(args.out)

    by_sev = Counter(r["severity"] for r in rows)
    by_status = Counter(r["status"] for r in rows)
    pending = unfixed_rows(rows)
    unverified = [r for r in rows if r["status"] == "fixed" and not r["verified_by"]]
    unproven = fixed_without_proof(rows)

    out: list[str] = []
    out.append("# Run Pipeline v2 — ERROR REGISTER")
    out.append("")
    out.append(
        f"Generated from `docs/program/run-pipeline-v2/ERROR-REGISTER.csv` on {today} by "
        "`scripts/program/error_register.py report`. **Do not edit this file by hand** — "
        "edit the CSV through the CLI and regenerate. The CSV is the source of truth, "
        "as `evals/vectorae/gap_register.csv` is for the gap register."
    )
    out.append("")
    out.append(f"Total defects on record: **{len(rows)}**.")
    out.append("")

    out.append("## Counts by severity")
    out.append("")
    out.append("| severity | count |")
    out.append("|---|---|")
    for sev in SEVERITIES:
        out.append(f"| {sev} | {by_sev.get(sev, 0)} |")
    out.append("")

    out.append("## Counts by status")
    out.append("")
    out.append("| status | count |")
    out.append("|---|---|")
    for st in STATUSES:
        out.append(f"| {st} | {by_status.get(st, 0)} |")
    out.append("")

    out.append("## Who introduced what")
    out.append("")
    out.append(
        "Counted from the `introduced_by` column. The owner asked for a record of who makes "
        "each error, so this is that record. `PRE-EXISTING` and `UNKNOWN` are not agents."
    )
    out.append("")
    out.append("| introduced_by | defects | big | medium | small |")
    out.append("|---|---|---|---|---|")
    origins = Counter(r["introduced_by"] or "UNKNOWN" for r in rows)
    for origin, count in sorted(origins.items(), key=lambda kv: (-kv[1], kv[0])):
        sevs = Counter(
            r["severity"] for r in rows if (r["introduced_by"] or "UNKNOWN") == origin
        )
        out.append(
            f"| {origin} | {count} | {sevs.get('big', 0)} | {sevs.get('medium', 0)} | "
            f"{sevs.get('small', 0)} |"
        )
    out.append("")
    out.append(
        "**A screen is not a verification.** Several rows here were caught only because two "
        "controls disagreed about the same work: a high output-quality score, or a "
        "`CONFIRMED` self-label, sat on top of a claim that a source check then falsified. "
        "Those controls measure different things -- whether a document is well-evidenced in "
        "FORM, and whether its claims hold in SUBSTANCE -- and the gap between them is itself "
        "the finding. It is why the programme runs separate verifiers rather than one "
        "reviewer. A row whose `confidence` is `confirmed` is a claim about evidence, not a "
        "guarantee: read its `proof` field before you rely on it."
    )
    out.append("")
    out.append(
        "**Where the defects actually are.** In every verified document so far the CONCLUSION "
        "survived and the REASONING did not: headline numbers understated in the author's own "
        "favour, absolute claims falsified by the author's own bibliography, quotes absent "
        "from the pages they cite, and prices mislabelled MEASURED. So this fleet's documents "
        "are more reliable than their citations, and it is the citations that need checking, "
        "not the conclusions. Two claims relayed to the owner have had to be REVERSED after a "
        "verifier re-checked them, which is why a relayed finding is recorded here against "
        "whoever asserted it, not only against the code it was asserted about."
    )
    out.append("")

    out.append("## Age histogram (unfixed defects only)")
    out.append("")
    buckets = {"0 days": 0, "1-3 days": 0, "4-7 days": 0, "8-30 days": 0, "over 30 days": 0}
    unknown_age = 0
    for row in pending:
        days = age_days(row["found_at"], today)
        if days is None:
            unknown_age += 1
        elif days <= 0:
            buckets["0 days"] += 1
        elif days <= 3:
            buckets["1-3 days"] += 1
        elif days <= 7:
            buckets["4-7 days"] += 1
        elif days <= 30:
            buckets["8-30 days"] += 1
        else:
            buckets["over 30 days"] += 1
    out.append("| age | count |")
    out.append("|---|---|")
    for label, count in buckets.items():
        cell = f"{count} {'#' * count}".rstrip()
        out.append(f"| {label} | {cell} |")
    if unknown_age:
        out.append(f"| unparseable found_at | {unknown_age} |")
    out.append("")

    out.append("## Unfixed defects")
    out.append("")
    if not pending:
        out.append("None. Every row is fixed, wont_fix or not_real.")
    else:
        out.append("| id | sev | status | assigned_to | phase | area | summary |")
        out.append("|---|---|---|---|---|---|---|")
        for row in pending:
            out.append(
                f"| {row['id']} | {row['severity']} | {row['status']} | "
                f"{row['assigned_to'] or '(nobody)'} | {row['phase']} | {row['area']} | "
                f"{md_cell(row['summary'])} |"
            )
    out.append("")

    out.append("## Fixes claimed with no independent verifier")
    out.append("")
    if not unverified:
        out.append("None: every fixed defect has a `verified_by`.")
    else:
        out.append("| id | sev | fixed_at | fix_evidence |")
        out.append("|---|---|---|---|")
        for row in unverified:
            out.append(
                f"| {row['id']} | {row['severity']} | {row['fixed_at']} | "
                f"{md_cell(row['fix_evidence'])} |"
            )
    out.append("")

    out.append("## FIXED WITHOUT PROOF")
    out.append("")
    out.append(
        "This section exists to catch **hand-edits**. `resolve` refuses to set "
        "`status=fixed` without `fix_evidence`, so a row here cannot have been created "
        "through the CLI: someone edited the CSV directly. Treat every row below as "
        "NOT VERIFIED (CLAUDE.md evidence package item 5)."
    )
    out.append("")
    if not unproven:
        out.append("None.")
    else:
        out.append("| id | sev | fixed_at | assigned_to |")
        out.append("|---|---|---|---|")
        for row in unproven:
            out.append(
                f"| {row['id']} | {row['severity']} | {row['fixed_at']} | "
                f"{row['assigned_to']} |"
            )
    out.append("")

    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return (
        f"wrote {md_path} ({len(rows)} defect(s), {len(pending)} unfixed, "
        f"{len(unproven)} fixed without proof)"
    )


def md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


# --------------------------------------------------------------------------
# cli
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="error_register.py",
        description="Run Pipeline v2 error register: record, assign, prove and report defects.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--csv", default=str(DEFAULT_CSV), help="register CSV path")
        p.add_argument("--today", default="", help="ISO date to stamp (pinned in tests)")

    p_add = sub.add_parser("add", help="append a defect")
    common(p_add)
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--found-by", dest="found_by", default="")
    p_add.add_argument("--phase", default="")
    p_add.add_argument("--area", default="")
    p_add.add_argument("--location", default="")
    p_add.add_argument("--summary", default="")
    p_add.add_argument("--failure-scenario", dest="failure_scenario", default="")
    p_add.add_argument("--severity", required=True)
    p_add.add_argument("--confidence", required=True)
    p_add.add_argument("--proof", default="")
    p_add.add_argument("--introduced-by", dest="introduced_by", default="UNKNOWN")
    p_add.add_argument("--status", default="open")
    p_add.set_defaults(func=cmd_add)

    p_assign = sub.add_parser("assign", help="ask an agent to fix a defect")
    common(p_assign)
    p_assign.add_argument("--id", required=True)
    p_assign.add_argument("--to", default="")
    p_assign.set_defaults(func=cmd_assign)

    p_resolve = sub.add_parser("resolve", help="mark fixed; refuses without proof")
    common(p_resolve)
    p_resolve.add_argument("--id", required=True)
    p_resolve.add_argument("--evidence", default="")
    p_resolve.add_argument("--by", default="")
    p_resolve.set_defaults(func=cmd_resolve)

    p_verify = sub.add_parser("verify", help="record an independent verifier of a fix")
    common(p_verify)
    p_verify.add_argument("--id", required=True)
    p_verify.add_argument("--by", default="")
    p_verify.set_defaults(func=cmd_verify)

    p_reject = sub.add_parser("reject", help="record a defect as not real")
    common(p_reject)
    p_reject.add_argument("--id", required=True)
    p_reject.add_argument("--reason", default="")
    p_reject.add_argument("--by", default="")
    p_reject.set_defaults(func=cmd_reject)

    p_unfixed = sub.add_parser("unfixed", help="every open or assigned defect, with hand-offs")
    common(p_unfixed)
    p_unfixed.set_defaults(func=cmd_unfixed)

    p_report = sub.add_parser("report", help="regenerate ERROR-REGISTER.md")
    common(p_report)
    p_report.add_argument("--out", default=str(DEFAULT_MD))
    p_report.set_defaults(func=cmd_report)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        message = args.func(args)
    except RegisterError as exc:
        print(f"error_register: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error_register: {exc}", file=sys.stderr)
        return 2
    if message:
        print(message)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
