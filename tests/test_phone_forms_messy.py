"""A do-not-call request must land on the NUMBER, however the lead stores it
(docs/features/do-not-call.md, "Messy values").

Found 2026-12-07: `512-555-0142 Ext: 12` was listed as +512555014212, so the
press answered "recorded", the real number was not on the list, and a second
lead holding the same number written cleanly stayed on the call sheet with
its phone shown. The reverse also held: a clean press left the messy twin on
the sheet. Offline, SQLite; 555-01xx numbers only (R-S5).
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import call_sheet
from app.services.do_not_call import phone_forms
from tests.conftest import auth_headers
from tests.test_call_sheet_selection import make_lead

US = ["+5125550142", "+15125550142"]
MESSY_ONE_NUMBER = [
    "512-555-0142 Ext: 12", "512-555-0142 extn 12", "512-555-0142 p12", "512-555-0142,,12",
    "512-555-0142 ; 12", "512-555-0142 or 0199", "512-555-0142 (office 2)",
    "+1 (512) 555-0142 opt 2", "001 512 555 0142", "011 1 512 555 0142",
    "５１２-５５５-０１４２", "tel:+15125550142", "512.555.0142 x12", "512-555-0142 (office)",
]
MESSY_TWO_NUMBERS = [
    "512 555 0142 512 555 0199", "o: 512-555-0142 c: 512-555-0199",
    "512-555-0142 / 512-555-0199",
]


@pytest.mark.parametrize("value", MESSY_ONE_NUMBER)
def test_a_messy_value_gives_the_number_and_nothing_else(value):
    assert sorted(phone_forms(value)) == sorted(US)


@pytest.mark.parametrize("value", MESSY_TWO_NUMBERS)
def test_two_numbers_in_one_value_are_both_listed(value):
    assert sorted(phone_forms(value)) == sorted([*US, "+5125550199", "+15125550199"])


def test_what_held_before_still_holds():
    assert phone_forms("512-555-0142") == US
    assert phone_forms("+1 (512) 555-0142") == ["+15125550142", "+5125550142"]
    assert phone_forms("+44 20 7946 0958") == ["+442079460958"]
    assert phone_forms("+44 20 7946 0958 (office)") == ["+442079460958"]
    assert phone_forms("+49 301 234 5678 mobil") == ["+493012345678"], \
        "a number written with another country's code is never read as a US one"
    assert phone_forms("512/555-0142") == US
    for junk in (None, "", "N/A", "call office", "12345", "5" * 50):
        assert phone_forms(junk) == []


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.mark.parametrize("messy", ["512-555-0142 Ext: 12", "512-555-0142 or 0199",
                                   "512-555-0142 (office 2)", "512 555 0142 512 555 0199"])
def test_a_press_on_a_messy_number_takes_the_clean_twin_off_the_sheet(
        client, db_session, strategy, test_user, messy):
    pressed = make_lead(db_session, strategy, name="Messy Person", phone=messy)
    twin = make_lead(db_session, strategy, name="Clean Person", phone="512-555-0142")

    r = client.post(f"/leads/{pressed.id}/do-not-call", headers=auth_headers(test_user))

    assert r.status_code == 200, r.text
    db_session.expire_all()
    listed = set(db_session.execute(select(m.SuppressionEntry.phone)).scalars())
    assert set(US) <= listed
    assert all(len(form) <= 12 for form in listed), f"a junk number was listed: {listed}"
    assert twin.id not in {lead.id for lead in call_sheet.select_leads(db_session, test_user.id, 0)}


def test_a_press_on_the_clean_number_takes_every_messy_twin_off_the_sheet(
        client, db_session, strategy, test_user):
    pressed = make_lead(db_session, strategy, name="Pressed Person", phone="512-555-0142")
    twins = [make_lead(db_session, strategy, name=f"Twin{n:02d} Person", phone=value)
             for n, value in enumerate(MESSY_ONE_NUMBER + MESSY_TWO_NUMBERS)]
    other = make_lead(db_session, strategy, name="Other Person", phone="512-555-0177")

    assert client.post(f"/leads/{pressed.id}/do-not-call",
                       headers=auth_headers(test_user)).status_code == 200
    db_session.expire_all()

    selected = {lead.id for lead in call_sheet.select_leads(db_session, test_user.id, 0)}
    still = [lead.phone for lead in twins if lead.id in selected]
    assert still == [] and pressed.id not in selected
    assert other.id in selected, "another number stays callable"


# -- another country's number with words after it (found 2026-12-07) ---------

@pytest.mark.parametrize("raw", [
    "+44 20 7946 0958 office 2",
    "+44 20 7946 0958 (reception, line 3)",
    "+44 20 7946 0958 after 5",
    "+44 20 7946 0958 or 0959",
])
def test_words_after_a_foreign_number_do_not_join_it(raw):
    assert phone_forms(raw) == ["+442079460958"]


def test_a_foreign_number_with_an_extension_is_unchanged():
    assert phone_forms("+44 20 7946 0958 ext 12") == ["+442079460958"]
    assert phone_forms("+44 20 7946 0958") == ["+442079460958"]
