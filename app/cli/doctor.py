"""The Doctor from a terminal (app/services/doctor.py).

USAGE
    python -m app.cli.doctor                         # deployment-wide health
    python -m app.cli.doctor --email owner@acme.com  # one account's problems
    python -m app.cli.doctor --email owner@acme.com --fix   # + run its safe repairs
    python -m app.cli.doctor --sweep                 # safe repairs on every account
    python -m app.cli.doctor --json                  # machine-readable

Exit code: 0 healthy, 1 warnings, 2 critical findings -- so it can gate a
deploy check or a cron alert. Read-only unless --fix or --sweep is given.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from sqlalchemy import func, select

_ICON = {"critical": "[CRITICAL]", "warning": "[warning] ", "info": "[info]    "}
_EXIT = {"healthy": 0, "warning": 1, "critical": 2}


def _heartbeat() -> dict | None:
    from app.core.redis_client import get_redis  # noqa: PLC0415
    from app.services import health_checks  # noqa: PLC0415

    try:
        return asyncio.run(health_checks.check_celery_heartbeat(get_redis()))
    except Exception:  # noqa: BLE001 -- reported by the Redis check instead
        return None


def render(report: dict, title: str) -> str:
    lines = [f"{title}: {report['status'].upper()}  "
             f"({report['summary']['critical']} critical, {report['summary']['warning']} "
             f"warning) -- checked {report['checked_at']}"]
    if not report["findings"]:
        lines.append("  Nothing is wrong.")
    for f in report["findings"]:
        lines.append(f"  {_ICON[f['severity']]} [{f['category']}] {f['title']}")
        if f.get("detail"):
            lines.append(f"      {f['detail']}")
        if f.get("fix"):
            lines.append(f"      Fix: {f['fix']}" + (f"  ({f['link']})" if f.get("link") else ""))
        if f.get("auto_fix"):
            lines.append(f"      Doctor will: {f['auto_fix'].replace('_', ' ')}")
    for name in report.get("checks_failed") or []:
        lines.append(f"  (could not run the {name} check -- see the logs)")
    for a in report.get("applied") or []:
        lines.append(f"  -> {a['outcome']}: {a['detail']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from app.db.base import SessionLocal  # noqa: PLC0415
    from app.db.models import User  # noqa: PLC0415
    from app.services import doctor  # noqa: PLC0415

    parser = argparse.ArgumentParser(prog="python -m app.cli.doctor", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", help="examine this account instead of the deployment")
    parser.add_argument("--fix", action="store_true", help="run the account's safe repairs")
    parser.add_argument("--sweep", action="store_true",
                        help="run safe repairs on every account (what the 30-minute job does)")
    parser.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args(argv)
    if args.fix and not args.email:
        parser.error("--fix needs --email (use --sweep for every account)")

    session = SessionLocal()
    try:
        if args.sweep:
            result = doctor.sweep(session)
            print(json.dumps(result) if args.json else
                  f"Doctor sweep: {result['applied']} repaired, {result['refused']} refused, "
                  f"{result['accounts']} account(s) checked (autofix {'on' if result['autofix'] else 'off'}).")
            return 0
        if args.email:
            user = session.execute(select(User).where(
                func.lower(User.email) == args.email.strip().lower())).scalar_one_or_none()
            if user is None:
                print(f"No account with email {args.email}", file=sys.stderr)
                return 3
            applied = doctor.apply_safe_fixes(session, user.id) if args.fix else []
            report = doctor.examine_account(session, user.id)
            report["applied"] = applied
            title = f"Account {user.email}"
        else:
            report = doctor.examine_system(session, celery=_heartbeat())
            title = "Deployment"
        print(json.dumps(report, indent=2, default=str) if args.json else render(report, title))
        return _EXIT[report["status"]]
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
