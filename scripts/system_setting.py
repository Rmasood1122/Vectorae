"""Read or change ONE system setting from the server shell.

    python -m scripts.system_setting get <key>
    python -m scripts.system_setting set <key> <value>            # dry run
    python -m scripts.system_setting set <key> <value> --apply    # stores it

`get` prints the value, whether it is the default, and the setting's own
description. `set` WITHOUT `--apply` changes nothing: it prints the current
value, the new value and the description. With `--apply` the value is stored
through `system_settings.set`, so the setting's own validation applies (a
switch takes true/false, a whole number is never negative, a text is never
empty), and one `security_audit_events` row records the change.

An unknown key is refused. The value is read by the setting's own type:
true/false/on/off/yes/no/1/0 for a switch, digits for a whole number, a
decimal for a number, anything else for a text.

These are the same settings as Admin > System Settings; this command exists
for when the shell is the only screen at hand.
"""

from __future__ import annotations

import argparse
import math
from collections.abc import Callable
from typing import Any

#: security_audit_events.action for an applied change.
AUDIT_ACTION = "admin.system_setting_changed"

_TRUE = {"true", "on", "yes", "1"}
_FALSE = {"false", "off", "no", "0"}


class Refused(ValueError):
    pass


def parse_value(default: Any, raw: str) -> Any:
    """`raw` as the type of the setting's default. Raises Refused."""
    text = raw.strip()
    if isinstance(default, bool):
        if text.lower() in _TRUE:
            return True
        if text.lower() in _FALSE:
            return False
        raise Refused("a switch takes true or false")
    if isinstance(default, int):
        try:
            number: int | float = int(text)
        except ValueError:
            raise Refused("this setting takes a whole number") from None
    elif isinstance(default, float):
        try:
            number = float(text)
        except ValueError:
            raise Refused("this setting takes a number") from None
        # float() reads "nan", "inf" and "-inf", and the setting's own
        # validation lets them (and a negative amount) through.
        if not math.isfinite(number):
            raise Refused("this setting takes a finite number (not nan or inf)")
    else:
        return raw
    if number < 0:
        raise Refused("this setting does not take a negative number")
    return number


def shown(default: Any, value: Any) -> str:
    """A value as this command prints it. A text setting is never printed:
    one of them holds an email address, and a shell's output is kept in
    scrollback and logs. Its type and length are."""
    if isinstance(default, str):
        return f"(text, {len(str(value))} characters; not shown)"
    return repr(value)


def _audit_details(key: str, default: Any, old: Any, new: Any) -> dict:
    """What the audit row says. A text setting's value is left out: one of
    them holds an email address."""
    details: dict = {"key": key, "via": "shell"}
    if isinstance(default, (bool, int, float)):
        details.update({"old": old, "new": new})
    return details


def main(argv: list[str] | None = None, *, session_factory=None,
         out: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    getter = commands.add_parser("get", help="print one setting")
    getter.add_argument("key")
    setter = commands.add_parser("set", help="change one setting (dry run without --apply)")
    setter.add_argument("key")
    setter.add_argument("value")
    setter.add_argument("--apply", action="store_true",
                        help="store the value; without it nothing changes")
    args = parser.parse_args(argv)

    from app.services import security_audit, system_settings  # noqa: PLC0415

    if args.key not in system_settings.DEFAULTS:
        out(f"refused: unknown system setting {args.key!r}")
        return 2
    default, description = system_settings.DEFAULTS[args.key]
    parsed = None
    if args.command == "set":
        try:        # refused before the database is opened
            parsed = parse_value(default, args.value)
        except Refused as exc:
            out(f"refused: {exc}")
            return 2

    if session_factory is None:
        from app.db.base import SessionLocal  # noqa: PLC0415

        session_factory = SessionLocal
    session = session_factory()
    try:
        current = system_settings.get(session, args.key)
        if args.command == "get":
            note = " (default)" if current == default else f" (default: {shown(default, default)})"
            out(f"{args.key} = {shown(default, current)}{note}")
            out(f"  {description}")
            return 0
        try:
            # _coerce is the setting's own validation; system_settings.set
            # runs it again when the value is stored.
            new = system_settings._coerce(args.key, parsed)
        except system_settings.SettingTypeError as exc:
            out(f"refused: {exc}")
            return 2
        if not args.apply:
            out(f"DRY RUN -- nothing was changed. {args.key}")
            out(f"  current: {shown(default, current)}")
            out(f"  new: {shown(default, new)}")
            out(f"  {description}")
            out("  Add --apply to store it.")
            return 0
        stored = system_settings.set(session, args.key, new)
        security_audit.record(session, action=AUDIT_ACTION, target_type="system_setting",
                              target_id=args.key,
                              details=_audit_details(args.key, default, current, stored))
        session.commit()
        out(f"APPLIED. {args.key}")
        out(f"  was: {shown(default, current)}")
        out(f"  now: {shown(default, stored)}")
        out(f"  {description}")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
