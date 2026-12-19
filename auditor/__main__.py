"""The Doctor's entrypoint. Reads, reports, and changes nothing by itself.

    python -m auditor sweep                 # read and report; no writes
    python -m auditor grant <fix> <finding> --by <who> [--hours N]
    python -m auditor fix [--max-writes N]  # act on a trusted sweep

Every subcommand needs a caller to reach Vectorae, and this module supplies
none. ``--demo`` runs the whole chain against the offline fixtures instead,
so the thing can be SEEN working before anyone hands it a credential.
"""
from __future__ import annotations

import argparse
import sys

from sqlalchemy import create_engine

from auditor import persist, run
from auditor.collect import Collector
from auditor.connector import ConnectorCollector
from auditor.domains import ALL


def _engine(url: str):
    engine = create_engine(url)
    persist.METADATA.create_all(engine)
    return engine


def _source(demo: bool) -> Collector:
    if not demo:
        # Deliberately caller-less: a real run is wired by the operator, and
        # an unwired one must fail loudly rather than report a clean sweep.
        return ConnectorCollector(caller=None)
    from auditor.demo import fixture_world
    from auditor.collect import FixtureCollector
    return FixtureCollector(data=fixture_world())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="auditor")
    parser.add_argument("--db", default="sqlite:///auditor.db")
    parser.add_argument("--demo", action="store_true",
                        help="run against the offline fixtures")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sweep")
    grant = sub.add_parser("grant")
    grant.add_argument("fix_id")
    grant.add_argument("fingerprint")
    grant.add_argument("--by", required=True)
    grant.add_argument("--hours", type=float, default=1.0)
    fix = sub.add_parser("fix")
    fix.add_argument("--max-writes", type=int, default=None)

    args = parser.parse_args(argv)
    engine = _engine(args.db)

    if args.command == "grant":
        from fixer.authorize import SqlAuthorizations
        SqlAuthorizations(engine).grant(
            args.fix_id, args.fingerprint,
            valid_for=int(args.hours * 3600), by=args.by)
        print(f"granted {args.fix_id} on {args.fingerprint[:12]}... "
              f"for {args.hours}h, single use")
        return 0

    report = run.sweep(_source(args.demo), domains=list(ALL),
                       now=_now(), store=persist.SqlStore(engine))
    print(run.render(report))

    if args.command == "sweep":
        return 0 if report.verdict.passed else 1

    from fixer import loop as lp
    from fixer.authorize import SqlAuthorizations
    from fixer.hands import NoHands
    # NoHands always, from this entrypoint. The Fixer can plan, escalate and
    # report, and change nothing. Attaching real hands is an operator's
    # deliberate act in their own wiring, never a flag on a command line --
    # a `--write` flag is how an unattended run acquires hands by accident.
    hands = NoHands()
    kwargs = {} if args.max_writes is None else {"max_writes": args.max_writes}
    result = lp.run(report, source=_source(args.demo), domains=list(ALL),
                    now=_now(), engine=engine, hands=hands,
                    authorizations=SqlAuthorizations(engine), **kwargs)
    if result.skipped_reason:
        print(f"no fix was attempted: {result.skipped_reason}")
        return 1
    for outcome in result.outcomes:
        print(f"[{outcome.result}] {outcome.fix_id or '-'}: {outcome.detail}")
    if result.stopped_at_cap:
        print("stopped at the write cap for this pass")
    print("\nNOTE: no hands are attached, so nothing was changed. "
          "Attach fixer.hands.ConnectorHands with a write-scoped caller in "
          "your own wiring to act.")
    return 0


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":        # pragma: no cover
    sys.exit(main())
