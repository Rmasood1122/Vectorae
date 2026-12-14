"""The automatic dialler after its first review (docs/features/auto-dialler.md,
sections 5 to 7): what a FAILED dial does to the claim, the lead, the daily
slot and the sweep; the lead's own time zone; the scan; and what a failure
may log.

The provider failures here are raised by the REAL clients
(`VapiClient.create_call`, `ElevenLabsClient.create_call`) over a fake HTTP
transport, because both post outside `_transport()`: a time-out or a refused
connection leaves them as a raw `httpx` exception, not a `VoiceProviderError`.

Offline, SQLite, FakeClaude; `now` is pinned in every test.
"""

# ruff: noqa: F811 -- pytest fixtures imported from test_auto_dialler
from __future__ import annotations

import logging
from datetime import timedelta

import httpx
import pytest
from structlog.testing import capture_logs

from app.db import models as m
from app.integrations import voice_providers
from app.services import auto_dialler, phone_calls, system_settings

from .conftest import NOW
from .test_auto_dialler import (  # noqa: F401 -- fixtures
    blocked_by,
    make_lead,
    of,
    other_account,
    owner,
    ready,
    run,
    voice,
)

OVERRIDES_ON = {"platform_settings": {"overrides": {"conversation_config_override": {
    "agent": {"first_message": True, "prompt": {"prompt": True}}, "tts": {"voice_id": True}}}}}


class FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code, self._body = status_code, body if body is not None else {}
        self.text, self.content = "provider said so", b"{}"

    def json(self):
        return self._body


#: "The provider placed the call": answered with a new call id each time.
OK = "ok"


class FakeHttp:
    """Stands where `httpx.Client` does. `answer` is what a POST meets: a
    response, or the exception the transport raises."""

    def __init__(self, answer, get_error=None):
        self.answer, self.posts, self.gets, self.get_error = answer, [], [], get_error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, **kwargs):
        self.gets.append(url)
        if self.get_error is not None:
            raise self.get_error
        return FakeResponse(200, OVERRIDES_ON)

    def post(self, url, **kwargs):
        if "/text-to-speech/" in url:
            return FakeResponse(200)
        self.posts.append(url)
        answer = self.answer.pop(0) if isinstance(self.answer, list) else self.answer
        if isinstance(answer, Exception):
            raise answer
        if answer == OK:
            return FakeResponse(200, {"id": f"call-{len(self.posts)}"})
        return answer


@pytest.fixture()
def provider(monkeypatch, voice):
    """`provider("vapi" | "elevenlabs", answer)` puts the REAL client behind
    the dialler, over a transport that answers every create-call with
    `answer`. Returns the transport (`.posts`, `.answer`)."""

    def _use(name, answer):
        http = FakeHttp(answer)
        monkeypatch.setattr(voice_providers, "_http", lambda: http)
        vapi = voice_providers.VapiClient("key", "phone-number-id") \
            if name in ("vapi", "both") else None
        eleven = voice_providers.ElevenLabsClient("key", agent_id="agent",
                                                  agent_phone_number_id="number") \
            if name in ("elevenlabs", "both") else None
        monkeypatch.setattr("app.integrations.voice_providers.get_clients",
                            lambda db, user_id=None: (vapi, eleven))
        return http

    return _use


def claim_of(db):
    db.expire_all()
    return db.query(m.AutoDialClaim).one()


# ---------------------------------------------------------------------------
# B1 / M2: what a failed dial is, by what the real clients raise
# ---------------------------------------------------------------------------


class TestACallThatMayBeRinging:
    def test_a_callsid_with_no_conversation_is_reported_as_maybe_ringing(self, db_session, ready,
                                                                         provider,
                                                                         verified_strategy):
        """ElevenLabs answered 200 with a Twilio callSid and no conversation:
        the person's phone may already be ringing. An automatic call never
        reaches ElevenLabs (it is Vapi only), so this is read at the channel,
        where a later caller of ElevenLabs would see it."""
        from app.integrations import phone_channel
        from app.integrations.outreach_base import OutboundMessage

        lead = make_lead(db_session, verified_strategy)
        provider("elevenlabs", FakeResponse(200, {"success": False, "callSid": "CA1"}))
        _, eleven = voice_providers.get_clients(db_session, ready.id)
        result = phone_channel.PhoneChannel(session=db_session, vapi=None, eleven=eleven).send(
            OutboundMessage(message_id="m1", lead_id=str(lead.id), to_address="+442079460101",
                            body="Hello", metadata={}))
        assert result.ok is False and result.raw["outcome"] == phone_channel.UNKNOWN

    @pytest.mark.parametrize("status", [500, 502, 503, 504])
    def test_a_server_error_after_the_request_left_is_unknown(self, db_session, ready, provider,
                                                              verified_strategy, status):
        """A 5xx is not an answer about the call: a gateway can time out
        after the provider queued it."""
        make_lead(db_session, verified_strategy)
        http = provider("vapi", FakeResponse(status))
        assert of(run(db_session), ready)["unknown"] == 1
        assert claim_of(db_session).status == auto_dialler.UNKNOWN
        assert phone_calls.calls_used_today(ready.id, NOW) == 1
        http.answer = OK
        run(db_session, now=NOW + timedelta(hours=4))
        assert len(http.posts) == 1

    @pytest.mark.parametrize("error", [httpx.ReadTimeout("t"), httpx.WriteTimeout("t"),
                                       httpx.RemoteProtocolError("closed"),
                                       httpx.ReadError("reset")], ids=lambda e: type(e).__name__)
    def test_a_reply_lost_after_the_request_left_is_unknown(self, db_session, ready, provider,
                                                            verified_strategy, error):
        make_lead(db_session, verified_strategy)
        http = provider("vapi", error)
        assert of(run(db_session), ready)["unknown"] == 1
        assert claim_of(db_session).status == auto_dialler.UNKNOWN
        assert phone_calls.calls_used_today(ready.id, NOW) == 1
        http.answer = OK
        run(db_session, now=NOW + timedelta(hours=4))
        assert len(http.posts) == 1


class TestNothingLeftThisProcess:
    @pytest.mark.parametrize("error", [httpx.ConnectError("dns"), httpx.ConnectTimeout("t"),
                                       httpx.PoolTimeout("t")], ids=lambda e: type(e).__name__)
    def test_a_connection_that_never_opened_costs_the_lead_nothing(self, db_session, ready,
                                                                   provider, verified_strategy,
                                                                   error):
        """Nothing was written to the wire: the claim goes back with its
        attempt, the slot comes back, and the lead is dialled once the
        provider is reachable."""
        make_lead(db_session, verified_strategy)
        http = provider("vapi", error)
        first = of(run(db_session), ready)
        assert (first["dialled"], first["unknown"], first["failed"]) == (0, 0, 1)
        claim = claim_of(db_session)
        assert (claim.status, claim.attempts) == (auto_dialler.RELEASED, 0)
        assert phone_calls.calls_used_today(ready.id, NOW) == 0
        assert db_session.query(m.Call).one().status == "failed"
        http.answer = OK
        assert of(run(db_session, now=NOW + timedelta(minutes=30)), ready)["dialled"] == 1

    @pytest.mark.parametrize("status", [400, 404, 422])
    def test_a_refusal_about_the_number_is_final_for_that_lead_only(self, db_session, ready,
                                                                    provider, verified_strategy,
                                                                    status):
        """The provider answered no to THIS request while other calls
        connect: that lead is never dialled again, and one bad number does
        not pause a provider that is working. (A run of refusals with
        nothing connecting is `TestASystematicRefusal`.)"""
        for n in range(1, 13):
            make_lead(db_session, verified_strategy, n)
        http = provider("vapi", [OK, FakeResponse(status)] + [OK] * 40)
        first = of(run(db_session), ready)
        assert first["quota"] > 2
        assert (first["failed"], first["blocked"]) == (1, None)
        assert first["dialled"] == first["quota"] - 1
        db_session.expire_all()
        final = db_session.query(m.AutoDialClaim).filter(
            m.AutoDialClaim.status == auto_dialler.REFUSED).all()
        assert [(c.attempts, c.reason) for c in final] == [(1, "provider_refused")]
        assert phone_calls.calls_used_today(ready.id, NOW) == first["dialled"]
        asked = len(http.posts)
        later = of(run(db_session, now=NOW + timedelta(minutes=30)), ready)
        assert later["blocked"] is None
        assert len(http.posts) == asked + later["dialled"]        # the refused is not re-asked

    @pytest.mark.parametrize("status", [401, 402, 403, 429])
    def test_a_refusal_of_the_account_stops_it_and_gives_the_lead_back(self, db_session, ready,
                                                                       provider,
                                                                       verified_strategy, status):
        """A rejected key, no credit, a rate limit: the provider refused US,
        not the number. Nothing was placed, so the lead keeps its attempt and
        the circuit opens at once instead of spending a lead a sweep."""
        for n in range(1, 31):
            make_lead(db_session, verified_strategy, n)
        http = provider("vapi", FakeResponse(status))
        first = of(run(db_session), ready)
        assert (first["failed"], first["blocked"]) == (1, "circuit_open") and len(http.posts) == 1
        claim = claim_of(db_session)
        assert (claim.status, claim.attempts) == (auto_dialler.RELEASED, 0)
        assert phone_calls.calls_used_today(ready.id, NOW) == 0
        for i in (1, 2, 3):                 # 90 minutes: inside the cool-down
            held = of(run(db_session, now=NOW + timedelta(minutes=30 * i)), ready)
            assert held["blocked"] == "circuit_open"
        assert len(http.posts) == 1
        probe_at = NOW + auto_dialler.BREAKER_COOLDOWN + timedelta(minutes=30)
        assert of(run(db_session, now=probe_at), ready)["failed"] == 1 and len(http.posts) == 2
        http.answer = OK
        healthy = of(run(db_session, now=probe_at + auto_dialler.BREAKER_COOLDOWN), ready)
        assert healthy["dialled"] >= 1
        db_session.expire_all()
        assert db_session.query(m.AutoDialClaim).filter(
            m.AutoDialClaim.status == auto_dialler.REFUSED).count() == 0


# ---------------------------------------------------------------------------
# M1: a failing provider does not burn the lead pool
# ---------------------------------------------------------------------------


class TestProviderOutage:
    def test_every_attempt_counts_toward_the_sweeps_quota(self, db_session, ready, provider,
                                                          verified_strategy):
        for n in range(1, 9):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 56)     # 2 a sweep at NOW
        http = provider("vapi", httpx.ConnectError("down"))
        result = of(run(db_session), ready)
        assert result["quota"] == 2 and result["failed"] == 2
        assert len(http.posts) == 2 and db_session.query(m.Call).count() == 2

    def test_an_outage_stops_the_account_and_burns_no_lead(self, db_session, ready, provider,
                                                           verified_strategy):
        for n in range(1, 31):
            make_lead(db_session, verified_strategy, n)
        http = provider("vapi", httpx.ConnectError("down"))
        limit = auto_dialler.BREAKER_FAILURES
        first = of(run(db_session), ready)
        assert first["quota"] > limit and first["failed"] == limit
        assert first["blocked"] == "circuit_open" and len(http.posts) == limit
        # The next sweeps do not ask at all while the circuit is open ...
        second = of(run(db_session, now=NOW + timedelta(minutes=30)), ready)
        assert second["blocked"] == "circuit_open" and len(http.posts) == limit
        # ... then ONE probe after the cool-down, not another full round.
        probe_at = NOW + auto_dialler.BREAKER_COOLDOWN + timedelta(minutes=30)
        probe = of(run(db_session, now=probe_at), ready)
        assert probe["failed"] == 1 and len(http.posts) == limit + 1
        # No lead was used up: every claim is back with its attempt.
        db_session.expire_all()
        claims = db_session.query(m.AutoDialClaim).all()
        assert {(c.status, c.attempts) for c in claims} == {(auto_dialler.RELEASED, 0)}
        # The provider is back: the same leads are dialled.
        http.answer = OK
        healthy = of(run(db_session, now=probe_at + auto_dialler.BREAKER_COOLDOWN), ready)
        assert healthy["dialled"] == healthy["quota"] > 1

    def test_a_dial_that_connects_closes_the_circuit(self, db_session, ready, provider,
                                                     verified_strategy):
        for n in range(1, 9):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 56)     # 2 a sweep
        http = provider("vapi", httpx.ConnectError("down"))
        run(db_session)                                                    # two failures
        http.answer = OK
        connected = of(run(db_session, now=NOW + timedelta(minutes=30)), ready)
        assert connected["dialled"] == connected["quota"] >= 2
        http.answer = httpx.ConnectError("down")
        # Had the two earlier failures still counted, ONE more would open it.
        again = of(run(db_session, now=NOW + timedelta(minutes=60)), ready)
        assert again["failed"] >= 2

    def test_another_accounts_outage_does_not_open_this_circuit(self, db_session, ready, voice,
                                                                verified_strategy):
        make_lead(db_session, verified_strategy)
        other, other_strategy = other_account(db_session)
        for n in range(11, 11 + auto_dialler.BREAKER_FAILURES):
            lead = make_lead(db_session, other_strategy, n)
            db_session.add(m.AutoDialClaim(owner_id=other.id, lead_id=lead.id,
                                           status=auto_dialler.RELEASED, attempts=0,
                                           reason="not_placed", claimed_at=NOW, settled_at=NOW))
        db_session.commit()
        result = run(db_session)
        assert of(result, ready)["dialled"] == 1
        assert of(result, other)["blocked"] == "circuit_open"


# ---------------------------------------------------------------------------
# B2: calling hours are the LEAD's, never the deployment's
# ---------------------------------------------------------------------------


class TestTheLeadsOwnTimeZone:
    def test_a_lead_with_no_zone_of_its_own_is_refused(self, db_session, ready, voice,
                                                       verified_strategy):
        """No recorded zone and no location: `lead_timezone.resolve` falls
        back to the deployment default (UTC), where 09:30 is 03:30 in Texas."""
        from app.services import lead_timezone

        lead = make_lead(db_session, verified_strategy, zone=None)
        assert lead_timezone.resolve(lead, db_session)[1] == lead_timezone.SOURCE_DEFAULT
        early = NOW.replace(hour=9, minute=30)
        assert auto_dialler.lead_refusal(db_session, ready, lead, early) == "timezone_unknown"
        result = of(auto_dialler.sweep(db_session, now=early), ready)
        assert result["dialled"] == 0 and result["refused"] == {"timezone_unknown": 1}
        assert voice.calls == [] and db_session.query(m.AutoDialClaim).count() == 0

    @pytest.mark.parametrize("source", ["strategy_region", "account"])
    def test_a_zone_borrowed_from_the_strategy_or_the_account_is_refused(
            self, db_session, ready, voice, verified_strategy, monkeypatch, source):
        from app.services import lead_timezone

        lead = make_lead(db_session, verified_strategy, zone=None)
        monkeypatch.setattr(lead_timezone, "_fallback",
                            lambda session, strategy_id: ("Europe/London", source))
        assert auto_dialler.lead_refusal(db_session, ready, lead, NOW) == "timezone_unknown"

    def test_a_zone_from_the_leads_own_location_is_used(self, db_session, ready, voice,
                                                        verified_strategy):
        """Texas by the lead's own record: 10:00 UTC is 05:00 there, refused
        as outside the window; 15:00 UTC is 10:00, dialled."""
        from app.services import lead_timezone

        lead = make_lead(db_session, verified_strategy, zone=None, enrichment_json={
            "person": {"state": "Texas", "country": "United States"}})
        assert lead_timezone.resolve(lead, db_session)[1] == lead_timezone.SOURCE_LOCATION
        assert auto_dialler.lead_refusal(db_session, ready, lead, NOW) == "outside_window"
        afternoon = NOW.replace(hour=15)
        assert auto_dialler.lead_refusal(db_session, ready, lead, afternoon) is None

    def test_the_dry_run_counts_it(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy, 1, zone=None)
        make_lead(db_session, verified_strategy, 2)
        report = auto_dialler.report(db_session, now=NOW)
        account = next(a for a in report["accounts"] if a["owner_id"] == str(ready.id))
        assert account["strategies"][0]["refused"] == {"timezone_unknown": 1}
        assert account["strategies"][0]["eligible_now"] == 1


# ---------------------------------------------------------------------------
# M4: the scan cap applies to leads that could ever be dialled
# ---------------------------------------------------------------------------


class TestScanStarvation:
    def test_older_leads_without_consent_do_not_hide_a_newer_one(self, db_session, ready, voice,
                                                                 verified_strategy, monkeypatch):
        monkeypatch.setattr(auto_dialler, "SCAN_CAP", 5)
        for n in range(11, 16):                                  # older, no consent
            make_lead(db_session, verified_strategy, n, phone_consent_at=None,
                      phone_consent_source=None)
        newest = make_lead(db_session, verified_strategy, 1)
        assert of(run(db_session), ready)["dialled"] == 1
        assert db_session.query(m.AutoDialClaim).one().lead_id == newest.id

    def test_older_leads_already_called_do_not_hide_a_newer_one(self, db_session, ready, voice,
                                                                verified_strategy, monkeypatch):
        monkeypatch.setattr(auto_dialler, "SCAN_CAP", 5)
        for n in range(11, 16):
            lead = make_lead(db_session, verified_strategy, n)
            db_session.add(m.Call(lead_id=lead.id, strategy_id=verified_strategy.id,
                                  user_id=ready.id, provider="vapi", to_number="+15125550199",
                                  status="ended", duration_seconds=30,
                                  created_at=NOW - timedelta(days=40)))
        db_session.commit()
        newest = make_lead(db_session, verified_strategy, 1)
        assert of(run(db_session), ready)["dialled"] == 1
        assert db_session.query(m.AutoDialClaim).one().lead_id == newest.id

    def test_consent_is_not_filtered_when_the_operator_switched_the_requirement_off(
            self, db_session, ready, voice, verified_strategy):
        """The SQL filter follows `phone_require_consent`; `consent_ok` still
        decides at the gate."""
        make_lead(db_session, verified_strategy, phone_consent_at=None, phone_consent_source=None)
        system_settings.set(db_session, "phone_require_consent", False)
        assert of(run(db_session), ready)["dialled"] == 1

    def test_the_owner_filter_is_still_in_the_query(self, db_session, ready, verified_strategy):
        mine = make_lead(db_session, verified_strategy, 1)
        other, other_strategy = other_account(db_session)
        make_lead(db_session, other_strategy, 2)
        rows = db_session.execute(auto_dialler.candidates(ready.id)).scalars().all()
        assert [row.id for row in rows] == [mine.id]


# ---------------------------------------------------------------------------
# The three gates the first version left without a test
# ---------------------------------------------------------------------------


class TestGatesLeftUntested:
    def test_send_approval_declined(self, db_session, ready, voice, verified_strategy,
                                    monkeypatch):
        from app.services import daily_send_approval

        make_lead(db_session, verified_strategy)
        monkeypatch.setattr(daily_send_approval, "enabled", lambda db: True)
        daily_send_approval.decline(db_session, ready.id, actor_id=ready.id, now=NOW)
        assert blocked_by(db_session, run(db_session), ready) == "send_approval_declined"
        assert voice.calls == []

    def test_a_role_that_may_be_stale_is_not_called(self, db_session, ready, voice,
                                                    verified_strategy, monkeypatch):
        from app.services import champion_tracker

        lead = make_lead(db_session, verified_strategy)
        monkeypatch.setattr(champion_tracker, "enabled", lambda db: True)
        monkeypatch.setattr(champion_tracker, "staleness_hold",
                            lambda db, lead, now=None: "role not checked for 200 days")
        assert auto_dialler.lead_refusal(db_session, ready, lead, NOW) == "stale_role"
        assert of(run(db_session), ready)["dialled"] == 0 and voice.calls == []
        # Off (the default), the hold is not consulted.
        monkeypatch.setattr(champion_tracker, "enabled", lambda db: False)
        assert auto_dialler.lead_refusal(db_session, ready, lead, NOW) is None

    def test_outside_the_accounts_own_sending_window(self, db_session, ready, voice,
                                                     verified_strategy, monkeypatch):
        from app.services import send_time

        class Never:
            def contains(self, local):
                return False

        lead = make_lead(db_session, verified_strategy)
        monkeypatch.setattr(send_time, "enabled", lambda db: True)
        monkeypatch.setattr(send_time, "override_windows", lambda strategy: [Never()])
        assert auto_dialler.lead_refusal(db_session, ready, lead, NOW) == "outside_owner_window"
        assert of(run(db_session), ready)["dialled"] == 0 and voice.calls == []
        monkeypatch.setattr(send_time, "override_windows", lambda strategy: [])
        assert auto_dialler.lead_refusal(db_session, ready, lead, NOW) is None


# ---------------------------------------------------------------------------
# Every account gets its turn
# ---------------------------------------------------------------------------


class TestFairShare:
    def test_the_starting_account_rotates_with_the_sweep(self, db_session, ready, voice,
                                                         verified_strategy):
        make_lead(db_session, verified_strategy, 1)
        other, other_strategy = other_account(db_session)
        make_lead(db_session, other_strategy, 2)
        first = list(run(db_session)["results"])
        second = list(run(db_session, now=NOW + timedelta(minutes=30))["results"])
        assert sorted(first) == sorted(second) and first != second
        assert first == list(reversed(second))

    def test_one_account_cannot_use_all_of_a_sweeps_time(self, db_session, ready, voice,
                                                         verified_strategy):
        """Each account's share is the time left over the accounts left: the
        first account running to its share still leaves the second its own."""
        for n in range(1, 13):
            make_lead(db_session, verified_strategy, n)
        other, other_strategy = other_account(db_session)
        for n in range(21, 33):
            make_lead(db_session, other_strategy, n)
        clock = {"t": 0.0}

        def tick():
            clock["t"] += auto_dialler.SWEEP_SECONDS / 20      # 7.5 s a look
            return clock["t"]

        result = auto_dialler.sweep(db_session, now=NOW, clock=tick)
        rows = list(result["results"].values())
        assert rows[0]["stopped_early"] is True and rows[0]["dialled"] < rows[0]["quota"]
        assert rows[1]["dialled"] >= 5


# ---------------------------------------------------------------------------
# M5: a failure logs the exception's TYPE and ids, never its text
# ---------------------------------------------------------------------------

SECRETS = ("Test Person", "person1@example.com", "5125550101", "512 555", "Example Co",
           "secret script text")


def _logged(caplog, events) -> str:
    return caplog.text + repr(events)


class TestFailuresLogNoLeadData:
    def test_an_error_while_the_script_is_written(self, db_session, ready, voice,
                                                  verified_strategy, monkeypatch, caplog):
        """What a database error looks like: its text quotes the row."""
        make_lead(db_session, verified_strategy)

        def boom(*args, **kwargs):
            raise RuntimeError("INSERT INTO calls (to_number, script_json) VALUES "
                               "('+15125550101', 'secret script text for Test Person 1 "
                               "<person1@example.com> at Example Co 1')")

        monkeypatch.setattr(phone_calls, "prepare_call", boom)
        with caplog.at_level(logging.DEBUG), capture_logs() as events:
            result = of(run(db_session), ready)
        assert result["failed"] == 1
        text = _logged(caplog, events)
        for secret in SECRETS:
            assert secret not in text
        assert "RuntimeError" in text

    def test_an_error_from_the_provider(self, db_session, ready, provider, verified_strategy,
                                        caplog):
        make_lead(db_session, verified_strategy)
        provider("vapi", httpx.ReadTimeout(
            "timed out calling +15125550101 for Test Person 1 <person1@example.com>"))
        with caplog.at_level(logging.DEBUG), capture_logs() as events:
            assert of(run(db_session), ready)["unknown"] == 1
        text = _logged(caplog, events)
        for secret in SECRETS:
            assert secret not in text
        assert "ReadTimeout" in text

    def test_call_now_keeps_its_answer(self, db_session, ready, voice, verified_strategy,
                                       monkeypatch):
        """The button's response is unchanged: 502 and the same sentence."""
        from app.services import call_gate

        lead = make_lead(db_session, verified_strategy)

        def boom(*args, **kwargs):
            raise RuntimeError("anything")

        monkeypatch.setattr(phone_calls, "prepare_call", boom)
        with pytest.raises(call_gate.CallNotPlaced) as caught:
            call_gate.place(db_session, ready, lead, "Introduce the offer.")
        assert caught.value.status_code == 502
        assert caught.value.detail == ("the call could not be placed: "
                                       "the voice provider returned an error")


# ---------------------------------------------------------------------------
# Second review, N-B1: an automatic call uses ONE provider and never fails over
# ---------------------------------------------------------------------------


def two_providers(monkeypatch, vapi_fail=None, eleven_fail=None):
    from .test_auto_dialler import FakeVoice

    vapi, eleven = FakeVoice("vapi", fail=vapi_fail), FakeVoice("elevenlabs", fail=eleven_fail)
    monkeypatch.setattr("app.integrations.voice_providers.get_clients",
                        lambda db, user_id=None: (vapi, eleven))
    return vapi, eleven


class TestOneProviderForAnAutomaticCall:
    def test_a_5xx_from_vapi_never_reaches_the_second_provider(self, db_session, ready, voice,
                                                               verified_strategy, monkeypatch):
        """Vapi 502 = Vapi may have queued the call. Asking ElevenLabs next
        would ring the same number a second time."""
        make_lead(db_session, verified_strategy)
        vapi, eleven = two_providers(
            monkeypatch, vapi_fail=voice_providers.VoiceProviderError("bad gateway", status=502))
        result = of(run(db_session), ready)
        assert (result["dialled"], result["unknown"]) == (0, 1)
        assert len(vapi.calls) == 1 and eleven.calls == []
        assert claim_of(db_session).status == auto_dialler.UNKNOWN
        vapi.fail = None
        run(db_session, now=NOW + timedelta(minutes=30))
        run(db_session, now=NOW + timedelta(hours=4))
        assert len(vapi.calls) == 1 and eleven.calls == []

    def test_no_later_error_turns_unknown_into_nothing_sent(self, db_session, ready, voice,
                                                            verified_strategy, monkeypatch):
        """The second review's N2: Vapi 502, then ElevenLabs unreachable.
        The last exception said "nothing sent"; the first said "may ring"."""
        make_lead(db_session, verified_strategy)
        vapi, eleven = two_providers(
            monkeypatch, vapi_fail=voice_providers.VoiceProviderError("bad gateway", status=502),
            eleven_fail=httpx.ConnectError("unreachable"))
        run(db_session)
        assert claim_of(db_session).status == auto_dialler.UNKNOWN
        run(db_session, now=NOW + timedelta(minutes=30))
        assert len(vapi.calls) == 1 and eleven.calls == []

    def test_a_failure_is_never_classed_milder_than_what_the_channel_saw(self, db_session,
                                                                         ready):
        """`_automatic_failure` is handed the channel's worst outcome: a
        refused connection AFTER a request that left is still unknown."""
        from app.services import call_gate

        failure = call_gate._automatic_failure(
            db_session, httpx.ConnectError("unreachable"), True, None, ready.id, ready.id, NOW,
            call_gate.UNKNOWN)
        assert failure.outcome == call_gate.UNKNOWN and failure.code == "outcome_unknown"
        alone = call_gate._automatic_failure(
            db_session, httpx.ConnectError("unreachable"), True, None, ready.id, ready.id, NOW)
        assert alone.outcome == call_gate.NOTHING_SENT

    def test_the_channel_keeps_the_worst_outcome_it_saw(self, db_session, ready, voice,
                                                        verified_strategy, monkeypatch):
        """With failover (not the automatic path): the exception that leaves
        `send` is the LAST one; `worst_outcome` remembers the first."""
        from app.integrations import phone_channel
        from app.integrations.outreach_base import OutboundMessage

        lead = make_lead(db_session, verified_strategy)
        vapi, eleven = two_providers(
            monkeypatch, vapi_fail=voice_providers.VoiceProviderError("bad gateway", status=502),
            eleven_fail=httpx.ConnectError("unreachable"))
        monkeypatch.setattr(voice_providers, "require_overrides", lambda client, needed: None)
        channel = phone_channel.PhoneChannel(session=db_session, vapi=vapi, eleven=eleven)
        with pytest.raises(httpx.ConnectError):
            channel.send(OutboundMessage(message_id="m1", lead_id=str(lead.id),
                                         to_address="+442079460101", body="Hello", metadata={}))
        assert channel.worst_outcome == phone_channel.UNKNOWN

    def test_an_account_without_vapi_is_refused_and_nothing_is_asked(self, db_session, ready,
                                                                     voice, verified_strategy,
                                                                     monkeypatch):
        from .test_auto_dialler import FakeVoice

        make_lead(db_session, verified_strategy)
        eleven = FakeVoice("elevenlabs")
        monkeypatch.setattr("app.integrations.voice_providers.get_clients",
                            lambda db, user_id=None: (None, eleven))
        assert blocked_by(db_session, run(db_session), ready) == "no_capped_provider"
        assert eleven.calls == []
        report = auto_dialler.report(db_session, now=NOW)
        account = next(a for a in report["accounts"] if a["owner_id"] == str(ready.id))
        assert "no_capped_provider" in account["blockers"]

    def test_the_dial_function_itself_refuses_an_automatic_call_without_vapi(
            self, db_session, ready, voice, verified_strategy, monkeypatch):
        from app.services import call_gate

        from .test_auto_dialler import FakeVoice

        lead = make_lead(db_session, verified_strategy)
        eleven = FakeVoice("elevenlabs")
        monkeypatch.setattr("app.integrations.voice_providers.get_clients",
                            lambda db, user_id=None: (None, eleven))
        with pytest.raises(call_gate.CallRefused) as caught:
            call_gate.place(db_session, ready, lead, auto_dialler.DIAL_BRIEF, now=NOW,
                            automatic=True)
        assert caught.value.code == "no_capped_provider"
        assert eleven.calls == [] and phone_calls.calls_used_today(ready.id, NOW) == 0
        assert db_session.query(m.Call).count() == 0

    def test_call_now_still_fails_over(self, db_session, ready, voice, verified_strategy,
                                       monkeypatch):
        """Unchanged for the button (its double-ring risk is reported, not
        fixed): Vapi refuses, ElevenLabs places the call."""
        from app.services import call_gate

        lead = make_lead(db_session, verified_strategy)
        vapi, eleven = two_providers(
            monkeypatch, vapi_fail=voice_providers.VoiceProviderError("bad gateway", status=502))
        monkeypatch.setattr(voice_providers, "require_overrides", lambda client, needed: None)
        monkeypatch.setattr(voice_providers, "ElevenLabsClient", type(eleven))
        call = call_gate.place(db_session, ready, lead, "Introduce the offer.")
        assert (call.status, call.provider) == ("ringing", "elevenlabs")
        assert len(vapi.calls) == 1 and len(eleven.calls) == 1

    def test_call_now_still_works_on_elevenlabs_alone(self, db_session, ready, voice,
                                                      verified_strategy, monkeypatch):
        from app.services import call_gate

        from .test_auto_dialler import FakeVoice

        lead = make_lead(db_session, verified_strategy)
        eleven = FakeVoice("elevenlabs")
        monkeypatch.setattr("app.integrations.voice_providers.get_clients",
                            lambda db, user_id=None: (None, eleven))
        monkeypatch.setattr(voice_providers, "require_overrides", lambda client, needed: None)
        monkeypatch.setattr(voice_providers, "ElevenLabsClient", type(eleven))
        assert call_gate.place(db_session, ready, lead, "Introduce the offer.").status == "ringing"

    def test_the_elevenlabs_settings_lookup_never_runs_for_the_dialler(self, db_session, ready,
                                                                       provider,
                                                                       verified_strategy):
        make_lead(db_session, verified_strategy)
        http = provider("both", OK)
        assert of(run(db_session), ready)["dialled"] == 1
        assert http.gets == [] and len(http.posts) == 1
        assert "api.vapi.ai" in http.posts[0]

    def test_a_failed_settings_lookup_is_never_a_call_that_may_ring(self, db_session, ready,
                                                                    provider, verified_strategy):
        """The lookup is a GET made BEFORE the dial: its time-out rang
        nobody, whatever the transport error was."""
        from app.integrations import phone_channel
        from app.integrations.outreach_base import OutboundMessage

        lead = make_lead(db_session, verified_strategy)
        http = provider("elevenlabs", OK)
        http.get_error = httpx.ReadTimeout("slow settings page")
        _, eleven = voice_providers.get_clients(db_session, ready.id)
        result = phone_channel.PhoneChannel(session=db_session, vapi=None, eleven=eleven).send(
            OutboundMessage(message_id="m1", lead_id=str(lead.id), to_address="+442079460101",
                            body="Hello", metadata={}))
        assert result.ok is False and http.posts == []
        assert result.raw["outcome"] == phone_channel.NOTHING_SENT


# ---------------------------------------------------------------------------
# Second review, N-M1: what a call with no stored duration costs
# ---------------------------------------------------------------------------

RATE = 0.15
WORST = auto_dialler.MAX_CALL_MINUTES * RATE
ASSUMED = auto_dialler.ASSUMED_CALL_MINUTES * RATE


def call_row(db, strategy, user, *, status, when=NOW, seconds=None):
    call = m.Call(strategy_id=strategy.id, user_id=user.id, provider="vapi",
                  to_number="+442079460199", status=status, duration_seconds=seconds,
                  created_at=when)
    db.add(call)
    db.commit()
    return call


class TestACallWithNoStoredDuration:
    @pytest.mark.parametrize("status", ["queued", "ringing", "in_progress"])
    def test_a_call_the_provider_has_not_ended_is_held_at_the_limit(self, db_session, owner,
                                                                    verified_strategy, status):
        call_row(db_session, verified_strategy, owner, status=status)
        state = auto_dialler.budget_state(db_session, owner.id, NOW)
        assert state.month_spent == pytest.approx(WORST)
        assert state.held == pytest.approx(WORST) and state.settled == 0.0

    def test_a_call_the_provider_ended_without_a_duration_is_charged_the_assumed_minute(
            self, db_session, owner, verified_strategy):
        """A no-answer: `record_end_of_call` stores `ended` and no duration."""
        call = call_row(db_session, verified_strategy, owner, status="ringing")
        phone_calls.record_end_of_call(db_session, call, ended_reason="customer-did-not-answer",
                                       transcript=None, recording_url=None,
                                       duration_seconds=None)
        assert (call.status, call.duration_seconds) == ("ended", None)
        state = auto_dialler.budget_state(db_session, owner.id, NOW)
        assert state.month_spent == pytest.approx(ASSUMED)
        assert state.held == 0.0 and state.settled == pytest.approx(ASSUMED)

    def test_a_failed_call_costs_nothing(self, db_session, owner, verified_strategy):
        call_row(db_session, verified_strategy, owner, status="failed")
        assert auto_dialler.budget_state(db_session, owner.id, NOW).month_spent == 0.0

    def test_an_ended_call_with_a_duration_is_charged_what_it_ran(self, db_session, owner,
                                                                  verified_strategy):
        call_row(db_session, verified_strategy, owner, status="ended", seconds=300)
        state = auto_dialler.budget_state(db_session, owner.id, NOW)
        assert state.month_spent == pytest.approx(5 * RATE) and state.held == 0.0

    def test_no_answers_do_not_stop_the_month(self, db_session, ready, voice, verified_strategy):
        """The second review's N3: on $50, a call nobody answered left $2.25
        held for the rest of the month; 22 of them stopped the dialler."""
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 50.0)
        for n in range(1, 4):
            make_lead(db_session, verified_strategy, n)
        assert of(run(db_session), ready)["dialled"] == 1
        call = db_session.query(m.Call).one()
        phone_calls.record_end_of_call(db_session, call, ended_reason="customer-did-not-answer",
                                       transcript=None, recording_url=None,
                                       duration_seconds=None)
        assert of(run(db_session, now=NOW + timedelta(minutes=30)), ready)["dialled"] == 1
        state = auto_dialler.budget_state(db_session, ready.id, NOW + timedelta(minutes=30))
        assert state.settled == pytest.approx(ASSUMED) and state.held == pytest.approx(WORST)

    def test_an_unknown_outcome_keeps_its_hold_all_month(self, db_session, ready, provider,
                                                         verified_strategy):
        make_lead(db_session, verified_strategy)
        provider("vapi", FakeResponse(502))
        assert of(run(db_session), ready)["unknown"] == 1
        later = auto_dialler.budget_state(db_session, ready.id, NOW + timedelta(days=10))
        assert later.held == pytest.approx(WORST) and later.calls_unsettled == 1

    def test_the_dry_run_shows_held_and_settled_money_apart(self, db_session, ready, voice,
                                                            verified_strategy):
        call_row(db_session, verified_strategy, ready, status="ringing")
        call_row(db_session, verified_strategy, ready, status="ended", seconds=120)
        report = auto_dialler.report(db_session, now=NOW)
        account = next(a for a in report["accounts"] if a["owner_id"] == str(ready.id))
        assert account["month_spent_usd"] == pytest.approx(WORST + 2 * RATE)
        assert account["settled_spend_usd"] == pytest.approx(2 * RATE)
        assert account["held_for_unfinished_calls_usd"] == pytest.approx(WORST)


# ---------------------------------------------------------------------------
# Second review: the scan pages past leads that are refused
# ---------------------------------------------------------------------------


class TestScanPaging:
    def test_older_leads_with_no_time_zone_do_not_hide_a_newer_one(self, db_session, ready,
                                                                   voice, verified_strategy,
                                                                   monkeypatch):
        monkeypatch.setattr(auto_dialler, "SCAN_CAP", 5)
        for n in range(11, 16):                       # older, consented, no zone
            make_lead(db_session, verified_strategy, n, zone=None)
        newest = make_lead(db_session, verified_strategy, 1)
        result = of(run(db_session), ready)
        assert result["dialled"] == 1 and result["refused"] == {"timezone_unknown": 5}
        assert db_session.query(m.AutoDialClaim).one().lead_id == newest.id

    def test_a_block_of_do_not_call_leads_is_paged_past(self, db_session, ready, voice,
                                                        verified_strategy, monkeypatch):
        from app.services import do_not_call

        monkeypatch.setattr(auto_dialler, "SCAN_CAP", 2)
        for n in range(11, 16):
            lead = make_lead(db_session, verified_strategy, n)
            db_session.add(m.SuppressionEntry(phone=do_not_call.phone_forms(lead.phone)[0],
                                              reason=do_not_call.REASON))
        db_session.commit()
        make_lead(db_session, verified_strategy, 1)
        assert of(run(db_session), ready)["dialled"] == 1

    def test_the_scan_stops_at_a_named_number_of_pages(self, db_session, ready, voice,
                                                       verified_strategy, monkeypatch):
        monkeypatch.setattr(auto_dialler, "SCAN_CAP", 2)
        monkeypatch.setattr(auto_dialler, "MAX_SCAN_PAGES", 2)
        for n in range(11, 16):
            make_lead(db_session, verified_strategy, n, zone=None)
        make_lead(db_session, verified_strategy, 1)
        result = of(run(db_session), ready)
        assert result["dialled"] == 0 and result["refused"] == {"timezone_unknown": 4}
        assert result["scan_limit_reached"] is True

    def test_paging_stops_when_the_quota_is_filled(self, db_session, ready, voice,
                                                   verified_strategy, monkeypatch):
        monkeypatch.setattr(auto_dialler, "SCAN_CAP", 2)
        system_settings.set(db_session, "phone_daily_call_limit", 56)     # 2 a sweep at NOW
        for n in range(1, 9):
            make_lead(db_session, verified_strategy, n)
        result = of(run(db_session), ready)
        assert result["quota"] == 2 and result["dialled"] == 2 and len(voice.calls) == 2
        assert result["scan_limit_reached"] is False

    def test_every_page_is_one_accounts_own_leads(self, db_session, ready, voice,
                                                  verified_strategy, monkeypatch):
        monkeypatch.setattr(auto_dialler, "SCAN_CAP", 1)
        mine = {make_lead(db_session, verified_strategy, n, zone=None if n < 3 else "Europe/London").id
                for n in range(1, 5)}
        other, other_strategy = other_account(db_session)
        theirs = {make_lead(db_session, other_strategy, n).id for n in range(11, 15)}
        seen = []
        after = None
        for _ in range(10):
            page = db_session.execute(auto_dialler.candidates(ready.id, after=after)).scalars().all()
            if not page:
                break
            seen += [lead.id for lead in page]
            after = (page[-1].created_at, page[-1].id)
        assert set(seen) == mine and len(seen) == len(mine)
        result = run(db_session)
        db_session.expire_all()
        for claim in db_session.query(m.AutoDialClaim):
            assert (claim.lead_id in mine) == (claim.owner_id == ready.id)
            assert (claim.lead_id in theirs) == (claim.owner_id == other.id)
        assert of(result, ready)["dialled"] == 2 and of(result, other)["dialled"] == 4


# ---------------------------------------------------------------------------
# Second review, minor: the circuit reads one sweep's dials in the order made
# ---------------------------------------------------------------------------


class TestTheOrderOfOneSweepsDials:
    def test_each_dial_of_a_sweep_is_settled_at_its_own_instant(self, db_session, ready,
                                                                provider, verified_strategy):
        """Every claim of a sweep used to carry the sweep's one `now`, so
        "the newest three" was decided by a random id."""
        for n in range(1, 9):
            make_lead(db_session, verified_strategy, n)
        provider("vapi", [httpx.ConnectError("down"), httpx.ConnectError("down"), OK, OK, OK,
                          OK, OK, OK, OK, OK])
        result = of(run(db_session), ready)
        assert result["failed"] == 2 and result["dialled"] >= 1
        db_session.expire_all()
        stamps = [c.settled_at for c in db_session.query(m.AutoDialClaim)]
        assert len(set(stamps)) == len(stamps)
        # Two failures then dials that connected: the run is over.
        assert auto_dialler.failure_streak(db_session, ready.id)[0] == 0

    def test_failures_after_a_connected_dial_are_the_run(self, db_session, ready, provider,
                                                         verified_strategy):
        for n in range(1, 9):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 84)     # 3 a sweep at NOW
        provider("vapi", [OK, httpx.ConnectError("down"), httpx.ConnectError("down")])
        result = of(run(db_session), ready)
        assert (result["quota"], result["dialled"], result["failed"]) == (3, 1, 2)
        assert auto_dialler.failure_streak(db_session, ready.id)[0] == 2



# ---------------------------------------------------------------------------
# Third review: a SYSTEMATIC refusal (a wrong phone-number id, a request
# shape the provider rejects) must not retire the lead pool
# ---------------------------------------------------------------------------


def _statuses(db):
    db.expire_all()
    return sorted((c.status, c.attempts, c.reason) for c in db.query(m.AutoDialClaim))


def _final(db):
    return [row for row in _statuses(db)
            if row[0] in (auto_dialler.REFUSED, auto_dialler.UNKNOWN)]


class TestASystematicRefusal:
    @pytest.mark.parametrize("status", [400, 404, 422])
    def test_every_call_refused_opens_the_circuit_and_keeps_every_lead(
            self, db_session, ready, provider, verified_strategy, status):
        for n in range(1, 31):
            make_lead(db_session, verified_strategy, n)
        http = provider("vapi", FakeResponse(status))
        limit = auto_dialler.REFUSAL_STREAK
        first = of(run(db_session), ready)
        assert first["quota"] > limit
        assert (first["failed"], first["blocked"]) == (limit, "circuit_open")
        assert len(http.posts) == limit
        assert _statuses(db_session) == [
            (auto_dialler.RELEASED, 0, auto_dialler.PROVIDER_REFUSING)] * limit
        assert phone_calls.calls_used_today(ready.id, NOW) == 0
        for i in (1, 2, 3):                 # 90 minutes: inside the cool-down
            held = of(run(db_session, now=NOW + timedelta(minutes=30 * i)), ready)
            assert held["blocked"] == "circuit_open"
        assert len(http.posts) == limit
        # After the cool-down ONE probe; refused again, it is given back too.
        probe_at = NOW + auto_dialler.BREAKER_COOLDOWN + timedelta(minutes=30)
        probe = of(run(db_session, now=probe_at), ready)
        assert (probe["failed"], probe["blocked"]) == (1, "circuit_open")
        assert len(http.posts) == limit + 1
        assert of(run(db_session, now=probe_at + timedelta(minutes=30)),
                  ready)["blocked"] == "circuit_open"
        assert _final(db_session) == []
        # The configuration is fixed: the same leads are dialled.
        http.answer = OK
        healthy = of(run(db_session, now=probe_at + auto_dialler.BREAKER_COOLDOWN), ready)
        assert healthy["blocked"] is None and healthy["dialled"] == healthy["quota"] > 1
        assert _final(db_session) == []

    def test_many_sweeps_of_refusals_leave_no_lead_final(self, db_session, ready, provider,
                                                         verified_strategy):
        """The reviewer's run: 30 leads, status 400, ten sweeps."""
        for n in range(1, 31):
            make_lead(db_session, verified_strategy, n)
        http = provider("vapi", FakeResponse(400))
        for i in range(10):                                   # 4.5 hours: two probes
            run(db_session, now=NOW + timedelta(minutes=30 * i))
        assert len(http.posts) == auto_dialler.REFUSAL_STREAK + 2
        assert _final(db_session) == []

    def test_the_run_is_counted_across_sweeps(self, db_session, ready, provider,
                                              verified_strategy):
        for n in range(1, 13):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 56)     # 2 a sweep at NOW
        http = provider("vapi", FakeResponse(400))
        first = of(run(db_session), ready)
        assert (first["failed"], first["blocked"]) == (2, None)
        assert len(_final(db_session)) == 2                   # below the run: final
        system_settings.set(db_session, "phone_daily_call_limit", 273)
        second = of(run(db_session, now=NOW + timedelta(minutes=30)), ready)
        assert second["quota"] > 3
        assert (second["failed"], second["blocked"]) == (3, "circuit_open")
        assert len(http.posts) == auto_dialler.REFUSAL_STREAK
        assert _statuses(db_session) == [
            (auto_dialler.RELEASED, 0, auto_dialler.PROVIDER_REFUSING)] * 5

    def test_a_call_that_connects_ends_the_run(self, db_session, ready, provider,
                                               verified_strategy):
        """Four refusals, a call that connects, three more: the four were
        bad numbers and stay final; the run starts again from nothing."""
        for n in range(1, 13):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 224)    # 8 a sweep at NOW
        no = FakeResponse(400)
        provider("vapi", [no, no, no, no, OK, no, no, no])
        result = of(run(db_session), ready)
        assert (result["quota"], result["dialled"], result["failed"]) == (8, 1, 7)
        assert result["blocked"] is None
        assert len(_final(db_session)) == 7
        assert auto_dialler.refusal_streak(db_session, ready.id) == 3

    @pytest.mark.parametrize("success_is, streak", [("last", 0), ("first", 4)])
    def test_the_order_inside_a_sweep_decides_the_run(self, db_session, ready, provider,
                                                      verified_strategy, success_is, streak):
        """The same five outcomes in one sweep, one `now`: which came last
        is what counts, and it is not left to a random id."""
        for n in range(1, 13):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 140)    # 5 a sweep at NOW
        no = FakeResponse(400)
        provider("vapi", [no, no, no, no, OK] if success_is == "last" else [OK, no, no, no, no])
        result = of(run(db_session), ready)
        assert (result["quota"], result["dialled"], result["failed"]) == (5, 1, 4)
        assert result["blocked"] is None
        assert auto_dialler.refusal_streak(db_session, ready.id) == streak
        assert len(_final(db_session)) == 4

    def test_an_unknown_outcome_in_the_run_stays_final(self, db_session, ready, provider,
                                                       verified_strategy):
        """Only a definite "no" is given back. A call that may be ringing in
        the middle of the run keeps its own handling."""
        for n in range(1, 13):
            make_lead(db_session, verified_strategy, n)
        no = FakeResponse(400)
        provider("vapi", [no, no, httpx.ReadTimeout("late"), no, no, no, OK, OK, OK, OK])
        result = of(run(db_session), ready)
        assert result["blocked"] == "circuit_open" and result["unknown"] == 1
        rows = _statuses(db_session)
        assert rows.count((auto_dialler.RELEASED, 0, auto_dialler.PROVIDER_REFUSING)) == 5
        assert [r[0] for r in _final(db_session)] == [auto_dialler.UNKNOWN]

    def test_another_accounts_refusals_do_not_count(self, db_session, ready, provider,
                                                    verified_strategy):
        make_lead(db_session, verified_strategy)
        other, other_strategy = other_account(db_session)
        for n in range(11, 11 + auto_dialler.REFUSAL_STREAK - 1):
            lead = make_lead(db_session, other_strategy, n, phone=None)
            db_session.add(m.AutoDialClaim(
                owner_id=other.id, lead_id=lead.id, status=auto_dialler.REFUSED, attempts=1,
                reason="provider_refused", claimed_at=NOW - timedelta(hours=1),
                settled_at=NOW - timedelta(hours=1)))
        db_session.commit()
        provider("vapi", FakeResponse(400))
        result = of(run(db_session), ready)
        assert (result["failed"], result["blocked"]) == (1, None)
        assert auto_dialler.refusal_streak(db_session, ready.id) == 1
        assert auto_dialler.refusal_streak(db_session, other.id) == 4
        mine = [c for c in db_session.query(m.AutoDialClaim) if c.owner_id == ready.id]
        assert [(c.status, c.attempts) for c in mine] == [(auto_dialler.REFUSED, 1)]
        theirs = [c for c in db_session.query(m.AutoDialClaim) if c.owner_id == other.id]
        assert {c.status for c in theirs} == {auto_dialler.REFUSED}

    def test_the_dry_run_names_the_run_and_why_the_circuit_is_open(self, db_session, ready,
                                                                   provider, verified_strategy):
        for n in range(1, 31):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 56)     # 2 a sweep
        provider("vapi", FakeResponse(400))
        run(db_session)

        def account():
            report = auto_dialler.report(db_session, now=NOW + timedelta(minutes=45))
            return next(a for a in report["accounts"] if a["owner_id"] == str(ready.id))

        assert (account()["provider_refusals_in_a_row"], account()["circuit_open_because"]) \
            == (2, None)
        run(db_session, now=NOW + timedelta(minutes=30))
        system_settings.set(db_session, "phone_daily_call_limit", 273)
        run(db_session, now=NOW + timedelta(minutes=40))
        now = account()
        assert now["blocked"] == "circuit_open"
        assert now["provider_refusals_in_a_row"] == auto_dialler.REFUSAL_STREAK
        assert now["circuit_open_because"] == auto_dialler.PROVIDER_REFUSING

    def test_the_dry_run_names_the_other_causes(self, db_session, ready, provider,
                                                verified_strategy):
        for n in range(1, 9):
            make_lead(db_session, verified_strategy, n)
        provider("vapi", FakeResponse(429))
        run(db_session)
        report = auto_dialler.report(db_session, now=NOW + timedelta(minutes=30))
        account = next(a for a in report["accounts"] if a["owner_id"] == str(ready.id))
        assert account["circuit_open_because"] == auto_dialler.ACCOUNT_REJECTED
