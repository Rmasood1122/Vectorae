"""A number in the North American shape is not always a US number
(docs/features/daily-call-sheet.md, "Which phones are shown").

Found 2026-12-07: a lead with a Texas address and the number 416-555-0008
(416 is Toronto) was listed with its phone shown, because the gate looked at
the record's state and the number's shape only. Canada and seventeen
Caribbean countries share the +1 plan with the US.

Offline; numbers are made up (the 555-01xx line range, R-S5).
"""
from __future__ import annotations

import pytest

from app.config import settings
from app.services import call_sheet
from tests.test_call_sheet_delivery import DAY1
from tests.test_call_sheet_selection import make_lead

CLEARED = frozenset({"tx"})


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.mark.parametrize("phone", [
    "416-555-0108",          # Toronto
    "1 (604) 555-0108",      # Vancouver
    "+1 876 555 0108",       # Jamaica
    "809.555.0108",          # Dominican Republic
    "242-555-0108",          # Bahamas
    "441-555-0108",          # Bermuda
    "900-555-0108",          # premium rate: not a business line to call
    "600-555-0108",          # Canada, non-geographic
])
def test_a_plus_one_number_outside_the_us_stays_hidden(db_session, strategy, phone):
    lead = make_lead(db_session, strategy, phone=phone)

    assert call_sheet.is_us_number(phone) is False
    assert call_sheet.phone_for(lead, CLEARED) == (None, call_sheet.HIDDEN_NOT_US_NUMBER)
    (part,) = [p for p in call_sheet.score_of(lead, None).parts if p.name == "phone"]
    assert part.points == 0


@pytest.mark.parametrize("phone", [
    "512-555-0101",          # Texas
    "1-212-555-0101",        # New York
    "(787) 555-0101",        # Puerto Rico: a US territory
    "671-555-0101",          # Guam
    "800-555-0101",          # toll-free
])
def test_a_us_number_is_still_shown_for_a_cleared_state(db_session, strategy, phone):
    lead = make_lead(db_session, strategy, phone=phone)

    assert call_sheet.is_us_number(phone) is True
    assert call_sheet.phone_for(lead, CLEARED) == (phone, "")


def test_a_toronto_number_on_a_texas_record_is_not_printed(db_session, strategy, monkeypatch,
                                                           test_user):
    monkeypatch.setattr(settings, "call_sheet_enabled", True)
    monkeypatch.setattr(settings, "call_sheet_recipients", "caller1@example.com")
    monkeypatch.setattr(settings, "call_sheet_owner_email", test_user.email)
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "tx")
    monkeypatch.setattr(settings, "call_sheet_score_threshold", 0)
    make_lead(db_session, strategy, phone="416-555-0108")
    sent = []

    call_sheet.send_daily(db_session, DAY1, send=lambda **mail: sent.append(mail) or "sent")

    assert "416" not in sent[0]["text"] and "0108" not in sent[0]["text"]
    assert call_sheet.HIDDEN_NOT_US_NUMBER in sent[0]["text"]


def test_no_listed_code_is_malformed_or_listed_twice():
    codes = call_sheet.NOT_US_AREA_CODES
    assert all(len(code) == 3 and code.isdigit() and code[0] in "23456789" for code in codes)
    # US territories are the US for this purpose.
    assert not codes & {"340", "670", "671", "684", "787", "939"}
