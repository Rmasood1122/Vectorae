"""Human-confirmed unsubscribe (system setting unsubscribe_confirm_page_enabled).

The two rules that matter most pull in opposite directions: opening the link must
never unsubscribe anyone (mail scanners open every link), and a real person's
opt-out must never be refused, limited or lost. So only CLEAR automation is
refused, anything merely odd is honoured, and a mail app's one-click POST
(RFC 8058) is honoured with no question at all.

The button itself is driven in a real browser by hand, not here: this suite
starts no browser (R-G6).
"""

from __future__ import annotations

import re
import uuid

import pytest
from sqlalchemy import select

from app.core import crypto
from app.db import models as m
from app.services import sequence_engine as engine
from app.services import system_settings
from app.services import unsubscribe_events as events
from app.services import unsubscribe_page as page

BROWSER = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
           "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")
CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/140.0.0.0 Safari/537.36")
ONE_CLICK = {"List-Unsubscribe": "One-Click"}


def _report(**over) -> dict:
    report = {"hold_ms": 1012, "input": "mouse", "trusted": True, "webdriver": False,
              "signals": {"languages": 2, "screen": 2073600, "visible": True, "moves": 14,
                          "touch_points": 0}}
    report.update(over)
    return report


def _classify(report=None, *, state=page.OK, age_ms=4000, agent=CHROME, hints=None, **how):
    return page.classify(_report() if report is None else report, challenge_state=state,
                         age_ms=age_ms, user_agent=agent, client_hints=hints, **how)


# --------------------------------------------------------------------------
# The pure decision
# --------------------------------------------------------------------------

class TestClassify:
    def test_an_ordinary_hold_is_a_person(self):
        assert _classify() == (events.HUMAN, [])

    @pytest.mark.parametrize("kind,signals", [
        ("touch", {"languages": 1, "screen": 1, "visible": True, "moves": 0, "touch_points": 5}),
        ("pen", {"languages": 1, "screen": 1, "visible": True, "moves": 0, "touch_points": 1}),
        ("keyboard", {"languages": 1, "screen": 1, "visible": True, "moves": 0,
                      "touch_points": 0}),
    ])
    def test_touch_pen_and_keyboard_are_people_too(self, kind, signals):
        assert _classify(_report(input=kind, signals=signals)) == (events.HUMAN, [])

    @pytest.mark.parametrize("change,reason", [
        ({"webdriver": True}, "webdriver"),
        ({"trusted": False}, "untrusted_event"),
        ({"trusted": None}, "untrusted_event"),
        ({"trusted": "true"}, "untrusted_event"),
        ({"hold_ms": 0}, "hold_too_short"),
        ({"hold_ms": page.MIN_HOLD_MS - 1}, "hold_too_short"),
        ({"hold_ms": -5000}, "hold_too_short"),
        ({"hold_ms": None}, "hold_too_short"),
        ({"hold_ms": "1500"}, "hold_too_short"),
        ({"hold_ms": True}, "hold_too_short"),
        ({"hold_ms": float("nan")}, "hold_too_short"),
        ({"hold_ms": 10 ** 400}, "hold_too_short"),
        ({"hold_ms": 60_000}, "hold_impossible"),
    ])
    def test_clear_automation_is_refused(self, change, reason):
        verdict, reasons = _classify(_report(**change))
        assert verdict == events.AUTOMATION_BLOCKED
        assert reasons == [reason]

    @pytest.mark.parametrize("state", [page.MISSING, page.INVALID, page.EXPIRED])
    def test_a_bad_challenge_is_refused(self, state):
        assert _classify(state=state) == (events.AUTOMATION_BLOCKED, [f"challenge_{state}"])

    def test_a_confirmation_faster_than_the_hold_is_refused(self):
        assert _classify(age_ms=page.MIN_DWELL_MS - 1) == (
            events.AUTOMATION_BLOCKED, ["dwell_too_short"])

    def test_at_the_boundary_a_person_is_not_refused(self):
        verdict, _ = _classify(_report(hold_ms=page.MIN_HOLD_MS), age_ms=page.MIN_DWELL_MS)
        assert verdict != events.AUTOMATION_BLOCKED

    @pytest.mark.parametrize("change,kwargs,reason", [
        ({}, {"agent": None}, "no_user_agent"),
        ({}, {"age_ms": page.FAST_DWELL_MS - 1}, "very_fast"),
        ({"webdriver": None}, {}, "webdriver_unknown"),
        ({"input": "brainwave"}, {}, "input_unknown"),
        ({"input": ["mouse"]}, {}, "input_unknown"),
        ({"signals": None}, {}, "signals_missing"),
        ({"signals": {"languages": 0, "screen": 1, "visible": True, "moves": 1}}, {},
         "no_languages"),
        ({"signals": {"languages": 1, "screen": 0, "visible": True, "moves": 1}}, {},
         "no_screen"),
        ({"signals": {"languages": 1, "screen": 1, "visible": False, "moves": 1}}, {},
         "page_not_visible"),
        ({"signals": {"languages": 1, "screen": 1, "visible": True, "moves": 0}}, {},
         "no_pointer_movement"),
        ({"input": "touch"}, {}, "no_touch_screen"),
    ])
    def test_merely_odd_is_suspected_and_never_refused(self, change, kwargs, reason):
        assert _classify(_report(**change), **kwargs) == (
            events.AUTOMATION_SUSPECTED, [reason])

    def test_an_ordinary_button_is_a_person_and_says_so(self):
        assert _classify(_report(hold_ms=None, input=None), how="click") == (
            events.HUMAN, ["click_confirm"])

    def test_the_plain_form_is_honoured_and_not_called_a_person(self):
        """Changed 2026-12-28: it was HUMAN. A form reports nothing about who
        sent it, so counting it as a person's was a claim we could not make."""
        assert _classify({}, how="no_script") == (events.UNVERIFIED, ["no_script"])

    @pytest.mark.parametrize("change,kwargs,reason", [
        ({"webdriver": True}, {}, "webdriver"),
        ({}, {"agent": "Mozilla/5.0 (compatible; GPTBot/1.2)"}, "declared_automation"),
        ({}, {"age_ms": page.MIN_DWELL_MS - 1}, "dwell_too_short"),
        ({}, {"state": page.EXPIRED}, "challenge_expired"),
    ])
    @pytest.mark.parametrize("how", ["click", "no_script"])
    def test_the_ordinary_button_still_refuses_clear_automation(self, how, change, kwargs,
                                                                reason):
        if how == "no_script" and change:
            return                                          # a form reports no signals
        assert _classify(_report(**change), how=how, **kwargs) == (
            events.AUTOMATION_BLOCKED, [reason])

    @pytest.mark.parametrize("change,kwargs,reason", [
        # Voice control and screen readers press buttons through script.
        ({"trusted": False}, {}, "untrusted_event"),
        ({"webdriver": None}, {}, "webdriver_unknown"),
        ({"signals": None}, {}, "signals_missing"),
        ({}, {"agent": None}, "no_user_agent"),
        ({}, {"age_ms": page.FAST_DWELL_MS - 1}, "very_fast"),
    ])
    def test_an_odd_press_of_it_is_suspected_and_never_refused(self, change, kwargs, reason):
        assert _classify(_report(**change), how="click", **kwargs) == (
            events.AUTOMATION_SUSPECTED, ["click_confirm", reason])

    def test_every_reason_can_be_stored(self):
        _, clear = _classify({}, state=page.INVALID, agent="GPTBot/1.1")
        _, odd = _classify(_report(webdriver=None, input=None, signals={}), agent=None,
                           age_ms=1000)
        assert len(clear) >= 4 and len(odd) >= 5
        assert events._reasons(clear + odd) == clear + odd


class TestDeclaredAutomation:
    @pytest.mark.parametrize("agent,name", [
        ("Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/140.0.0.0 Safari/537.36",
         "HeadlessChrome"),
        ("Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)", "ClaudeBot"),
        ("Mozilla/5.0 (compatible; Claude-User/1.0)", "Claude"),
        ("Mozilla/5.0 (compatible; GPTBot/1.2; +https://openai.com/gptbot)", "GPTBot"),
        ("Mozilla/5.0 (compatible; ChatGPT-User/1.0)", "ChatGPT"),
        ("Mozilla/5.0 (compatible; Perplexity-User/1.0)", "Perplexity"),
        ("facebookexternalhit/1.1", "Meta preview"),
        ("python-requests/2.32", "Python client"),
        ("curl/8.5.0", "Command line client"),
        ("Go-http-client/2.0", "HTTP client"),
        ("Mozilla/5.0 (compatible; ExampleBot/3.1)", "Other bot"),
        # A crawler that dresses as a phone still names itself.
        ("Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X Build/MMB29P) AppleWebKit/537.36 "
         "Chrome/120.0 Mobile Safari/537.36 (compatible; ExampleBot/2.1; +x)", "Other bot"),
        ("Mozilla/5.0 (Linux; Android 10; compatible; ExampleBot/1.0)", "Other bot"),
    ])
    def test_a_program_that_names_itself_is_known(self, agent, name):
        assert page.declared_automation(agent) == name
        assert events._family(name) == name                 # and the name can be stored
        assert _classify(agent=agent)[0] == events.AUTOMATION_BLOCKED

    def test_client_hints_give_a_headless_browser_away(self):
        hints = '"HeadlessChrome";v="140", "Not=A?Brand";v="24"'
        assert _classify(hints=hints) == (events.AUTOMATION_BLOCKED, ["declared_automation"])

    @pytest.mark.parametrize("agent", [
        BROWSER, CHROME,
        # Cubot is a phone maker.
        "Mozilla/5.0 (Linux; Android 13; CUBOT NOTE 21) AppleWebKit/537.36 (KHTML, like "
        "Gecko) Chrome/139.0.0.0 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 9; CUBOT_X19) AppleWebKit/537.36 Chrome/120.0 Mobile",
        # Phones whose model happens to contain "bot".
        *(f"Mozilla/5.0 (Linux; Android 11; {model}) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/120.0.0.0 Mobile Safari/537.36"
          for model in ("X-BOT", "X-BOT Build/RP1A.200720.011", "S-CUBOT X50", "ROBOT",
                        "moto g(7) X-BOT")),
        "Mozilla/5.0 (Linux; U; Android 9; en-us; X-BOT Build/PPR1) AppleWebKit/537.36 "
        "Chrome/90.0 Mobile Safari/537.36",
        # Links opened inside other apps.
        BROWSER + " [LinkedInApp]/9.29",
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, "
        "like Gecko) Mobile/15E148 [FBAN/FBIOS;FBAV/480.0]",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Electron/33.0.0 Safari/537.36",
    ])
    def test_a_persons_browser_is_not_refused(self, agent):
        assert page.declared_automation(agent) is None
        assert _classify(agent=agent)[0] == events.HUMAN
        assert events._family(page.agent_family(agent))


class TestChallenge:
    def test_it_reads_back_for_its_own_link_only(self):
        challenge = page.make_challenge("link-a")
        assert page.read_challenge(challenge, "link-a")[0] == page.OK
        assert page.read_challenge(challenge, "link-b")[0] == page.INVALID

    def test_its_age_is_the_servers_and_it_expires(self, monkeypatch):
        challenge = page.make_challenge("link")
        now = page._now_ms()
        monkeypatch.setattr(page, "_now_ms", lambda: now + 5_000)
        state, age = page.read_challenge(challenge, "link")
        assert state == page.OK and 4_000 < age < 7_000
        monkeypatch.setattr(page, "_now_ms", lambda: now + page.CHALLENGE_TTL_MS + 1_000)
        assert page.read_challenge(challenge, "link")[0] == page.EXPIRED

    @pytest.mark.parametrize("value,state", [
        (None, page.MISSING), ("", page.MISSING), (12, page.MISSING), ("nonsense", page.INVALID)])
    def test_anything_else_is_refused(self, value, state):
        assert page.read_challenge(value, "link")[0] == state

    def test_an_unsubscribe_token_is_not_a_challenge_and_the_reverse(self):
        token = engine.make_unsubscribe_token(uuid.uuid4(), "a@example.com")
        assert page.read_challenge(token, token)[0] == page.INVALID
        with pytest.raises(ValueError):
            engine.parse_unsubscribe_payload(page.make_challenge(token))

    def test_one_from_the_future_is_refused(self):
        token = "link"
        challenge = crypto.encrypt_link_json({
            "purpose": page.CHALLENGE_PURPOSE, "for": page._binding(token),
            "iat": page._now_ms() + 10 * page.CLOCK_MARGIN_MS})
        assert page.read_challenge(challenge, token)[0] == page.INVALID


# --------------------------------------------------------------------------
# The routes
# --------------------------------------------------------------------------

@pytest.fixture()
def lead(verified_leads):
    return verified_leads[0]


@pytest.fixture()
def web(leads_client):
    leads_client.headers.pop("Authorization", None)         # a recipient has no account
    leads_client.headers["User-Agent"] = CHROME
    return leads_client


@pytest.fixture()
def page_on(db_session):
    system_settings.set(db_session, "unsubscribe_confirm_page_enabled", True)
    db_session.commit()


def _token(lead) -> str:
    return engine.make_unsubscribe_token(lead.id, lead.email)


def _suppressed(db, address) -> bool:
    db.expire_all()
    return db.execute(select(m.SuppressionEntry).where(
        m.SuppressionEntry.email == address.lower())).first() is not None


def _events(db, verdict=None) -> list[m.UnsubscribeEvent]:
    rows = db.execute(select(m.UnsubscribeEvent)).scalars().all()
    return [r for r in rows if verdict is None or r.verdict == verdict]


def _challenge_on(html: str) -> str:
    return re.search(r'data-challenge="([^"]+)"', html).group(1)


@pytest.fixture()
def hold(web, monkeypatch):
    """Open the page, wait `after_ms`, and send what a held button sends."""
    def _hold(token, *, after_ms=4_000, headers=None, **over):
        opened = web.get(f"/unsubscribe/{token}")
        assert opened.status_code == 200
        report = _report(challenge=_challenge_on(opened.text))
        report.update(over)
        real = page._now_ms
        with monkeypatch.context() as patch:
            patch.setattr(page, "_now_ms", lambda: real() + after_ms)
            return web.post(f"/unsubscribe/{token}/confirm", json=report, headers=headers)
    return _hold


@pytest.mark.usefixtures("page_on")
class TestOpeningTheLinkChangesNothing:
    @pytest.mark.parametrize("method", ["GET", "HEAD"])
    @pytest.mark.parametrize("agent", [CHROME, "curl/8.5.0", "Mozilla/5.0 (compatible; GPTBot/1)"])
    def test_nobody_is_unsubscribed_by_opening_it(self, web, db_session, enrolled, lead,
                                                  method, agent):
        r = web.request(method, f"/unsubscribe/{_token(lead)}", headers={"User-Agent": agent})
        assert r.status_code == 200
        assert not _suppressed(db_session, lead.email)
        assert db_session.execute(select(m.SuppressionEntry)).first() is None
        assert db_session.execute(select(m.Outcome)).first() is None
        enrollment = db_session.execute(select(m.SequenceEnrollment).where(
            m.SequenceEnrollment.lead_id == lead.id)).scalar_one()
        assert enrollment.status is not m.EnrollmentStatus.STOPPED

    def test_a_view_is_recorded_once_however_often_it_is_opened(self, web, db_session, lead):
        for _ in range(5):
            web.get(f"/unsubscribe/{_token(lead)}")
        rows = _events(db_session)
        assert [(r.verdict, r.method, r.agent_family) for r in rows] == [
            (events.PAGE_VIEWED, events.PAGE, "Chrome")]
        assert rows[0].lead_id == lead.id and rows[0].user_id is not None

    def test_an_invalid_link_says_so_and_sets_nothing(self, web, db_session):
        for r in (web.get("/unsubscribe/nope"), web.post("/unsubscribe/nope", data=ONE_CLICK)):
            assert r.status_code == 400 and "not valid" in r.text
        assert web.head("/unsubscribe/nope").status_code == 400
        r = web.post("/unsubscribe/nope/confirm", json=_report())
        assert r.status_code == 400 and r.json()["unsubscribed"] is False
        assert db_session.execute(select(m.SuppressionEntry)).first() is None


@pytest.mark.usefixtures("page_on")
class TestThePage:
    def test_it_is_self_contained_and_says_how_to_opt_out_without_the_button(self, web, lead):
        r = web.get(f"/unsubscribe/{_token(lead)}")
        assert "Press and hold to unsubscribe" in r.text
        assert 'reply to the email with the word "unsubscribe"' in r.text
        assert "<noscript>" in r.text and 'aria-live="polite"' in r.text
        assert "prefers-reduced-motion" in r.text and "prefers-color-scheme: dark" in r.text
        assert "http://" not in r.text and "https://" not in r.text
        assert not re.search(r"<(script|link|img|iframe)[^>]+(?:src|href)=\"(?!data:)", r.text)
        assert "__" not in re.sub(r'(?:data-challenge|nonce|value|action)="[^"]+"', "", r.text)

    def test_it_never_shows_the_address_and_repeats_the_link_only_in_the_form(self, web, lead):
        """Changed requirement (review finding 1): with JavaScript off, the form
        is the only way to reach the confirm route, so it must name the link."""
        token = _token(lead)
        r = web.get(f"/unsubscribe/{token}")
        assert lead.email not in r.text and lead.full_name not in r.text
        assert r.text.count(token) == 1 and f'action="{token}/confirm"' in r.text

    def test_there_is_a_way_for_people_who_cannot_hold(self, web, lead):
        r = web.get(f"/unsubscribe/{_token(lead)}")
        toggle = re.search(r'<button id="simple-toggle"[^>]*>([^<]+)</button>', r.text)
        assert toggle.group(1) == "Can't press and hold?"
        assert 'aria-expanded="false"' in toggle.group(0)
        assert 'aria-controls="simple"' in toggle.group(0)
        panel = re.search(r'<div id="simple"[^>]*>(.*?)</div>', r.text, re.S).group(1)
        assert re.search(r'<button id="simple-confirm" type="button">Confirm unsubscribe<', panel)

    def test_without_javascript_there_is_an_ordinary_form(self, web, lead):
        r = web.get(f"/unsubscribe/{_token(lead)}")
        noscript = re.search(r"<noscript>(.*?)</noscript>", r.text, re.S).group(1)
        assert '<form method="post"' in noscript and 'name="challenge"' in noscript
        assert re.search(r'<button type="submit">Confirm unsubscribe</button>', noscript)
        assert "form-action 'self'" in r.headers["content-security-policy"]

    def test_the_policy_lets_its_own_script_and_style_run_and_nothing_else(self, web, lead):
        first, second = (web.get(f"/unsubscribe/{_token(lead)}") for _ in range(2))
        policy = first.headers["content-security-policy"]
        nonce = re.search(r"script-src 'nonce-([^']+)'", policy).group(1)
        assert f'<script nonce="{nonce}">' in first.text
        assert f'<style nonce="{nonce}">' in first.text
        assert first.text.count("<script") == 1 and first.text.count("<style") == 1
        assert " style=" not in first.text and " onclick" not in first.text
        assert "default-src 'none'" in policy and "unsafe" not in policy
        assert nonce not in second.text                     # a new one each time

    def test_it_is_not_cached_indexed_or_leaked_as_a_referrer(self, web, lead):
        headers = web.get(f"/unsubscribe/{_token(lead)}").headers
        assert headers["cache-control"] == "no-store"
        assert "noindex" in headers["x-robots-tag"]
        assert headers["referrer-policy"] == "no-referrer"


@pytest.mark.usefixtures("page_on")
class TestConfirm:
    def test_a_held_button_unsubscribes_and_stops_the_sequence(self, hold, db_session, enrolled,
                                                               lead):
        token = _token(lead)
        message = db_session.execute(select(m.Message).where(
            m.Message.lead_id == lead.id)).scalars().first()
        message.unsubscribe_token = token
        db_session.commit()

        r = hold(token)

        assert r.status_code == 200 and r.json() == {"unsubscribed": True}
        assert _suppressed(db_session, lead.email)
        enrollment = db_session.execute(select(m.SequenceEnrollment).where(
            m.SequenceEnrollment.lead_id == lead.id)).scalar_one()
        assert enrollment.status is m.EnrollmentStatus.STOPPED
        row, = _events(db_session, events.HUMAN)
        assert (row.method, row.reasons_json, row.message_id) == (events.PAGE, [], message.id)

    def test_an_odd_one_is_honoured_and_marked(self, hold, db_session, lead):
        assert hold(_token(lead), signals=None).json() == {"unsubscribed": True}
        assert _suppressed(db_session, lead.email)
        row, = _events(db_session, events.AUTOMATION_SUSPECTED)
        assert row.reasons_json == ["signals_missing"]

    @pytest.mark.parametrize("over,reason", [
        ({"webdriver": True}, "webdriver"), ({"trusted": False}, "untrusted_event"),
        ({"hold_ms": 40}, "hold_too_short"), ({"challenge": None}, "challenge_missing"),
        ({"challenge": "forged"}, "challenge_invalid"), ({"after_ms": 0}, "dwell_too_short"),
        ({"headers": {"User-Agent": "python-httpx/0.28"}}, "declared_automation"),
    ])
    def test_clear_automation_is_refused_and_told_what_to_do(self, hold, db_session, lead,
                                                             over, reason):
        r = hold(_token(lead), **over)
        assert r.status_code == 200 and r.json()["unsubscribed"] is False
        assert "hold" in r.json()["message"]
        assert ("again" in r.json()["message"]) or ("once more" in r.json()["message"])
        assert not _suppressed(db_session, lead.email)
        row, = _events(db_session, events.AUTOMATION_BLOCKED)
        assert row.lead_id == lead.id and row.method == events.PAGE
        assert reason in row.reasons_json

    def test_repeated_refusals_store_one_row_and_never_block_the_person(self, hold, db_session,
                                                                        lead):
        for _ in range(25):
            assert hold(_token(lead), webdriver=True).status_code == 200
        assert len(_events(db_session, events.AUTOMATION_BLOCKED)) == 1
        assert hold(_token(lead)).json() == {"unsubscribed": True}
        assert _suppressed(db_session, lead.email)
        assert len(_events(db_session, events.HUMAN)) == 1

    def test_an_old_tab_works_on_the_second_hold(self, web, hold, db_session, lead, monkeypatch):
        token = _token(lead)
        late = page.CHALLENGE_TTL_MS + 60_000
        first = hold(token, after_ms=late).json()
        assert first["unsubscribed"] is False and "once more" in first["message"]
        assert not _suppressed(db_session, lead.email)
        real = page._now_ms
        monkeypatch.setattr(page, "_now_ms", lambda: real() + late + 4_000)
        r = web.post(f"/unsubscribe/{token}/confirm", json=_report(challenge=first["challenge"]))
        assert r.json() == {"unsubscribed": True}

    @pytest.mark.parametrize("bad", [None, "forged", "retired"])
    def test_a_tab_whose_challenge_is_not_accepted_works_on_the_second_hold(
            self, web, hold, db_session, lead, monkeypatch, bad):
        """After a key change every open tab holds a challenge we cannot read;
        only an EXPIRED one used to be answered with a new one."""
        token = _token(lead)
        if bad == "retired":
            bad = crypto.encrypt_link_json({"purpose": "other"})
        first = hold(token, challenge=bad).json()
        assert first["unsubscribed"] is False and "once more" in first["message"]
        real = page._now_ms
        monkeypatch.setattr(page, "_now_ms", lambda: real() + 8_000)
        r = web.post(f"/unsubscribe/{token}/confirm", json=_report(challenge=first["challenge"]))
        assert r.json() == {"unsubscribed": True} and _suppressed(db_session, lead.email)

    @pytest.mark.parametrize("body", [b"", b"not json", b"[1]", b"null", b"[" * 9000,
                                      b"\xff\xfe", b'{"hold_ms": NaN}'])
    def test_a_malformed_body_is_a_refusal_not_an_error(self, web, db_session, lead, body):
        r = web.post(f"/unsubscribe/{_token(lead)}/confirm", content=body)
        assert r.status_code == 200 and r.json()["unsubscribed"] is False
        assert not _suppressed(db_session, lead.email)

    def test_another_leads_challenge_does_not_work(self, web, hold, db_session, verified_leads):
        other = _challenge_on(web.get(f"/unsubscribe/{_token(verified_leads[1])}").text)
        assert hold(_token(verified_leads[0]), challenge=other).json()["unsubscribed"] is False
        assert not _suppressed(db_session, verified_leads[0].email)

    def test_unsubscribing_twice_is_harmless(self, hold, db_session, lead):
        for _ in range(2):
            assert hold(_token(lead)).json() == {"unsubscribed": True}
        assert len(db_session.execute(select(m.SuppressionEntry).where(
            m.SuppressionEntry.email == lead.email)).all()) == 1

    def test_a_page_opened_before_the_setting_went_off_still_works(self, web, hold, db_session,
                                                                   lead, monkeypatch):
        token = _token(lead)
        challenge = _challenge_on(web.get(f"/unsubscribe/{token}").text)
        system_settings.set(db_session, "unsubscribe_confirm_page_enabled", False)
        db_session.commit()
        real = page._now_ms
        monkeypatch.setattr(page, "_now_ms", lambda: real() + 4_000)
        r = web.post(f"/unsubscribe/{token}/confirm", json=_report(challenge=challenge))
        assert r.json() == {"unsubscribed": True} and _suppressed(db_session, lead.email)


@pytest.mark.usefixtures("page_on")
class TestWithoutHolding:
    """Screen readers, voice and switch control cannot hold a button, and
    JavaScript may be off. 16 CFR 316.5: they must still be able to opt out."""

    def _press(self, hold, token, **over):
        return hold(token, how="click", hold_ms=None, input=None, **over)

    @pytest.fixture()
    def submit(self, web, monkeypatch):
        """Open the page and submit its no-JavaScript form."""
        def _submit(token, *, after_ms=4_000, challenge=None, headers=None):
            opened = web.get(f"/unsubscribe/{token}", headers={"User-Agent": CHROME})
            value = re.search(r'name="challenge" value="([^"]+)"', opened.text).group(1)
            real = page._now_ms
            with monkeypatch.context() as patch:
                patch.setattr(page, "_now_ms", lambda: real() + after_ms)
                return web.post(f"/unsubscribe/{token}/confirm", headers=headers,
                                data={"challenge": value if challenge is None else challenge})
        return _submit

    def test_the_ordinary_button_unsubscribes(self, hold, db_session, lead):
        assert self._press(hold, _token(lead)).json() == {"unsubscribed": True}
        assert _suppressed(db_session, lead.email)
        row, = _events(db_session, events.HUMAN)
        assert (row.method, row.reasons_json) == (events.PAGE, ["click_confirm"])

    @pytest.mark.parametrize("over", [
        {"webdriver": True}, {"after_ms": 0},
        {"headers": {"User-Agent": "Mozilla/5.0 (compatible; GPTBot/1.2)"}}])
    def test_it_refuses_clear_automation_in_its_own_words(self, hold, db_session, lead, over):
        r = self._press(hold, _token(lead), **over).json()
        assert r["unsubscribed"] is False
        assert "hold" not in r["message"] and "unsubscribe" in r["message"]
        assert not _suppressed(db_session, lead.email)
        assert len(_events(db_session, events.AUTOMATION_BLOCKED)) == 1

    def test_assistive_software_that_presses_through_script_is_honoured(self, hold, db_session,
                                                                       lead):
        assert self._press(hold, _token(lead), trusted=False).json() == {"unsubscribed": True}
        row, = _events(db_session, events.AUTOMATION_SUSPECTED)
        assert row.reasons_json == ["click_confirm", "untrusted_event"]

    def test_the_form_unsubscribes_and_answers_with_a_page(self, submit, db_session, enrolled,
                                                           lead):
        r = submit(_token(lead))
        assert r.status_code == 200 and "text/html" in r.headers["content-type"]
        assert "unsubscribed" in r.text and "<form" not in r.text
        assert r.headers["referrer-policy"] == "no-referrer"
        assert _suppressed(db_session, lead.email)
        row, = _events(db_session, events.UNVERIFIED)      # was HUMAN, see TestClassify
        assert (row.method, row.reasons_json) == (events.PAGE, ["no_script"])

    @pytest.mark.parametrize("over", [{"after_ms": 0}, {"challenge": "forged"},
                                      {"challenge": ""},
                                      {"after_ms": page.CHALLENGE_TTL_MS + 60_000},
                                      {"headers": {"User-Agent": "python-httpx/0.28"}}])
    def test_a_refused_form_is_not_reported_as_done_and_can_be_sent_again(
            self, submit, db_session, lead, over):
        r = submit(_token(lead), **over)
        said = re.search(r'<p id="status"[^>]*>([^<]+)</p>', r.text).group(1)
        assert r.status_code == 400 and "nothing has changed" in said and "hold" not in said
        assert re.search(r'action="confirm">.*name="challenge" value="[^"]+"', r.text, re.S)
        assert not _suppressed(db_session, lead.email)
        assert submit(_token(lead)).status_code == 200
        assert _suppressed(db_session, lead.email)

    def test_a_form_with_an_invalid_link_says_so(self, web):
        r = web.post("/unsubscribe/nope/confirm", data={"challenge": "x"})
        assert r.status_code == 400 and "not valid" in r.text
        assert "text/html" in r.headers["content-type"]


class TestTheAddressThatGotTheEmail:
    """A lead's address can change after an email went out. The person who opted
    out is the one at the OLD address; suppressing only the new one left them
    mailable by every other account and by a re-import."""

    @pytest.mark.parametrize("on", [True, False])
    def test_both_addresses_are_suppressed(self, web, db_session, lead, on):
        system_settings.set(db_session, "unsubscribe_confirm_page_enabled", on)
        token, old = _token(lead), lead.email
        lead.email = "new.address@example.com"
        db_session.commit()
        assert web.post(f"/unsubscribe/{token}", data=ONE_CLICK).status_code == 200
        assert _suppressed(db_session, old) and _suppressed(db_session, lead.email)
        row = db_session.execute(select(m.ConsentEvent).where(
            m.ConsentEvent.identifier == old)).scalar_one()
        assert "changed" in row.detail
        assert len(_events(db_session, events.MAIL_APP)) == 1

    def test_the_same_address_in_other_letters_is_one(self, web, db_session, lead):
        token = engine.make_unsubscribe_token(lead.id, lead.email.upper())
        assert web.post(f"/unsubscribe/{token}", data=ONE_CLICK).status_code == 200
        assert len(db_session.execute(select(m.SuppressionEntry)).all()) == 1


class TestOneClickPost:
    """RFC 8058 and R-L2: no confirmation, whatever the setting and the sender."""

    BODIES = [
        ({"data": ONE_CLICK}),
        ({"files": {"List-Unsubscribe": (None, "One-Click")}}),
        ({"content": b"List-Unsubscribe=One-Click"}),
        ({"content": b"list-unsubscribe=one-click",
          "headers": {"Content-Type": "text/plain"}}),
    ]

    @pytest.mark.parametrize("sent", BODIES)
    @pytest.mark.parametrize("on", [True, False])
    def test_it_is_honoured_at_once(self, web, db_session, lead, sent, on):
        system_settings.set(db_session, "unsubscribe_confirm_page_enabled", on)
        db_session.commit()
        r = web.post(f"/unsubscribe/{_token(lead)}", **sent)
        assert r.status_code == 200 and "unsubscribed" in r.text.lower()
        assert _suppressed(db_session, lead.email)
        row, = _events(db_session)
        assert (row.verdict, row.method) == (events.MAIL_APP, events.ONE_CLICK)

    @pytest.mark.usefixtures("page_on")
    def test_a_server_side_agent_is_not_held_against_it(self, web, db_session, lead):
        r = web.post(f"/unsubscribe/{_token(lead)}", data=ONE_CLICK,
                     headers={"User-Agent": "Go-http-client/2.0"})
        assert r.status_code == 200 and _suppressed(db_session, lead.email)

    @pytest.mark.usefixtures("page_on")
    def test_a_flood_of_refusals_never_limits_it(self, web, db_session, lead):
        for _ in range(60):
            web.post(f"/unsubscribe/{_token(lead)}/confirm", json={})
            web.post(f"/unsubscribe/{_token(lead)}")
        assert web.post(f"/unsubscribe/{_token(lead)}", data=ONE_CLICK).status_code == 200
        assert _suppressed(db_session, lead.email)
        assert len(_events(db_session, events.AUTOMATION_BLOCKED)) == 2     # page, one_click

    @pytest.mark.usefixtures("page_on")
    @pytest.mark.parametrize("sent", [{}, {"data": {"List-Unsubscribe": "maybe"}},
                                      {"data": {"other": "One-Click"}}])
    def test_any_other_post_gets_the_button_and_is_not_reported_as_done(
            self, web, db_session, lead, sent):
        r = web.post(f"/unsubscribe/{_token(lead)}", **sent)
        assert r.status_code == 400 and "Press and hold" in r.text
        assert not _suppressed(db_session, lead.email)
        row, = _events(db_session)
        assert (row.verdict, row.reasons_json) == (
            events.AUTOMATION_BLOCKED, ["one_click_body_missing"])


class TestSettingOff:
    """The default: today's behaviour, now with a record."""

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_the_link_unsubscribes_at_once_and_is_recorded_as_unverified(
            self, web, db_session, lead, method):
        r = getattr(web, method)(f"/unsubscribe/{_token(lead)}")
        assert r.status_code == 200 and "You're unsubscribed." in r.text
        assert "content-security-policy" not in r.headers
        assert _suppressed(db_session, lead.email)
        row, = _events(db_session)
        assert (row.verdict, row.method) == (events.UNVERIFIED, events.LEGACY_LINK)

    def test_a_head_request_is_answered_and_changes_nothing(self, web, db_session, lead):
        """Changed 2026-12-28: it was 405, which a link checker reads as a broken
        unsubscribe link in the email (ROOT_CAUSES finding 28)."""
        assert web.head(f"/unsubscribe/{_token(lead)}").status_code == 200
        assert not _suppressed(db_session, lead.email)


@pytest.mark.usefixtures("page_on")
class TestAfterErasure:
    """CAN-SPAM: an opt-out is honoured when the sender's records are gone. The
    address in the token is the only copy left."""

    ADDRESS = "gone@example.com"

    def _gone(self) -> str:
        return engine.make_unsubscribe_token(uuid.uuid4(), self.ADDRESS)

    def _ledger(self, db):
        return db.execute(select(m.ConsentEvent).where(
            m.ConsentEvent.identifier == self.ADDRESS,
            m.ConsentEvent.source == "unsubscribe_link")).scalars().all()

    def test_opening_the_link_still_changes_nothing(self, web, db_session):
        assert web.get(f"/unsubscribe/{self._gone()}").status_code == 200
        assert not _suppressed(db_session, self.ADDRESS) and _events(db_session) == []

    def test_a_held_button_suppresses_the_address(self, hold, db_session):
        assert hold(self._gone()).json() == {"unsubscribed": True}
        assert _suppressed(db_session, self.ADDRESS) and self._ledger(db_session)
        row, = _events(db_session)
        assert (row.verdict, row.lead_id, row.user_id) == (events.HUMAN, None, None)

    def test_the_one_click_post_suppresses_the_address(self, web, db_session):
        assert web.post(f"/unsubscribe/{self._gone()}", data=ONE_CLICK).status_code == 200
        assert _suppressed(db_session, self.ADDRESS) and self._ledger(db_session)

    def test_an_erased_leads_tombstone_is_suppressed_by_the_address_in_the_token(
            self, hold, db_session, lead):
        token, address = _token(lead), lead.email
        lead.email = None
        db_session.commit()
        assert hold(token).json() == {"unsubscribed": True}
        assert _suppressed(db_session, address)

    def test_automation_is_refused_and_leaves_no_row_nobody_can_read(self, hold, db_session):
        for _ in range(3):
            assert hold(self._gone(), webdriver=True).json()["unsubscribed"] is False
        assert not _suppressed(db_session, self.ADDRESS) and _events(db_session) == []


class TestTheRecordNeverCostsTheOptOut:
    @pytest.mark.parametrize("on", [True, False])
    def test_the_opt_out_is_already_committed_when_the_event_is_written(
            self, web, hold, db_session, lead, monkeypatch, on):
        system_settings.set(db_session, "unsubscribe_confirm_page_enabled", on)
        db_session.commit()
        real, seen = events.record, []

        def explode(db, **kwargs):
            if kwargs["verdict"] == events.PAGE_VIEWED:
                return real(db, **kwargs)
            db.rollback()                       # anything uncommitted is lost here
            seen.append(_suppressed(db, lead.email))
            raise RuntimeError("the table is gone")

        monkeypatch.setattr(events, "record", explode)
        r = hold(_token(lead)) if on else web.get(f"/unsubscribe/{_token(lead)}")
        assert r.status_code == 200
        assert seen == [True]
        assert _suppressed(db_session, lead.email)

    @pytest.mark.usefixtures("page_on")
    def test_no_address_or_token_reaches_a_log(self, hold, lead, caplog):
        from structlog.testing import capture_logs  # noqa: PLC0415

        token = _token(lead)
        with caplog.at_level("DEBUG", logger="app"), capture_logs() as structured:
            hold(token, webdriver=True)
            hold(token)
        ours = [r.getMessage() for r in caplog.records if r.name.startswith("app.")]
        assert ours                                         # the capture works
        for text in (lead.email, token):
            assert text not in repr(structured) + repr(ours)


class TestOptOutsThatDidNotUseTheLink:
    @pytest.mark.parametrize("source,method", [
        ("reply", events.REPLY), ("whatsapp_reply", events.REPLY),
        ("linkedin_reply", events.REPLY), ("whatsapp_stop", events.REPLY),
        ("call_stop_request", events.REPLY), ("manual", events.MANUAL)])
    def test_each_is_recorded_as_a_persons_own(self, db_session, lead, source, method):
        engine.unsubscribe_lead(db_session, lead, source=source)
        row, = _events(db_session)
        assert (row.verdict, row.method, row.reasons_json, row.lead_id) == (
            events.HUMAN, method, [f"source_{source}"], lead.id)
        assert _suppressed(db_session, lead.email)

    def test_the_message_replied_to_is_kept(self, db_session, enrolled, lead):
        message = db_session.execute(select(m.Message).where(
            m.Message.lead_id == lead.id)).scalars().first()
        engine.unsubscribe_lead(db_session, lead, source="reply", message_id=message.id)
        assert _events(db_session)[0].message_id == message.id

    @pytest.mark.usefixtures("page_on")
    def test_a_page_opt_out_is_not_recorded_twice(self, hold, db_session, lead):
        hold(_token(lead))
        assert [r.verdict for r in _events(db_session)] == [events.PAGE_VIEWED, events.HUMAN]

    def test_the_sources_in_use_are_the_ones_tested(self):
        """A new caller's source must be looked at: the method is read from it."""
        from app.services import reply_draft_score, voice_twin  # noqa: PLC0415

        assert reply_draft_score.UNSUBSCRIBE_SOURCE == "reply"
        assert voice_twin.CALL_STOP_SOURCE == "call_stop_request"
