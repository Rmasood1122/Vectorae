"""An opt-out must work from a damaged link, twice at once, and on a bad day.

Spec: docs/features/unsubscribe-confirmation.md, "Links that arrive damaged",
"Two opt-outs at once" and "When the database does not answer".
"""

from __future__ import annotations

import logging

import pytest
import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.api import unsubscribe as route
from app.db import models as m
from app.services import consent, system_settings
from app.services import sequence_engine as engine
from app.services import unsubscribe_events as events
from app.workers import lead_tasks

ONE_CLICK = {"List-Unsubscribe": "One-Click"}


@pytest.fixture()
def lead(verified_leads):
    return verified_leads[0]


@pytest.fixture()
def web(client, db_session):
    system_settings.set(db_session, "unsubscribe_confirm_page_enabled", False)
    db_session.commit()
    return client


def _token(lead) -> str:
    return engine.make_unsubscribe_token(lead.id, lead.email)


def _suppressed(db, email) -> int:
    return db.execute(select(func.count(m.SuppressionEntry.id)).where(
        m.SuppressionEntry.email == email)).scalar_one()


def _opt_out_outcomes(db, lead) -> int:
    return db.execute(select(func.count(m.Outcome.id)).where(
        m.Outcome.lead_id == lead.id,
        m.Outcome.event == m.OutcomeEvent.UNSUBSCRIBED)).scalar_one()


# --------------------------------------------------------------------------
# A link that was damaged on the way (finding 26)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("damage", [
    lambda t: t + ".", lambda t: t + ",", lambda t: t + ")", lambda t: t + "%3E",
    lambda t: t + "%22", lambda t: t + "'", lambda t: t + ").",
    lambda t: t.replace("=", "=3D"),
    lambda t: t[:60] + "=%0A" + t[60:],
    lambda t: t[:60] + "=%0D%0A" + t[60:],
    lambda t: t[:60] + "=%0A" + t[60:].replace("=", "=3D") + ".",
])
def test_a_link_with_mail_program_damage_still_unsubscribes(web, db_session, lead, damage):
    r = web.get(f"/unsubscribe/{damage(_token(lead))}")
    assert r.status_code == 200 and "unsubscribed" in r.text
    assert _suppressed(db_session, lead.email) == 1


@pytest.mark.parametrize("method,path", [("post", ""), ("head", "")])
def test_every_way_in_repairs_the_link(web, db_session, lead, method, path):
    token = _token(lead).replace("=", "=3D") + "."
    kwargs = {"data": ONE_CLICK} if method == "post" else {}
    assert getattr(web, method)(f"/unsubscribe/{token}{path}", **kwargs).status_code == 200


def test_a_repaired_link_names_the_email_it_came_in(web, db_session, enrolled, lead):
    token = _token(lead)
    message = db_session.execute(select(m.Message).where(
        m.Message.lead_id == lead.id)).scalars().first()
    message.unsubscribe_token = token
    db_session.commit()
    web.get(f"/unsubscribe/{token}.")
    row = db_session.execute(select(m.UnsubscribeEvent)).scalar_one()
    assert row.message_id == message.id


@pytest.mark.parametrize("bad", [lambda t: t[:-20], lambda t: t.swapcase(), lambda t: "nope",
                                 lambda t: "." * 40])
def test_what_cannot_be_repaired_offers_the_reply_and_changes_nothing(web, db_session, lead, bad):
    r = web.get(f"/unsubscribe/{bad(_token(lead))}")
    assert r.status_code == 400
    assert 'reply with "unsubscribe"' in " ".join(r.text.split())
    assert _suppressed(db_session, lead.email) == 0


# --------------------------------------------------------------------------
# HEAD (finding 28)
# --------------------------------------------------------------------------


#: Every public way to hand us a token, with what each answers to a bad one.
WAYS_IN = {
    "open": lambda web, token: web.get(f"/unsubscribe/{token}"),
    "head": lambda web, token: web.head(f"/unsubscribe/{token}"),
    "one click": lambda web, token: web.post(f"/unsubscribe/{token}", data=ONE_CLICK),
    "button": lambda web, token: web.post(f"/unsubscribe/{token}/confirm", json={"how": "click"}),
    "plain form": lambda web, token: web.post(f"/unsubscribe/{token}/confirm",
                                              data={"challenge": "x"}),
    "check": lambda web, token: web.get(f"/unsubscribe-check/{token}"),
}


@pytest.mark.parametrize("way", WAYS_IN.values(), ids=WAYS_IN)
@pytest.mark.parametrize("long", ["!" * 16_000 + "a", "a" * 1001, "real link"],
                         ids=["marks", "letters", "real link and marks"])
def test_a_link_longer_than_any_of_ours_is_refused_unread(web, db_session, lead, monkeypatch,
                                                          way, long):
    """Review of release 2B, item 1: "!" 16,000 times and an "a" held the whole
    API for two seconds, with no sign-in. Nothing may read it at all."""
    read = []
    real = engine.parse_unsubscribe_payload
    monkeypatch.setattr(engine, "parse_unsubscribe_payload",
                        lambda token: read.append(token) or real(token))
    token = _token(lead) + "." * 1000 if long == "real link" else long
    r = way(web, token)
    assert r.status_code == 400 and read == []
    said = r.text.lower()
    assert "you're unsubscribed" not in said and '"ok":true' not in said
    assert '"unsubscribed":true' not in said
    if way in (WAYS_IN["open"], WAYS_IN["one click"], WAYS_IN["plain form"]):
        assert "this unsubscribe link is not valid" in said and "reply" in said
    assert _suppressed(db_session, lead.email) == 0


def test_the_longest_address_we_can_store_makes_a_link_that_is_read(web, db_session, lead):
    """leads.email holds 320 characters. Its link, damaged on the way, still opens."""
    lead.email = "a" * 64 + "@" + "b" * 243 + ".example.com"
    db_session.commit()
    assert len(lead.email) == m.Lead.__table__.c.email.type.length
    token = _token(lead)
    damaged = "=%0D%0A".join(token[i:i + 70] for i in range(0, len(token), 70)) + ")."
    assert web.get(f"/unsubscribe/{damaged}").status_code == 200
    assert _suppressed(db_session, lead.email) == 1


def test_no_pattern_on_a_link_looks_for_the_end_from_every_start():
    """`[^x]+$` is tried from each character and reads to the end each time."""
    import re

    patterns = {name: value.pattern for name, value in vars(route).items()
                if isinstance(value, re.Pattern)}
    assert patterns and not {n: p for n, p in patterns.items() if re.search(r"[+*]\)*\$$", p)}


@pytest.mark.parametrize("body,yes", [
    ("List-Unsubscribe=One-Click", True),
    ("list%2Dunsubscribe=one-click&x=1", True),
    ('--b\r\nContent-Disposition: form-data; name="List-Unsubscribe"\r\n\r\nOne-Click\r\n--b--',
     True),
    ("--b\nContent-Disposition: form-data; name=List-Unsubscribe\nContent-Type: text/plain\n\n"
     "\n  One-Click\n--b--", True),
    ('--b\r\nname="List-Unsubscribe"\r\n\r\nno\r\n--b\r\n'
     'name="List-Unsubscribe"\r\n\r\nOne-Click', True),
    ('--b\r\nname="List-Unsubscribe"\r\nOne-Click\r\n--b--', False),
    ('--b\r\nname="other"\r\n\r\nOne-Click\r\n--b--', False),
    ("name=list-unsubscribe\r\n" * 700, False), ("", False),
])
def test_what_counts_as_a_mail_app_s_one_click(body, yes):
    assert route._is_one_click(body.encode()) is yes


def test_a_one_click_body_is_read_line_by_line_once(monkeypatch):
    """The same review: headers repeated 700 times were read 700 x 700 times."""
    seen = []
    real = route._names_the_field
    monkeypatch.setattr(route, "_names_the_field", lambda line: seen.append(line) or real(line))
    assert not route._is_one_click(b"name=list-unsubscribe\r\n" * 700)
    assert len(seen) <= 701


def test_head_answers_200_and_unsubscribes_nobody_with_the_page_off(web, db_session, lead):
    r = web.head(f"/unsubscribe/{_token(lead)}")
    assert r.status_code == 200 and r.content == b""
    assert _suppressed(db_session, lead.email) == 0
    assert db_session.execute(select(m.UnsubscribeEvent)).first() is None
    assert web.head("/unsubscribe/nope").status_code == 400


# --------------------------------------------------------------------------
# The database does not answer (finding 27)
# --------------------------------------------------------------------------


def _failing(times: int, real):
    calls = {"n": 0}

    def _run(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= times:
            raise OperationalError("SELECT 1", {}, Exception("SSL connection closed"))
        return real(*args, **kwargs)
    return _run, calls


@pytest.mark.parametrize("send", [
    lambda web, token: web.get(f"/unsubscribe/{token}"),
    lambda web, token: web.post(f"/unsubscribe/{token}", data=ONE_CLICK)])
def test_one_lost_connection_is_tried_again(web, db_session, lead, monkeypatch, send):
    run, calls = _failing(1, engine.unsubscribe_lead)
    monkeypatch.setattr(engine, "unsubscribe_lead", run)
    assert send(web, _token(lead)).status_code == 200
    assert calls["n"] == 2 and _suppressed(db_session, lead.email) == 1


@pytest.mark.parametrize("send", [
    lambda web, token: web.get(f"/unsubscribe/{token}"),
    lambda web, token: web.post(f"/unsubscribe/{token}", data=ONE_CLICK)])
def test_a_database_that_stays_away_is_a_page_that_says_so(web, db_session, lead, monkeypatch,
                                                           send):
    run, calls = _failing(99, engine.unsubscribe_lead)
    monkeypatch.setattr(engine, "unsubscribe_lead", run)
    r = send(web, _token(lead))
    assert r.status_code == 503 and int(r.headers["retry-after"]) > 0
    assert "text/html" in r.headers["content-type"]
    text = " ".join(r.text.split())
    assert "not been unsubscribed yet" in text and 'reply with "unsubscribe"' in text
    assert calls["n"] == 2                       # retried once, not for ever


def test_the_page_script_gets_an_answer_it_can_show(web, db_session, lead, monkeypatch):
    monkeypatch.setattr(route, "_answer_confirm",
                        _failing(99, None)[0], raising=False)
    r = web.post(f"/unsubscribe/{_token(lead)}/confirm", json={"how": "click"})
    assert r.status_code == 503
    assert r.json()["unsubscribed"] is False and "try again" in r.json()["message"]


def test_a_database_error_does_not_print_the_token_or_the_profile(web, db_session, lead,
                                                                 monkeypatch, caplog):
    """PostgreSQL's own DETAIL line quotes the value; the log must not."""
    token = _token(lead)

    def boom(*args, **kwargs):
        raise OperationalError(
            f"INSERT ... {token}", {"token": token},
            Exception("DETAIL:  Key (profile)=(synthetic-profile-41) already exists. " + token))

    monkeypatch.setattr(engine, "unsubscribe_lead", boom)
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events_seen:
        assert web.get(f"/unsubscribe/{token}").status_code == 503
    said = caplog.text + repr(events_seen)
    assert token not in said and "synthetic-profile-41" not in said
    assert "OperationalError" in said             # still says what kind of failure


@pytest.mark.parametrize("text,gone,kept", [
    ("DETAIL:  Key (profile)=(synthetic-profile-41) already exists.", "synthetic-profile-41",
     "(profile)"),
    ("Key (user_id, name)=(7f, Pat (Ops) Doe) is not present", "Doe", "(user_id, name)"),
    ("GET /unsubscribe/gAAAAABsyntheticTokenValue1234567890abcdefghij== failed",
     "syntheticTokenValue", "/unsubscribe/"),
    ("Failing row contains (41, synthetic-profile-41, null).", "synthetic-profile-41",
     "Failing row contains"),
])
def test_log_lines_lose_the_values_a_database_error_quotes(caplog, text, gone, kept):
    with caplog.at_level(logging.INFO):
        logging.getLogger("app.redaction.probe").error("it broke: %s", Exception(text))
        logging.getLogger("app.redaction.probe").error(text)
    assert gone not in caplog.text and caplog.text.count(kept) == 2


# --------------------------------------------------------------------------
# Two opt-outs for one person at once
# --------------------------------------------------------------------------


def _blind(monkeypatch):
    """What the loser of a race sees: the winner's row is not there yet when it
    looks, and is there when it writes."""
    monkeypatch.setattr(lead_tasks, "is_suppressed", lambda *a, **k: False)


def test_the_second_of_two_simultaneous_opt_outs_is_not_an_error(web, db_session, lead,
                                                                 monkeypatch):
    lead.linkedin_url = "https://www.linkedin.com/in/synthetic-person"
    lead.phone = "+13125550141"
    db_session.commit()
    assert web.post(f"/unsubscribe/{_token(lead)}", data=ONE_CLICK).status_code == 200
    _blind(monkeypatch)
    assert web.post(f"/unsubscribe/{_token(lead)}", data=ONE_CLICK).status_code == 200
    assert _suppressed(db_session, lead.email) == 1
    assert db_session.execute(select(func.count(m.LinkedInSuppression.id))).scalar_one() == 1


def test_the_loser_reports_already_and_writes_no_second_ledger_row(db_session, lead, monkeypatch):
    consent.suppress_everywhere(db_session, lead, source="link", reason="unsubscribed_link")
    _blind(monkeypatch)
    again = consent.suppress_everywhere(db_session, lead, source="link",
                                        reason="unsubscribed_link")
    assert again["applied"][consent.EMAIL] == "already"
    assert db_session.execute(select(func.count(m.ConsentEvent.id)).where(
        m.ConsentEvent.kind == consent.SUPPRESSED,
        m.ConsentEvent.channel == consent.EMAIL)).scalar_one() == 1


def test_an_address_whose_lead_is_gone_survives_the_same_race(db_session, monkeypatch):
    address = "gone.person@example.com"
    assert route._suppress_address(db_session, address) is True
    _blind(monkeypatch)
    assert route._suppress_address(db_session, address) is False
    assert _suppressed(db_session, address) == 1


# --------------------------------------------------------------------------
# One person, one opt-out
# --------------------------------------------------------------------------


def test_a_second_click_is_not_a_second_opt_out(web, db_session, enrolled, lead):
    for _ in range(3):
        assert web.get(f"/unsubscribe/{_token(lead)}").status_code == 200
        assert web.post(f"/unsubscribe/{_token(lead)}", data=ONE_CLICK).status_code == 200
    assert _opt_out_outcomes(db_session, lead) == 1


def test_a_second_click_still_stops_a_sequence_started_since(web, db_session, enrolled, lead):
    web.get(f"/unsubscribe/{_token(lead)}")
    enrollment = db_session.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.lead_id == lead.id)).scalars().first()
    enrollment.status = m.EnrollmentStatus.ACTIVE
    db_session.commit()
    web.get(f"/unsubscribe/{_token(lead)}")
    db_session.refresh(enrollment)
    assert enrollment.status is m.EnrollmentStatus.STOPPED


def test_reports_count_people_not_clicks(client, db_session, enrolled, lead):
    """Rows written before the fix: one person, three clicks."""
    for _ in range(3):
        db_session.add(m.Outcome(lead_id=lead.id, event=m.OutcomeEvent.UNSUBSCRIBED,
                                 channel="email", meta_json={"source": "link"}))
    db_session.commit()
    overview = client.get("/analytics/overview", params={"days": 7}).json()
    assert overview["totals"]["unsubscribed"] == 1
    campaign = client.get(f"/strategies/{lead.strategy_id}/campaign").json()
    assert campaign["unsubscribed"] == 1


# --------------------------------------------------------------------------
# The form shown without JavaScript
# --------------------------------------------------------------------------


def test_the_plain_form_is_honoured_and_recorded_as_unverified(client, db_session, lead,
                                                               monkeypatch):
    from app.services import unsubscribe_page as page

    system_settings.set(db_session, "unsubscribe_confirm_page_enabled", True)
    db_session.commit()
    token = _token(lead)
    challenge = page.make_challenge(token)
    real = page._now_ms
    monkeypatch.setattr(page, "_now_ms", lambda: real() + 4_000)
    r = client.post(f"/unsubscribe/{token}/confirm", data={"challenge": challenge})
    assert r.status_code == 200 and _suppressed(db_session, lead.email) == 1
    row = db_session.execute(select(m.UnsubscribeEvent)).scalar_one()
    assert (row.verdict, row.method) == (events.UNVERIFIED, events.PAGE)
    assert "no_script" in row.reasons_json
