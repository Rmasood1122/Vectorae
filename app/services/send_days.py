"""Which days of the week a send window is closed on. The third value of a
window is True (Saturday and Sunday), False (neither) or SUNDAY_ONLY. A reader
that only tests its truth closes both days, which is the safe way to be wrong.
Spec: docs/features/saturday-sending.md."""

from __future__ import annotations

from app.config import settings

SUNDAY_ONLY = "sunday"
_SATURDAY, _SUNDAY = 5, 6

Skip = bool | str


def baseline_skip(channel: str | None = None) -> Skip:
    """The deployment's value for one channel. Only email opens on Saturday:
    the same hours limit phone calls and WhatsApp, which nobody asked to move."""
    if (settings.send_window_skip_weekends and settings.send_window_email_saturday
            and channel == "email"):
        return SUNDAY_ONLY
    return settings.send_window_skip_weekends


def is_closed(weekday: int, skip: Skip) -> bool:
    """weekday: Monday=0 .. Sunday=6."""
    if skip == SUNDAY_ONLY:
        return weekday == _SUNDAY
    return bool(skip) and weekday >= _SATURDAY


def label(skip: Skip) -> str:
    if skip == SUNDAY_ONLY:
        return "Monday to Saturday"
    return "Monday to Friday" if skip else ""
