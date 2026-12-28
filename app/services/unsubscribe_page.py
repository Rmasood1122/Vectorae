"""The human-confirmed unsubscribe page: its HTML, its signed challenge and the
rules that say whether a confirmation came from a person.

Mail scanners and link previewers open every link in an email, so a link that
unsubscribes when it is opened unsubscribes people who never asked. With the
page on, opening the link changes nothing: the reader presses and holds one
button for about a second. Screen readers, voice control and switches cannot
hold, so the page also offers one ordinary button (CLICK), and a plain form when
JavaScript is off (NO_SCRIPT). Both are recorded as what they are.

WHAT THIS CAN AND CANNOT TELL. Everything the browser reports about itself can
be forged, and an AI agent driving a real browser and really holding the button
looks like a person. This stops the automation that announces itself or does not
bother to imitate a person, which is what opens links in bulk. It is not proof
that a human was there, and nothing here may claim that it is.

Refusing a real person's opt-out is the legal risk (16 CFR 316.5), so only CLEAR
automation is refused. Anything merely odd is honoured and marked as suspected,
and the page always says that a reply with the word "unsubscribe" works too.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import math
import re
import secrets
import time
from collections.abc import Mapping
from typing import Any

from app.core import crypto
from app.services import unsubscribe_events as events

#: How long the page asks for. The server accepts a little less, because some
#: browsers round their clocks (Firefox: to 100 ms when resisting fingerprinting).
HOLD_MS = 1000
MIN_HOLD_MS = 900
#: From the page being made to the confirmation arriving. Shorter than the hold
#: itself is impossible; shorter than FAST_DWELL_MS leaves no time to react.
MIN_DWELL_MS = MIN_HOLD_MS
FAST_DWELL_MS = 1500
#: A hold cannot outlast the page. The margin is for clocks that disagree.
CLOCK_MARGIN_MS = 5_000
#: Long enough for a tab left open over lunch. An expired page gets a new
#: challenge with the refusal, so holding again works without a reload.
CHALLENGE_TTL_MS = 2 * 60 * 60 * 1000
CHALLENGE_PURPOSE = "unsubscribe_challenge"

# What `read_challenge` found.
OK, MISSING, INVALID, EXPIRED = "ok", "missing", "invalid", "expired"

INPUTS = frozenset({"mouse", "touch", "pen", "keyboard"})

#: Characters. A link for the longest address we store (320) has 632, and mail
#: programs add a few. Whatever is longer is not ours and is refused before
#: anything reads it: these routes are open to everybody.
MAX_TOKEN = 1000

# How the reader confirmed.
HOLD, CLICK, NO_SCRIPT = "hold", "click", "no_script"
#: The reason stored with an opt-out that was not made by holding the button.
_HOW_REASON = {CLICK: "click_confirm", NO_SCRIPT: "no_script"}

# Programs that say what they are. (pattern, coarse name to store.) A tool that
# drives a normal browser sends that browser's user agent, so most are caught by
# "HeadlessChrome" or by navigator.webdriver and not by a name here.
_DECLARED: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), name) for pattern, name in (
        (r"HeadlessChrome|HeadlessEdg|HeadlessShell", "HeadlessChrome"),
        (r"PhantomJS", "PhantomJS"),
        (r"WebDriver", "WebDriver"),
        (r"Playwright", "Playwright"),
        (r"ClaudeBot", "ClaudeBot"),
        (r"Claude-(?:User|Web|SearchBot)|anthropic-ai", "Claude"),
        (r"GPTBot", "GPTBot"),
        (r"ChatGPT-User|OAI-SearchBot", "ChatGPT"),
        (r"PerplexityBot|Perplexity-User", "Perplexity"),
        (r"Google-(?:Extended|Read-Aloud|InspectionTool|Safety)|GoogleOther", "Google fetcher"),
        (r"BingPreview|MicrosoftPreview|SkypeUriPreview", "Microsoft preview"),
        (r"facebookexternalhit|meta-external", "Meta preview"),
        (r"MistralAI-User|cohere-ai|DuckAssistBot|YouBot", "AI assistant"),
        (r"^curl/|^Wget/", "Command line client"),
        (r"python-requests|python-httpx|python-urllib|aiohttp/|Scrapy", "Python client"),
        (r"Go-http-client|^Java/|Apache-HttpClient|libwww-perl|^okhttp/|^axios/|node-fetch|"
         r"^node$|^undici$|^PostmanRuntime/", "HTTP client"),
    ))
# "ExampleBot/1.0", "my-crawler". Cubot is a phone maker and its phones say so.
_BOT_NAME = r"\b(?!cubot)[a-z0-9.-]*(?:bot|crawler|spider|scraper)"
_GENERIC_BOT = re.compile(_BOT_NAME + r"\b", re.IGNORECASE)
# An Android browser names the phone's model in "(Linux; Android 11; X-BOT)", and
# a model can be called anything, so only "Name/1.0" counts inside it.
_ANDROID_DEVICE = re.compile(r"\([^()]*\bAndroid\b(?:[^()]|\([^()]*\))*\)", re.IGNORECASE)
_BOT_VERSION = re.compile(_BOT_NAME + r"/\d", re.IGNORECASE)

_BROWSERS = ((r"Edg(?:e|A|iOS)?/", "Edge"), (r"SamsungBrowser/", "Samsung Internet"),
             (r"OPR/|Opera", "Opera"), (r"Firefox/|FxiOS/", "Firefox"),
             (r"Chrome/|CriOS/", "Chrome"), (r"Safari/|AppleWebKit/", "Safari"))


def declared_automation(user_agent: str | None, client_hints: str | None = None) -> str | None:
    """The coarse name of a program that says it is not a person's browser, or
    None. `client_hints` is the Sec-CH-UA header, where a headless Chrome keeps
    saying so after its user agent was changed."""
    for value in (user_agent or "", client_hints or ""):
        for pattern, name in _DECLARED:
            if pattern.search(value):
                return name
        if (_GENERIC_BOT.search(_ANDROID_DEVICE.sub(" ", value))
                or _BOT_VERSION.search(value)):
            return "Other bot"
    return None


def agent_family(user_agent: str | None, client_hints: str | None = None) -> str | None:
    """A coarse name to store; the user agent itself is never kept."""
    declared = declared_automation(user_agent, client_hints)
    if declared or not user_agent:
        return declared
    return next((name for pattern, name in _BROWSERS if re.search(pattern, user_agent)),
                "Other browser")


# --------------------------------------------------------------------------
# Challenge
# --------------------------------------------------------------------------

def _now_ms() -> int:
    return int(time.time() * 1000)


def _binding(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def make_challenge(token: str) -> str:
    """Says when this page was made, and for which link. Sealed with the link
    keys, so the page can carry it and cannot change it."""
    return crypto.encrypt_link_json({"purpose": CHALLENGE_PURPOSE, "for": _binding(token),
                                     "iat": _now_ms()})


def read_challenge(challenge: Any, token: str) -> tuple[str, int]:
    """(OK | MISSING | INVALID | EXPIRED, age in ms). Never raises."""
    if not isinstance(challenge, str) or not challenge:
        return MISSING, 0
    try:
        # Never in delivered mail, so a retired key must not make one.
        data = crypto.decrypt_link_json(challenge, allow_retired=False)
        bound = hmac.compare_digest(str(data["for"]), _binding(token))
        age = _now_ms() - int(data["iat"])
        if data["purpose"] != CHALLENGE_PURPOSE or not bound or age < -CLOCK_MARGIN_MS:
            return INVALID, 0
    except Exception:  # noqa: BLE001 -- anything unreadable is not ours
        return INVALID, 0
    return (EXPIRED if age > CHALLENGE_TTL_MS else OK), age


# --------------------------------------------------------------------------
# The decision
# --------------------------------------------------------------------------

def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def classify(report: Mapping[str, Any], *, challenge_state: str, age_ms: int,
             user_agent: str | None, client_hints: str | None = None,
             how: str = HOLD) -> tuple[str, list[str]]:
    """(verdict, reasons) for one confirmation. Pure: no database, no clock.

    `report` is what the page sent and is not trusted: a missing or malformed
    value never counts in the sender's favour. AUTOMATION_BLOCKED only for the
    clear cases; AUTOMATION_SUSPECTED is honoured by the caller.

    `how`: CLICK is the ordinary button, NO_SCRIPT the plain form. Neither can
    be asked for a hold. Assistive software presses a button through script, so
    an untrusted CLICK is odd and not clear; a form reports nothing at all.
    """
    clear: list[str] = []
    if declared_automation(user_agent, client_hints):
        clear.append("declared_automation")
    if report.get("webdriver") is True:
        clear.append("webdriver")
    if challenge_state != OK:
        clear.append(f"challenge_{challenge_state}")
    hold = None
    if how == HOLD:
        if report.get("trusted") is not True:
            clear.append("untrusted_event")
        hold = _number(report.get("hold_ms"))
        if hold is None or hold < MIN_HOLD_MS:
            clear.append("hold_too_short")
    if challenge_state == OK:
        if age_ms < MIN_DWELL_MS:
            clear.append("dwell_too_short")
        elif hold is not None and hold > age_ms + CLOCK_MARGIN_MS:
            clear.append("hold_impossible")
    if clear:
        return events.AUTOMATION_BLOCKED, clear

    odd: list[str] = []
    if not user_agent:
        odd.append("no_user_agent")
    if age_ms < FAST_DWELL_MS:
        odd.append("very_fast")
    if how != NO_SCRIPT:
        odd += _odd_signals(report, how)
    # A form reports nothing about who submitted it, so it is honoured and never
    # counted as a person's.
    sure = events.UNVERIFIED if how == NO_SCRIPT else events.HUMAN
    verdict = events.AUTOMATION_SUSPECTED if odd else sure
    return verdict, [_HOW_REASON[how], *odd] if how in _HOW_REASON else odd


def _odd_signals(report: Mapping[str, Any], how: str) -> list[str]:
    """What the page's own script reported that a person's browser would not."""
    odd: list[str] = []
    if report.get("webdriver") is not False:
        odd.append("webdriver_unknown")
    kind = str(report.get("input"))
    if how == CLICK:
        if report.get("trusted") is not True:
            odd.append("untrusted_event")
    elif kind not in INPUTS:
        odd.append("input_unknown")
    signals = report.get("signals")
    if not isinstance(signals, Mapping):
        odd.append("signals_missing")
    else:
        if not _number(signals.get("languages")):
            odd.append("no_languages")
        if not _number(signals.get("screen")):
            odd.append("no_screen")
        if signals.get("visible") is not True:
            odd.append("page_not_visible")
        if how == HOLD and kind == "mouse" and not _number(signals.get("moves")):
            odd.append("no_pointer_movement")
        if how == HOLD and kind == "touch" and not _number(signals.get("touch_points")):
            odd.append("no_touch_screen")
    return odd


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------

REPLY_FALLBACK = 'You can also reply to the email with the word "unsubscribe".'
INVALID_MESSAGE = ('This unsubscribe link is not valid. Reply to the email with the word '
                   '"unsubscribe" and you will be removed.')
_OR_REPLY = 'or reply to the email with the word "unsubscribe".'


def refusal(challenge_state: str, how: str) -> str:
    """What to tell the reader. Every refusal but the last kind comes with a new
    challenge, so doing it once more on the same page works."""
    act = "press and hold the button" if how == HOLD else "press the button"
    if challenge_state == EXPIRED:
        return ("This page was open for a long time, so nothing has changed yet. "
                f"Please {act} once more.")
    if challenge_state != OK:
        return ("This page could not be checked, so nothing has changed yet. "
                f"Please {act} once more, {_OR_REPLY}")
    wait = "" if how == HOLD else "wait a moment and "
    return ("We couldn't tell that a person pressed the button, so nothing has changed. "
            f"Please {wait}{act} again, {_OR_REPLY}")


def new_nonce() -> str:
    return secrets.token_urlsafe(18)


def headers(nonce: str) -> dict[str, str]:
    """Nothing but this page's own script and style may run, it can only talk to
    its own host, and the link (which identifies the reader) is never passed on,
    cached or indexed."""
    return {
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'none'"),
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex, nofollow",
    }


def render(challenge: str, nonce: str, *, action: str, message: str = "") -> str:
    """`action`: where the plain form posts, relative to the page's own address,
    so it works on every host a link may use. `message` is shown at once."""
    return (_PAGE.replace("__STYLE__", _STYLE)
            .replace("__NONCE__", html.escape(nonce, quote=True))
            .replace("__MESSAGE__", html.escape(message, quote=False))
            .replace("__FALLBACK__", html.escape(REPLY_FALLBACK, quote=False))
            .replace("__HOLD_MS__", str(HOLD_MS))
            .replace("__ACTION__", html.escape(action, quote=True))
            .replace("__CHALLENGE__", html.escape(challenge, quote=True)))


def render_done(nonce: str) -> str:
    """The answer to the plain form."""
    return _DONE.replace("__STYLE__", _STYLE).replace("__NONCE__", html.escape(nonce, quote=True))


_STYLE = """:root {
  color-scheme: light dark;
  --page: #f4f5f7; --card: #ffffff; --line: #dcdfe4; --ink: #1b2430; --soft: #56606e;
  --button: #253041; --fill: #0b7568; --focus: #0b7568;
}
@media (prefers-color-scheme: dark) {
  :root {
    --page: #11151b; --card: #1a2029; --line: #303947; --ink: #eef1f5; --soft: #a9b3c1;
    --button: #3a4659; --fill: #0b7568; --focus: #5fd3c3;
  }
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body {
  margin: 0; min-height: 100vh; min-height: 100dvh; padding: 24px 16px;
  display: flex; align-items: center; justify-content: center;
  background: var(--page); color: var(--ink);
  font: 1rem/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
}
main {
  width: 100%; max-width: 440px; padding: 32px 28px;
  background: var(--card); border: 1px solid var(--line); border-radius: 12px;
}
h1 { margin: 0 0 8px; font-size: 1.5rem; line-height: 1.25; text-wrap: balance; }
h1:focus { outline: none; }
p { margin: 0; }
.soft { color: var(--soft); }
button {
  position: relative; display: block; width: 100%; min-height: 60px; margin: 24px 0 0;
  padding: 14px 16px; overflow: hidden; border: 0; border-radius: 10px;
  background: var(--button); color: #ffffff; font: inherit; font-weight: 600; cursor: pointer;
}
#hold {
  touch-action: none; -webkit-touch-callout: none; -webkit-user-select: none; user-select: none;
  -webkit-tap-highlight-color: transparent;
}
button:focus-visible { outline: 3px solid var(--focus); outline-offset: 3px; }
button[aria-disabled="true"] { cursor: default; }
#simple-toggle {
  width: auto; min-height: 44px; margin: 0; padding: 8px 0; background: none; color: inherit;
  text-align: left; text-decoration: underline; text-underline-offset: 3px;
}
#simple { padding: 8px 0 20px; }
#simple button { margin-top: 12px; }
#fill {
  position: absolute; inset: 0; background: var(--fill);
  transform: scaleX(0); transform-origin: left; pointer-events: none;
}
#label { position: relative; pointer-events: none; }
#status { min-height: 3em; margin-top: 12px; }
.other { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--line);
  font-size: .9375rem; }
#reply { padding-top: 4px; }
@media (forced-colors: active) { button { border: 2px solid ButtonText; } }
"""

# The script posts to its own address + "/confirm".
_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="color-scheme" content="light dark">
<title>Unsubscribe</title>
<link rel="icon" href="data:,">
<style nonce="__NONCE__">
__STYLE__</style>
</head>
<body>
<main>
<h1 id="title" tabindex="-1">Unsubscribe from these emails</h1>
<p id="intro" class="soft" hidden>Press and hold the button for about one second. We ask for
this because mail scanners open links by themselves.</p>
<button id="hold" type="button" aria-describedby="intro" data-challenge="__CHALLENGE__" hidden>
<span id="fill"></span><span id="label">Press and hold to unsubscribe</span></button>
<noscript><form method="post" action="__ACTION__">
<p class="soft">Press the button to stop these emails.</p>
<input type="hidden" name="challenge" value="__CHALLENGE__">
<button type="submit">Confirm unsubscribe</button></form></noscript>
<p id="status" role="status" aria-live="polite">__MESSAGE__</p>
<div id="other" class="other">
<button id="simple-toggle" type="button" aria-expanded="false" aria-controls="simple"
hidden>Can't press and hold?</button>
<div id="simple" hidden>
<p class="soft">Press this button once instead.</p>
<button id="simple-confirm" type="button">Confirm unsubscribe</button></div>
<p id="reply" class="soft">__FALLBACK__</p>
</div>
</main>
<script nonce="__NONCE__">
(function () {
  "use strict";
  var HOLD = __HOLD_MS__;
  var button = document.getElementById("hold");
  var fill = document.getElementById("fill");
  var label = document.getElementById("label");
  var status = document.getElementById("status");
  var toggle = document.getElementById("simple-toggle");
  var simple = document.getElementById("simple");
  var press = document.getElementById("simple-confirm");
  var calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  var challenge = button.dataset.challenge;
  var held = null, busy = false, moves = 0;
  var IDLE = "Press and hold to unsubscribe", PRESS = press.textContent;

  function say(text) { status.textContent = text; }
  // Reduced motion: the bar fills in four plain steps instead of sliding.
  function paint(part) {
    fill.style.transform = "scaleX(" + (calm.matches ? Math.floor(part * 4) / 4 : part) + ")";
  }
  function reset() {
    held = null; label.textContent = IDLE; press.textContent = PRESS; paint(0);
  }

  function start(event, kind, id) {
    if (busy || held) { return; }
    held = { at: performance.now(), kind: kind, id: id, trusted: event.isTrusted === true };
    label.textContent = "Keep holding\\u2026";
    say("The bar fills in about one second.");
    requestAnimationFrame(tick);
  }
  function stop(why) {
    if (!held || busy) { return; }
    reset();
    say(why || "Keep holding until the bar is full. Nothing has changed yet.");
  }
  function tick() {
    if (!held || busy) { return; }
    var spent = performance.now() - held.at;
    paint(Math.min(spent / HOLD, 1));
    if (spent < HOLD) { requestAnimationFrame(tick); return; }
    label.textContent = "Unsubscribing\\u2026";
    send("hold", held.trusted, Math.round(spent), held.kind);
  }
  function send(how, trusted, spent, kind) {
    busy = true;
    [button, press].forEach(function (b) { b.setAttribute("aria-disabled", "true"); });
    say("One moment.");
    fetch(location.pathname.replace(/(\\/confirm)?\\/*$/, "") + "/confirm", {
      method: "POST", credentials: "omit", keepalive: true, cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        challenge: challenge, how: how, hold_ms: spent, input: kind,
        trusted: trusted, webdriver: "webdriver" in navigator ? navigator.webdriver : null,
        signals: {
          languages: (navigator.languages || []).length, screen: screen.width * screen.height,
          visible: document.visibilityState === "visible", moves: moves,
          touch_points: navigator.maxTouchPoints || 0
        }
      })
    }).then(function (answer) {
      return answer.json();
    }).then(function (answer) {
      if (answer.unsubscribed === true) { return done(); }
      if (answer.challenge) { challenge = answer.challenge; }
      again(answer.message);
    }).catch(function () { again(); });
  }
  function again(message) {
    busy = false;
    [button, press].forEach(function (b) { b.removeAttribute("aria-disabled"); });
    reset();
    say(message || "That did not go through, so nothing has changed. Please try again.");
  }
  function done() {
    var title = document.getElementById("title");
    button.hidden = true;
    document.getElementById("intro").hidden = true;
    document.getElementById("other").hidden = true;
    document.title = "Unsubscribed";
    title.textContent = "You\\u2019re unsubscribed";
    say("You will not receive any more emails from this sender. You can close this page.");
    title.focus();
  }

  document.addEventListener("pointermove", function (event) {
    if (event.isTrusted) { moves += 1; }
  }, { passive: true });
  button.addEventListener("pointerdown", function (event) {
    if (!event.isPrimary || event.button !== 0) { return; }
    // A finger that slides off the button is still holding it.
    try { button.setPointerCapture(event.pointerId); } catch (e) { /* the hold still works */ }
    start(event, event.pointerType || "mouse", event.pointerId);
  });
  ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (name) {
    button.addEventListener(name, function (event) {
      if (held && held.id === event.pointerId) { stop(); }
    });
  });
  button.addEventListener("keydown", function (event) {
    if (event.key !== " " && event.key !== "Enter") { return; }
    event.preventDefault();
    if (!event.repeat) { start(event, "keyboard", event.key); }
  });
  button.addEventListener("keyup", function (event) {
    if (held && held.id === event.key) { event.preventDefault(); stop(); }
  });
  // A long press opens a menu on phones, which would end the hold.
  button.addEventListener("contextmenu", function (event) { event.preventDefault(); });
  button.addEventListener("dragstart", function (event) { event.preventDefault(); });
  button.addEventListener("click", function () {
    if (!held && !busy && !status.textContent) { say("Keep holding until the bar is full. "
      + "Nothing has changed yet."); }
  });
  button.addEventListener("blur", function () { stop(); });
  toggle.addEventListener("click", function () {
    simple.hidden = !simple.hidden;
    toggle.setAttribute("aria-expanded", String(!simple.hidden));
  });
  press.addEventListener("click", function (event) {
    if (busy) { return; }
    press.textContent = "Unsubscribing\\u2026";
    send("click", event.isTrusted === true, null, null);
  });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { stop(); }
  });
  [document.getElementById("intro"), button, toggle].forEach(function (element) {
    element.hidden = false;
  });
}());
</script>
</body>
</html>
"""

_DONE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="color-scheme" content="light dark">
<title>Unsubscribed</title>
<link rel="icon" href="data:,">
<style nonce="__NONCE__">
__STYLE__</style>
</head>
<body>
<main>
<h1>You're unsubscribed</h1>
<p>You will not receive any more emails from this sender. You can close this page.</p>
</main>
</body>
</html>
"""
