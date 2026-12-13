#!/usr/bin/env python3
"""Cost ledger for the Run Pipeline v2 programme.

Records what each programme step actually cost -- CI minutes, agent tokens,
provider calls -- so the next step is planned from the last one's measured
cost rather than from a guess.

Three commands:

    add      record one cost line
    report   totals by kind and by step, burn rate, most expensive step, and
             the estimated-vs-measured split
    advise   what comparable earlier steps cost, and the cheapest route for
             the step named

Design notes an editor should know:

* Standard library only (``csv``), per R-C3. No pandas, no yaml.
* ``source`` is either ``measured`` or ``estimated`` and is NOT optional.
  A ledger that cannot tell a measurement from a guess is worse than no
  ledger, because it launders the guess. ``report`` prints the split and
  refuses to present a total as measured when any part of it is estimated.
* ``cost_usd`` is recomputed from ``units * unit_cost_usd`` on every read.
  A stored figure that disagrees with its own arithmetic is a data error and
  is reported as one, not silently trusted (the row is what somebody typed;
  the product of its own two numbers is what it means).
* A missing CSV is a normal first-run state for ``add`` (the header is
  written) and a clean one-line error for ``report``/``advise``, never a
  traceback. An agent reading a traceback spends tokens on it.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import date, datetime
from pathlib import Path

FIELDS = [
    "date",
    "step_id",
    "kind",
    "what",
    "units",
    "unit_cost_usd",
    "cost_usd",
    "source",
    "notes",
]

KINDS = ("ci", "agent", "provider")
SOURCES = ("measured", "estimated")

DEFAULT_LEDGER = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "program"
    / "run-pipeline-v2"
    / "COST-LEDGER.csv"
)


class LedgerError(Exception):
    """A refusal with a sentence a human can act on."""


def today() -> date:
    """The clock, in one place so a test can pin it (M-69)."""
    return date.today()


# --------------------------------------------------------------------------
# reading and writing
# --------------------------------------------------------------------------


def _parse_float(raw: str, field: str, line: int) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise LedgerError(f"line {line}: {field} is not a number: {raw!r}")


def load(path: Path) -> list[dict]:
    """Every row, validated. Raises LedgerError, never a traceback."""
    if not path.exists():
        raise LedgerError(
            f"No ledger at {path}. Record the first cost with: "
            f"cost_ledger.py add --step-id <id> --kind ci --what <what> "
            f"--units <n> --unit-cost <usd> --source measured"
        )
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:  # unreadable file, not a crash
        raise LedgerError(f"Cannot read {path}: {exc}")

    reader = csv.DictReader(text.splitlines())
    if reader.fieldnames is None:
        raise LedgerError(f"{path} is empty: it has not even a header row.")
    missing = [f for f in FIELDS if f not in reader.fieldnames]
    if missing:
        raise LedgerError(
            f"{path} is missing column(s): {', '.join(missing)}. "
            f"Expected header: {','.join(FIELDS)}"
        )

    rows: list[dict] = []
    for n, raw in enumerate(reader, start=2):  # line 1 is the header
        if not any((raw.get(f) or "").strip() for f in FIELDS):
            continue  # blank line
        row = {f: (raw.get(f) or "").strip() for f in FIELDS}
        if not row["step_id"]:
            raise LedgerError(f"line {n}: step_id is empty.")
        if row["kind"] not in KINDS:
            raise LedgerError(
                f"line {n}: kind is {row['kind']!r}, expected one of {', '.join(KINDS)}."
            )
        if row["source"] not in SOURCES:
            raise LedgerError(
                f"line {n}: source is {row['source']!r}, expected "
                f"{' or '.join(SOURCES)}. A row that does not say whether it was "
                f"measured cannot be reported."
            )
        try:
            datetime.strptime(row["date"], "%Y-%m-%d")
        except ValueError:
            raise LedgerError(f"line {n}: date is {row['date']!r}, expected YYYY-MM-DD.")
        row["units"] = _parse_float(row["units"], "units", n)
        row["unit_cost_usd"] = _parse_float(row["unit_cost_usd"], "unit_cost_usd", n)
        stated = _parse_float(row["cost_usd"], "cost_usd", n)
        computed = row["units"] * row["unit_cost_usd"]
        # Tolerance is a tenth of a cent: the CSV stores 4dp.
        row["cost_usd"] = computed
        row["_stated_cost"] = stated
        row["_arithmetic_disagrees"] = abs(stated - computed) > 0.001
        row["_line"] = n
        rows.append(row)
    return rows


def append(path: Path, row: dict) -> None:
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({f: row[f] for f in FIELDS})


# --------------------------------------------------------------------------
# add
# --------------------------------------------------------------------------


def cmd_add(args: argparse.Namespace) -> int:
    if args.kind not in KINDS:
        raise LedgerError(f"--kind must be one of {', '.join(KINDS)}, not {args.kind!r}")
    if args.source not in SOURCES:
        raise LedgerError(
            f"--source must be {' or '.join(SOURCES)}, not {args.source!r}"
        )
    if args.units < 0:
        raise LedgerError("--units must not be negative.")
    if args.unit_cost < 0:
        raise LedgerError("--unit-cost must not be negative.")
    if not args.step_id.strip():
        raise LedgerError("--step-id must not be empty.")
    if not args.what.strip():
        raise LedgerError("--what must not be empty: a cost with no description "
                          "cannot inform the next step.")
    when = args.date or today().isoformat()
    try:
        datetime.strptime(when, "%Y-%m-%d")
    except ValueError:
        raise LedgerError(f"--date must be YYYY-MM-DD, not {when!r}")
    cost = args.units * args.unit_cost
    append(
        args.ledger,
        {
            "date": when,
            "step_id": args.step_id.strip(),
            "kind": args.kind,
            "what": args.what.strip(),
            "units": f"{args.units:g}",
            "unit_cost_usd": f"{args.unit_cost:.6f}".rstrip("0").rstrip("."),
            "cost_usd": f"{cost:.4f}",
            "source": args.source,
            "notes": (args.notes or "").strip(),
        },
    )
    print(
        f"{when}  {args.step_id}  {args.kind}  {args.what}  "
        f"{args.units:g} x ${args.unit_cost:g} = ${cost:.4f}  ({args.source})"
    )
    return 0


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------


def _sum(rows: list[dict]) -> float:
    return sum(r["cost_usd"] for r in rows)


def cmd_report(args: argparse.Namespace) -> int:
    rows = load(args.ledger)
    if not rows:
        print("Ledger has a header and no rows yet. Nothing to report.")
        return 0

    total = _sum(rows)
    measured = [r for r in rows if r["source"] == "measured"]
    estimated = [r for r in rows if r["source"] == "estimated"]

    print(f"Run Pipeline v2 cost ledger -- {args.ledger}")
    print(f"{len(rows)} rows, {rows[0]['date']} .. {max(r['date'] for r in rows)}")
    print()

    print("BY KIND")
    print(f"  {'kind':<10}{'rows':>6}{'USD':>12}{'share':>8}")
    for kind in KINDS:
        sel = [r for r in rows if r["kind"] == kind]
        if not sel:
            continue
        c = _sum(sel)
        print(f"  {kind:<10}{len(sel):>6}{c:>12.2f}{(c / total * 100 if total else 0):>7.1f}%")
    print(f"  {'TOTAL':<10}{len(rows):>6}{total:>12.2f}")
    print()

    print("BY STEP")
    by_step: dict[str, list[dict]] = {}
    for r in rows:
        by_step.setdefault(r["step_id"], []).append(r)
    print(f"  {'step':<14}{'rows':>6}{'USD':>12}  composition")
    for step in sorted(by_step, key=lambda s: -_sum(by_step[s])):
        sel = by_step[step]
        comp = ", ".join(
            f"{k} ${_sum([r for r in sel if r['kind'] == k]):.2f}"
            for k in KINDS
            if any(r["kind"] == k for r in sel)
        )
        print(f"  {step:<14}{len(sel):>6}{_sum(sel):>12.2f}  {comp}")
    print()

    # Burn rate over the span the ledger itself covers.
    dates = sorted({r["date"] for r in rows})
    first = datetime.strptime(dates[0], "%Y-%m-%d").date()
    last = max(datetime.strptime(dates[-1], "%Y-%m-%d").date(), today())
    days = (last - first).days + 1
    print("BURN RATE")
    if days < 7:
        print(f"  {days} day(s) covered -- too short to extrapolate. A per-day figure")
        print("  from this span would be an artefact of when rows were entered, not a")
        print("  rate, so none is printed.")
    else:
        print(f"  {days} day(s) covered: ${total / days:.2f}/day, "
              f"${total / days * 30:.2f}/30 days")
    print(f"  {len(by_step)} step(s) recorded: ${total / len(by_step):.2f} per step (mean)")
    print()

    worst_step = max(by_step, key=lambda s: _sum(by_step[s]))
    worst_row = max(rows, key=lambda r: r["cost_usd"])
    print("MOST EXPENSIVE")
    print(f"  step: {worst_step}  ${_sum(by_step[worst_step]):.2f}")
    print(f"  line: {worst_row['step_id']} / {worst_row['what']}  "
          f"${worst_row['cost_usd']:.2f}  ({worst_row['source']})")
    print()

    # The split exists so nobody quotes a guess as a measurement.
    mc, ec = _sum(measured), _sum(estimated)
    print("ESTIMATED VS MEASURED")
    print(f"  measured   {len(measured):>4} rows  ${mc:>9.2f}  "
          f"{(mc / total * 100 if total else 0):.1f}% of the total")
    print(f"  estimated  {len(estimated):>4} rows  ${ec:>9.2f}  "
          f"{(ec / total * 100 if total else 0):.1f}% of the total")
    if estimated:
        print(f"  ${total:.2f} is NOT a measured total: {len(estimated)} row(s) are "
              f"estimates (${ec:.2f}).")
        print(f"  The measured floor is ${mc:.2f}. An estimate priced at $0.00 is still "
              f"an estimate, not a zero.")
    else:
        print("  Every row is measured.")

    bad = [r for r in rows if r["_arithmetic_disagrees"]]
    if bad:
        print()
        print("DATA ERRORS (cost_usd does not equal units x unit_cost_usd; "
              "the product was used)")
        for r in bad:
            print(f"  line {r['_line']}: stored ${r['_stated_cost']:.4f}, "
                  f"arithmetic ${r['cost_usd']:.4f}  [{r['step_id']} {r['what']}]")
    return 0


# --------------------------------------------------------------------------
# advise
# --------------------------------------------------------------------------


def cmd_advise(args: argparse.Namespace) -> int:
    rows = load(args.ledger)
    step = args.step_id.strip()
    own = [r for r in rows if r["step_id"] == step]
    prior = [r for r in rows if r["step_id"] != step]

    print(f"ADVICE FOR {step}")
    print()
    if own:
        print(f"This step already has {len(own)} row(s) costing ${_sum(own):.2f}:")
        for r in sorted(own, key=lambda r: -r["cost_usd"]):
            print(f"  {r['date']}  {r['kind']:<9}{r['what'][:42]:<44}"
                  f"${r['cost_usd']:>8.2f}  {r['source']}")
        print()

    if not prior:
        print("No comparable earlier step is on record, so there is nothing to plan")
        print("from. Record this step's cost as you go; the next one will have a")
        print("baseline. Until then every figure for this step is an ESTIMATE.")
        return 0

    by_step: dict[str, list[dict]] = {}
    for r in prior:
        by_step.setdefault(r["step_id"], []).append(r)
    costs = sorted(((_sum(v), k) for k, v in by_step.items()), reverse=True)
    mean = sum(c for c, _ in costs) / len(costs)
    cheapest_cost, cheapest = costs[-1]
    dearest_cost, dearest = costs[0]

    print(f"WHAT {len(costs)} COMPARABLE EARLIER STEP(S) ACTUALLY COST")
    for c, k in costs:
        sel = by_step[k]
        est = [r for r in sel if r["source"] == "estimated"]
        m = _sum([r for r in sel if r["source"] == "measured"])
        # Keyed on row count, not cost: an estimate priced at $0.00 is still an
        # estimate, and a step made only of those must not read "measured".
        if not est:
            tag = "measured"
        elif len(est) == len(sel):
            tag = "estimated"
        else:
            tag = f"${m:.2f} measured, {len(est)} row(s) estimated"
        print(f"  {k:<14}${c:>9.2f}   ({tag})")
    print(f"  {'mean':<14}${mean:>9.2f}")
    print()

    print("WHAT THIS STEP SHOULD COST")
    print(f"  plan on about ${mean:.2f}; ${cheapest_cost:.2f} was achieved on "
          f"{cheapest} and ${dearest_cost:.2f} went wrong on {dearest}.")
    print()

    print("CHEAPEST ROUTE")
    ci = [r for r in prior if r["kind"] == "ci"]
    agent = [r for r in prior if r["kind"] == "agent"]
    if ci and _sum(ci) >= _sum(agent):
        print(f"  CI dominates earlier steps (${_sum(ci):.2f} of ${_sum(prior):.2f}).")
        print("  Push once, when the change set is complete. Keep the PR a DRAFT")
        print("  while iterating: that removes verify's six guarded jobs. Run")
        print("  scripts/gate/quick_gate.sh first -- it is free, and a green quick")
        print("  gate still does not imply eval-gate passes (GAP-GATE-04).")
    if agent and _sum(agent) > _sum(ci):
        print(f"  Agents dominate earlier steps (${_sum(agent):.2f} of ${_sum(prior):.2f}).")
        print("  Brief each agent with the three files it needs, not the repo map.")
        print("  Re-address a finished agent instead of spawning a fresh one; a new")
        print("  agent re-reads everything the old one already holds.")
    cheap_rows = sorted(prior, key=lambda r: r["cost_usd"])[:3]
    print("  The three cheapest lines on record, for comparison:")
    for r in cheap_rows:
        print(f"    ${r['cost_usd']:>7.2f}  {r['step_id']}  {r['what'][:46]}")
    est = [r for r in prior if r["source"] == "estimated"]
    if est:
        print(f"  Caution: {len(est)} of the {len(prior)} rows above are ESTIMATED "
              f"(${_sum(est):.2f}),")
        print("  not measured. Treat the plan as a guess of the same quality.")
    return 0


# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="cost_ledger.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER,
                    help="path to COST-LEDGER.csv")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="record one cost line")
    a.add_argument("--step-id", required=True, help="e.g. P3, or P3-review")
    a.add_argument("--kind", required=True, help="|".join(KINDS))
    a.add_argument("--what", required=True)
    a.add_argument("--units", required=True, type=float,
                   help="billed job-minutes, thousands of tokens, API calls")
    a.add_argument("--unit-cost", required=True, type=float, dest="unit_cost")
    a.add_argument("--source", required=True, help="|".join(SOURCES))
    a.add_argument("--notes", default="")
    a.add_argument("--date", default=None, help="YYYY-MM-DD, default today")
    a.set_defaults(func=cmd_add)

    r = sub.add_parser("report", help="totals, burn rate, estimated/measured split")
    r.set_defaults(func=cmd_report)

    d = sub.add_parser("advise", help="plan a step from what earlier steps cost")
    d.add_argument("step_id")
    d.set_defaults(func=cmd_advise)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except LedgerError as exc:
        print(f"cost_ledger: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
