"""The call sheet builder under bad input (docs/features/daily-call-sheet.md).

Each test here failed before its fix: a number that is not a US number shown
as one, a greeting by a word that is not a name, a person's own name asked
for as a company, and "1 new leads".

Offline, SQLite, no clock. Names and numbers are made up (R-S5).
"""
from __future__ import annotations

import pytest

from app.services import call_sheet
from tests.test_call_sheet_selection import make_lead

TX = frozenset({"tx"})


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


# -- F17 / E17: only a North American shape is shown --------------------------

@pytest.mark.parametrize("phone", [
    "1-512-555-014",              # ten digits only because of the leading 1
    "012-555-0142",               # an area code never starts with 0
    "112-555-0142",               # ... or with 1
    "512-155-0142",               # an exchange never starts with 1
    "000-000-0000",
    "11111111111",
    "５１２５５５０１４２",          # full-width digits
])
def test_a_number_that_is_not_north_american_stays_hidden(db_session, strategy, phone):
    lead = make_lead(db_session, strategy, phone=phone)
    assert call_sheet.phone_for(lead, TX) == (None, call_sheet.HIDDEN_NOT_US_NUMBER)


# -- E6: the greeting ---------------------------------------------------------

@pytest.mark.parametrize("name", [
    "Rivers, Dana", "Roe, Rick, Jr", "DANA RIVERS", "Dr. Dana Rivers", "N/a", "N/A",
    "None Listed", "Unknown", "J Smith", "D. Rivers", "Mr Rivers", "dana rivers", "4 Seasons",
])
def test_a_first_word_that_is_not_a_given_name_is_not_greeted(db_session, strategy, name):
    lead = make_lead(db_session, strategy, name=name)
    entry = call_sheet.build_entries(db_session, [lead], TX)[0]
    assert entry.script.spoken[0] == "Hello, my name is [your name]."
    assert ",," not in " ".join(entry.script.spoken)


@pytest.mark.parametrize("name, first", [
    ("Dana Rivers", "Dana"), ("Mary-Ann Vale", "Mary-Ann"), ("José Vale", "José"),
])
def test_a_given_name_is_still_greeted(db_session, strategy, name, first):
    lead = make_lead(db_session, strategy, name=name)
    entry = call_sheet.build_entries(db_session, [lead], TX)[0]
    assert entry.script.spoken[0] == f"Hello {first}, my name is [your name]."


# -- E8: a name copied into the company field ---------------------------------

@pytest.mark.parametrize("name, company", [
    ("Dana Rivers", "dana rivers"), ("Dana  Rivers", "Dana Rivers"), ("Dana Rivers", " DANA RIVERS "),
])
def test_a_company_that_is_the_persons_name_is_not_asked_for(db_session, strategy, name, company):
    lead = make_lead(db_session, strategy, name=name, company=company)
    spoken = call_sheet.build_entries(db_session, [lead], TX)[0].script.spoken
    assert not any("someone at" in line for line in spoken)


# -- F20 / E16: one lead is not "1 leads" -------------------------------------

def test_one_is_singular_everywhere():
    from tests.test_call_sheet_render import DAY, hand_entry

    subject, _, text = call_sheet.render([hand_entry()], run_date=DAY, threshold=77,
                                         near_misses=0, held_over=1)
    assert subject.endswith(": 1 new lead")
    assert "1 new lead with a call score of 77 or more." in text
    assert "1 more lead is waiting and will be listed tomorrow." in text
    _, _, empty = call_sheet.render([], run_date=DAY, threshold=77, near_misses=1)
    assert "1 lead scored from 67 to 76." in empty
    _, _, floor = call_sheet.render([hand_entry()], run_date=DAY, threshold=77,
                                    near_misses=0, held_over=3, held_over_is_floor=True)
    assert "At least 3 more leads are waiting and will be listed tomorrow." in floor


# -- E5: a blank or mistyped setting must not stop the API from starting --------

@pytest.mark.parametrize("name, value, field, expected", [
    ("CALL_SHEET_ENABLED", "", "call_sheet_enabled", False),
    ("CALL_SHEET_ENABLED", " ", "call_sheet_enabled", False),
    ("CALL_SHEET_ENABLED", "maybe", "call_sheet_enabled", False),
    ("CALL_SHEET_ENABLED", "TRUE ", "call_sheet_enabled", True),
    ("CALL_SHEET_ENABLED", "0", "call_sheet_enabled", False),
    ("CALL_SHEET_HOUR_LOCAL", "", "call_sheet_hour_local", 8),
    ("CALL_SHEET_HOUR_LOCAL", "abc", "call_sheet_hour_local", 8),
    ("CALL_SHEET_HOUR_LOCAL", "13.5", "call_sheet_hour_local", 8),
    ("CALL_SHEET_HOUR_LOCAL", " 9 ", "call_sheet_hour_local", 9),
    ("CALL_SHEET_TIMEZONE", "", "call_sheet_timezone", ""),
    ("CALL_SHEET_TIMEZONE", "Not/AZone", "call_sheet_timezone", "Not/AZone"),
    ("CALL_SHEET_SCORE_THRESHOLD", "", "call_sheet_score_threshold", 77),
    ("CALL_SHEET_SCORE_THRESHOLD", "high", "call_sheet_score_threshold", 77),
    ("CALL_SHEET_SCORE_THRESHOLD", "70", "call_sheet_score_threshold", 70),
])
def test_a_blank_or_mistyped_setting_falls_back_to_the_off_default(
        monkeypatch, name, value, field, expected):
    """render.yaml declares the names with no value. A blank one used to raise
    at import of app.config, on the API and the worker alike. A value that
    cannot be read never switches the feature on."""
    from app.config import Settings

    monkeypatch.setenv(name, value)
    assert getattr(Settings(_env_file=None), field) == expected
