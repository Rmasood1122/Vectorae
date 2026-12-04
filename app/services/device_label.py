"""A short device label from a stored user agent ("Chrome on Windows").

Used by the Security page (docs/features/account-security-view.md) so a person
can recognise a sign-in without reading a raw user-agent string.

WHAT THIS IS NOT. A user agent is whatever the client chose to send: it can be
forged, and it says nothing about where a device is. The label is a reading
aid, never evidence. So the parser knows a few common shapes, matched on real
product tokens ("Chrome/131", not the word "Chrome"), and answers
UNKNOWN_DEVICE for everything else. It never guesses and never echoes any part
of the input: every string it returns is a constant from this file.

Standard library only (no user-agent dependency, R-C3).
"""

from __future__ import annotations

import re

UNKNOWN_DEVICE = "Unknown device"

# Longer than any real browser sends; the columns that store one hold 300.
_MAX_LENGTH = 1000

# Order matters: Edge, Opera and Samsung Internet all also say "Chrome/", and
# every Chromium browser also says "Safari/".
_BROWSERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Edge", re.compile(r"\b(?:Edg|EdgA|EdgiOS)/\d")),
    ("Opera", re.compile(r"\bOPR/\d")),
    ("Samsung Internet", re.compile(r"\bSamsungBrowser/\d")),
    ("Firefox", re.compile(r"\b(?:Firefox|FxiOS)/\d")),
    ("Chrome", re.compile(r"\b(?:Chrome|CriOS)/\d")),
    ("Safari", re.compile(r"\bVersion/\d[\d.]*(?: Mobile/\w+)? Safari/\d")),
)

# Matched inside the first parenthesised platform block only.
_SYSTEMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("iPhone", re.compile(r"\biPhone\b")),
    ("iPad", re.compile(r"\biPad\b")),
    ("Android", re.compile(r"\bAndroid\b")),
    ("Windows", re.compile(r"\bWindows NT \d")),
    ("ChromeOS", re.compile(r"\bCrOS\b")),
    ("macOS", re.compile(r"\bMac OS X\b")),
    ("Linux", re.compile(r"\bLinux\b")),
)

# Programs, not browsers: the whole user agent is one product token.
_PROGRAMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("curl (command line)", re.compile(r"^curl/\d")),
    ("Python script", re.compile(r"^python-(?:requests|httpx)/\d")),
)

_PLATFORM = re.compile(r"^Mozilla/5\.0 \(([^)]*)\)")
# An Android WebView (the Vectorae Android app is one) marks itself "; wv".
_WEBVIEW = re.compile(r";\s*wv\b")


def device_label(user_agent: str | None) -> str:
    """ "Chrome on Windows", "App on Android", "Python script", or
    UNKNOWN_DEVICE. Never raises and never returns any part of the input."""
    if not isinstance(user_agent, str):
        return UNKNOWN_DEVICE
    agent = user_agent.strip()
    if not agent or len(agent) > _MAX_LENGTH:
        return UNKNOWN_DEVICE
    for name, pattern in _PROGRAMS:
        if pattern.search(agent):
            return name
    platform = _PLATFORM.match(agent)
    if platform is None:
        return UNKNOWN_DEVICE
    block = platform.group(1)
    system = next((name for name, pattern in _SYSTEMS if pattern.search(block)), None)
    rest = agent[platform.end():]
    browser = next((name for name, pattern in _BROWSERS if pattern.search(rest)), None)
    if system == "Android" and _WEBVIEW.search(block) and browser is not None:
        return "App on Android"
    if browser and system:
        return f"{browser} on {system}"
    if system:
        return f"Unknown browser on {system}"
    return UNKNOWN_DEVICE
