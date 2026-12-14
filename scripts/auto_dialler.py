"""The automatic dialler from the server shell (docs/features/auto-dialler.md).

DEFAULT: A DRY RUN. It dials nothing, claims nothing, reserves no call slot
and writes nothing. It prints the three switches and, per account and
strategy: how many leads have a dialable number, how many are eligible now,
a count per refusal reason, today's calls, the month's estimated spend
against the budget and how many calls today's share of it allows.

    python -m scripts.auto_dialler

ONE REAL SWEEP, through exactly the code the beat task runs
(`auto_dialler.sweep`); every switch, gate, budget and pace applies:

    python -m scripts.auto_dialler --run-once --apply

`--run-once` alone is still a dry run; `--apply` alone is refused.

The output never carries a name, an email address or a phone number: ids and
counts only (R-S5).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import datetime


def _money(value: float) -> str:
    return f"${value:.2f}"


def _on(value: bool) -> str:
    return "on" if value else "off"


def print_report(report: dict, out: Callable[[str], None]) -> None:
    out("AUTOMATIC DIALLER -- DRY RUN. Nothing was dialled, claimed or written.")
    out(f"as of {report['now']} (UTC)")
    for key, value in report["switches"].items():
        out(f"  {key}: {_on(value)}")
    out(f"  daily call limit per account: {report['daily_call_limit']}")
    out(f"  sweeps left today (UTC): {report['sweeps_left_today']}")
    if not report["accounts"]:
        out("No account owns a strategy.")
    for account in report["accounts"]:
        out("")
        out(f"account {account['owner_id']} (plan {account['plan']})")
        if account["blockers"]:
            out(f"  blocked: {account['blocked']}")
            out(f"  every reason this account dials nothing now: "
                f"{', '.join(account['blockers'])}")
        else:
            out("  blocked: no")
        if account["circuit_open_because"]:
            out(f"  circuit open because: {account['circuit_open_because']}")
        out(f"  provider refusals in a row: {account['provider_refusals_in_a_row']} of "
            f"{account['provider_refusal_limit']} (a call that connects resets it)")
        out(f"  calls today: {account['calls_today']} "
            f"(call slots left today: {account['call_slots_left_today']})")
        out(f"  month-to-date estimated spend: {_money(account['month_spent_usd'])} "
            f"over {account['calls_this_month']} call(s)")
        out(f"    settled (calls the provider ended): {_money(account['settled_spend_usd'])}")
        out(f"    held at the provider's limit for calls not ended: "
            f"{_money(account['held_for_unfinished_calls_usd'])} "
            f"({account['calls_in_flight']} in flight, "
            f"{account['calls_never_reported_ended']} never reported ended)")
        out(f"  monthly budget: {_money(account['budget_usd'])}")
        out(f"  today's share of the budget: {_money(account['todays_share_usd'])} "
            f"({account['days_left_in_month']} day(s) left in the month)")
        out(f"  calls today's share of the budget allows: "
            f"{account['calls_todays_share_allows']}")
        out(f"  calls the rest of the month's budget allows: "
            f"{account['calls_months_budget_allows']}")
        out(f"  a sweep now would dial at most: {account['would_dial_this_sweep']}")
        if account["not_read"]:
            out(f"  leads with a phone NOT read (over the scan limit): {account['not_read']}")
        for strategy in account["strategies"]:
            out(f"  strategy {strategy['strategy_id']}")
            out(f"    leads: {strategy['leads']}")
            out(f"    leads with a dialable number: {strategy['with_number']}")
            out(f"    passing every lead gate: {strategy['passing_lead_gates']}")
            out(f"    eligible now: {strategy['eligible_now']}")
            for reason, count in sorted(strategy["refused"].items()):
                out(f"    refused -- {reason}: {count}")
    out("")
    out("Nothing was dialled. One real sweep: python -m scripts.auto_dialler --run-once --apply")


def print_sweep(result: dict, out: Callable[[str], None]) -> None:
    if result.get("skipped"):
        out("AUTOMATIC DIALLER -- nothing was dialled: auto_dialler_enabled is off.")
        return
    out("AUTOMATIC DIALLER -- ONE SWEEP RUN.")
    out(f"accounts: {result['accounts']}  dialled: {result['dialled']}  "
        f"failed: {result['failed']}  outcome unknown: {result['unknown']}")
    for owner_id, row in result["results"].items():
        out(f"account {owner_id}")
        out(f"  blocked: {row['blocked'] or 'no'}")
        out(f"  allowed this sweep: {row['quota']}  dialled: {row['dialled']}  "
            f"failed: {row['failed']}  outcome unknown: {row['unknown']}")
        if row.get("scan_limit_reached"):
            out("  the lead scan reached its page limit before the allowance was used")
        if row["stopped_early"]:
            out("  stopped early: this account's share of the sweep's time ran out")
        for reason, count in sorted(row["refused"].items()):
            out(f"  refused -- {reason}: {count}")


def main(argv: list[str] | None = None, *, session_factory=None,
         out: Callable[[str], None] = print, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--run-once", action="store_true",
                        help="one sweep (needs --apply to dial)")
    parser.add_argument("--apply", action="store_true",
                        help="really dial; without it nothing is dialled")
    args = parser.parse_args(argv)
    if args.apply and not args.run_once:
        out("refused: --apply dials, and only as one sweep. Use --run-once --apply.")
        return 2

    from app.services import auto_dialler  # noqa: PLC0415

    if session_factory is None:
        from app.db.base import SessionLocal  # noqa: PLC0415

        session_factory = SessionLocal
    session = session_factory()
    try:
        if args.run_once and args.apply:
            print_sweep(auto_dialler.sweep(session, now=now), out)
        else:
            print_report(auto_dialler.report(session, now=now), out)
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
