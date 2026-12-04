"""The device label shown on the Security page (app/services/device_label.py).

A user agent is whatever the client chose to send, so the parser recognises a
few common shapes and says "Unknown device" for everything else -- it must
never guess.
"""

from __future__ import annotations

import pytest

from app.services.device_label import UNKNOWN_DEVICE, device_label

POSITIVE = [
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
     "Chrome/131.0.0.0 Safari/537.36", "Chrome on Windows"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
     "Version/18.1 Safari/605.1.15", "Safari on macOS"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
     "Chrome/131.0.0.0 Safari/537.36", "Chrome on macOS"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
     "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1", "Safari on iPhone"),
    ("Mozilla/5.0 (iPad; CPU OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
     "Version/18.1 Mobile/15E148 Safari/604.1", "Safari on iPad"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
     "(KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1", "Chrome on iPhone"),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
     "(KHTML, like Gecko) FxiOS/133.0 Mobile/15E148 Safari/605.1.15", "Firefox on iPhone"),
    ("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
     "Firefox on Linux"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
     "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0", "Edge on Windows"),
    ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
     "Chrome/131.0.0.0 Mobile Safari/537.36", "Chrome on Android"),
    ("Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) "
     "SamsungBrowser/26.0 Chrome/122.0.0.0 Mobile Safari/537.36", "Samsung Internet on Android"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
     "Chrome/130.0.0.0 Safari/537.36 OPR/115.0.0.0", "Opera on Windows"),
    ("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) "
     "Chrome/131.0.0.0 Safari/537.36", "Chrome on ChromeOS"),
    # The Android app is a WebView: say so instead of calling it a browser.
    ("Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP2A; wv) AppleWebKit/537.36 "
     "(KHTML, like Gecko) Version/4.0 Chrome/131.0.0.0 Mobile Safari/537.36",
     "App on Android"),
    ("curl/8.5.0", "curl (command line)"),
    ("python-requests/2.32.3", "Python script"),
    ("python-httpx/0.27.0", "Python script"),
]


@pytest.mark.parametrize("agent,expected", POSITIVE)
def test_common_user_agents_are_named(agent, expected):
    assert device_label(agent) == expected


NEGATIVE = [
    None, "", "   ", "testclient", "Mozilla/5.0", "definitely not a browser",
    "Chromebook Safari Edge Firefox",          # words, not product tokens
    "x" * 5000,
    "<script>alert(1)</script>",
]


@pytest.mark.parametrize("agent", NEGATIVE)
def test_anything_else_is_unknown(agent):
    assert device_label(agent) == UNKNOWN_DEVICE == "Unknown device"


def test_an_operating_system_alone_is_not_called_a_browser():
    assert device_label("Mozilla/5.0 (Windows NT 10.0; Win64; x64)") == "Unknown browser on Windows"


def test_the_label_never_echoes_the_user_agent():
    hostile = ("Mozilla/5.0 (Windows NT 10.0) <b>Chrome/1</b> "
               "Chrome/131.0.0.0 Safari/537.36 lead-name-Dana")
    label = device_label(hostile)
    assert label == "Chrome on Windows"
    assert "<" not in label and "Dana" not in label


def test_a_non_string_is_unknown():
    assert device_label(12345) == UNKNOWN_DEVICE  # type: ignore[arg-type]
