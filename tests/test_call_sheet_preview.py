"""The call sheet preview: an administrator reads today's mail before it is
switched on (docs/features/daily-call-sheet.md, "Preview").

Offline: SQLite, the memory mail transport (the autouse `mailbox` fixture),
the route's one clock read is replaced (R-G6, M-69). Names, numbers and
addresses are made up (R-S5).
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone

import pytest
import structlog
from fastapi.routing import APIRoute
from sqlalchemy import func, select

from app.api import admin as admin_api
from app.config import settings
from app.db import models as m
from app.services import call_sheet
from tests.conftest import auth_headers
from tests.test_call_sheet_selection import make_lead, other_account_strategy

PATH = "/admin/call-sheet/preview"
DAY = date(2026, 12, 7)
#: 14:30 UTC on DAY is 9:30 a.m. in New York: the same local date.
NOW = datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)
CA_RAW = {"industry": "Air conditioning contractor", "city": "Fresno", "state": "ca",
          "country": "US"}


def digits(text: str) -> str:
    return re.sub(r"\D", "", text)


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.fixture()
def admin(db_session):
    user = m.User(email="admin@example.com", is_admin=True, email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def configured(monkeypatch, test_user):
    """An owner account is named and NOTHING else: the switch is off and no
    recipient is set, which is the state the preview exists for."""
    monkeypatch.setattr(settings, "call_sheet_enabled", False)
    monkeypatch.setattr(settings, "call_sheet_recipients", "")
    monkeypatch.setattr(settings, "call_sheet_owner_email", test_user.email)
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "")
    monkeypatch.setattr(settings, "call_sheet_score_threshold", 77)
    monkeypatch.setattr(settings, "call_sheet_timezone", "America/New_York")
    monkeypatch.setattr(admin_api, "_call_sheet_clock", lambda: NOW)
    return monkeypatch


def rows(db) -> tuple[int, int]:
    db.expire_all()
    return (db.execute(select(func.count()).select_from(m.CallSheetRun)).scalar_one(),
            db.execute(select(func.count()).select_from(m.CallSheetItem)).scalar_one())


def get(client, user):
    return client.get(PATH, headers=auth_headers(user))


# -- success path --------------------------------------------------------------

def test_an_admin_reads_the_sheet_and_nothing_is_sent_or_stored(
        client, db_session, strategy, admin, configured, mailbox):
    lead = make_lead(db_session, strategy)

    response = get(client, admin)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["run_date"] == DAY.isoformat()
    assert body["subject"] == "Vectorae call sheet 2026-12-07: 1 new lead"
    assert "Lead 1 of 1" in body["text"] and "Dana Rivers" in body["text"]
    assert "Call score: 86" in body["text"]
    assert body["leads_new"] == 1 and body["leads_resent"] == 0
    assert body["enabled"] is False and body["recipients"] == 0
    assert body["already_run"] is False
    assert mailbox == []
    assert rows(db_session) == (0, 0)
    assert not db_session.new and not db_session.dirty
    db_session.refresh(lead)
    assert lead.status == m.LeadStatus.VERIFIED


def test_the_preview_is_the_text_the_run_mails(
        client, db_session, strategy, admin, configured, mailbox):
    make_lead(db_session, strategy)
    make_lead(db_session, strategy, name="Lee Park", phone="559-555-0144", raw=CA_RAW)
    configured.setattr(settings, "call_sheet_states_cleared", "tx")

    preview = get(client, admin).json()

    configured.setattr(settings, "call_sheet_enabled", True)
    configured.setattr(settings, "call_sheet_recipients", "caller1@example.com")
    call_sheet.send_daily(db_session, DAY)
    assert len(mailbox) == 1
    assert (preview["subject"], preview["text"], preview["html"]) == (
        mailbox[0]["subject"], mailbox[0]["text"], mailbox[0]["html"])


def test_a_phone_is_shown_only_for_a_cleared_state(
        client, db_session, strategy, admin, configured):
    make_lead(db_session, strategy, phone="512-555-0101")
    make_lead(db_session, strategy, name="Lee Park", phone="559-555-0144", raw=CA_RAW)

    hidden = get(client, admin).json()
    assert hidden["phones_shown"] == 0 and hidden["phones_hidden"] == 2
    assert "5125550101" not in digits(hidden["text"] + hidden["html"])
    assert "5595550144" not in digits(hidden["text"] + hidden["html"])
    assert hidden["text"].count(call_sheet.HIDDEN_NOT_CLEARED) == 2

    configured.setattr(settings, "call_sheet_states_cleared", "tx")
    cleared = get(client, admin).json()
    assert cleared["phones_shown"] == 1 and cleared["phones_hidden"] == 1
    assert cleared["states_cleared"] == ["tx"]
    assert "Phone: 512-555-0101" in cleared["text"]
    assert "5595550144" not in digits(cleared["text"] + cleared["html"])


def test_only_the_configured_owners_leads_are_listed(
        client, db_session, strategy, admin, configured):
    make_lead(db_session, strategy)
    _other, theirs = other_account_strategy(db_session)
    make_lead(db_session, theirs, name="Robin Stone", phone="512-555-0177")

    body = get(client, admin).json()

    assert body["leads_new"] == 1
    assert "Robin Stone" not in body["text"] and "Dana Rivers" in body["text"]


def test_with_no_lead_over_the_bar_the_empty_sheet_is_returned(
        client, db_session, strategy, admin, configured):
    response = get(client, admin)

    assert response.status_code == 200
    assert response.json()["subject"] == "Vectorae call sheet 2026-12-07: no new leads"
    assert response.json()["leads_new"] == 0


def test_after_todays_run_it_says_so_and_lists_what_is_still_new(
        client, db_session, strategy, admin, configured, mailbox):
    make_lead(db_session, strategy)
    configured.setattr(settings, "call_sheet_enabled", True)
    configured.setattr(settings, "call_sheet_recipients", "caller1@example.com")
    call_sheet.send_daily(db_session, DAY)
    before, sent = rows(db_session), len(mailbox)

    body = get(client, admin).json()

    assert body["already_run"] is True and body["leads_new"] == 0
    assert body["enabled"] is True and body["recipients"] == 1
    assert rows(db_session) == before and len(mailbox) == sent


def test_the_date_is_the_local_date_of_the_call_sheet_time_zone(
        client, db_session, strategy, admin, configured):
    # 03:00 UTC on the 8th is still 10 p.m. on the 7th in New York.
    configured.setattr(admin_api, "_call_sheet_clock",
                       lambda: datetime(2026, 12, 8, 3, 0, tzinfo=timezone.utc))

    assert get(client, admin).json()["run_date"] == "2026-12-07"


# -- refusals ------------------------------------------------------------------

def test_a_signed_in_user_who_is_not_an_admin_is_refused(
        client, db_session, strategy, test_user, configured):
    make_lead(db_session, strategy)

    response = get(client, test_user)

    assert response.status_code == 403
    assert "Dana Rivers" not in response.text


def test_without_a_session_it_is_refused(client, configured):
    client.headers.pop("Authorization", None)

    assert client.get(PATH).status_code in (401, 403)


@pytest.mark.parametrize("owner", ["", "nobody@example.com"])
def test_without_a_known_owner_it_answers_409(
        client, db_session, strategy, admin, configured, owner):
    make_lead(db_session, strategy)
    configured.setattr(settings, "call_sheet_owner_email", owner)

    response = get(client, admin)

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["error"] == "call_sheet_not_configured"
    assert "CALL_SHEET_OWNER_EMAIL" in detail["message"]
    # the configured address is not echoed back
    assert "nobody@example.com" not in response.text
    assert rows(db_session) == (0, 0)


def test_a_suspended_owner_answers_409(client, db_session, strategy, admin, test_user,
                                       configured):
    make_lead(db_session, strategy)
    test_user.is_suspended = True
    db_session.commit()

    response = get(client, admin)

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "call_sheet_not_configured"
    assert "Dana Rivers" not in response.text


def test_it_is_rate_limited_inside_the_handler(client, db_session, strategy, admin,
                                               configured):
    calls = []
    configured.setattr(admin_api, "enforce_rate_limit",
                       lambda *args, **kwargs: calls.append(args))

    assert get(client, admin).status_code == 200
    assert calls == [(f"user:{admin.id}", "admin_call_sheet_preview", "RATE_LIMIT_AUTH",
                      admin_api.AUTH_WINDOW_SECONDS)]
    # a refused caller never reaches the limiter
    calls.clear()
    assert client.get(PATH, headers=auth_headers(
        db_session.execute(select(m.User).where(m.User.is_admin.is_(False))).scalars().first()
    )).status_code == 403
    assert calls == []


def test_the_literal_path_is_its_own_route(client):
    """M-58: the path must resolve to this handler, not to a `{param}` route
    declared before it."""
    from app.main import app

    matches = [route for route in app.routes if isinstance(route, APIRoute)
               and "GET" in route.methods and route.path_regex.match(PATH)]
    assert [route.path for route in matches] == [PATH]
    assert matches[0].endpoint is admin_api.call_sheet_preview


# -- nothing about a lead in the logs -----------------------------------------

def test_no_lead_data_reaches_the_logs(client, db_session, strategy, admin, configured,
                                       caplog):
    make_lead(db_session, strategy, email="dana@example.com")
    configured.setattr(settings, "call_sheet_states_cleared", "tx")

    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        assert get(client, admin).status_code == 200

    logged = " ".join(record.getMessage() for record in caplog.records) + " " + repr(events)
    assert any(event.get("event") == "admin.call_sheet_previewed" for event in events)
    for secret in ("Dana", "Rivers", "Northside", "dana@example.com", "test@leadpilot.dev"):
        assert secret not in logged
    assert "5125550101" not in digits(logged)
