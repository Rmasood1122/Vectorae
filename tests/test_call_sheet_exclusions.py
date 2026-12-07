"""The account's own exclusion list keeps a lead off the call sheet
(docs/features/daily-call-sheet.md, "Who is listed").

Found 2026-12-07: the find-emails stage checked the list once, when it kept a
lead for calling; a lead excluded AFTER that, and every verified lead, was
still listed with its phone. Offline, SQLite, made-up data (R-S5).
"""
from __future__ import annotations

import pytest

from app.config import settings
from app.services import call_sheet, guardrails, system_settings
from tests.test_call_sheet_selection import BAR, make_lead, other_account_strategy

DAY = __import__("datetime").date(2026, 12, 7)


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.fixture()
def guardrails_on(db_session):
    system_settings.set(db_session, guardrails.SETTING, True)
    db_session.commit()


def _names(db, owner_id, monkeypatch):
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "tx")
    sheet = call_sheet.compose(db, owner_id, DAY)
    return {entry.display_name for entry in sheet.entries}, sheet.text


@pytest.mark.parametrize("kind, value", [
    (guardrails.CONTACT, "512-555-0101"),
    (guardrails.COMPANY, "Northside Cooling LLC"),
])
def test_an_excluded_lead_is_not_selected_and_not_on_the_sheet(
        db_session, strategy, test_user, guardrails_on, monkeypatch, kind, value):
    lead = make_lead(db_session, strategy, name="Excluded Person")
    kept = make_lead(db_session, strategy, name="Kept Person", phone="512-555-0102",
                     company="Southside Heating LLC")
    guardrails.add_exclusion(db_session, test_user.id, kind, value, reason="do_not_contact")
    db_session.commit()

    selected = {row.id for row in call_sheet.select_leads(db_session, test_user.id, BAR)}
    names, text = _names(db_session, test_user.id, monkeypatch)

    assert lead.id not in selected and kept.id in selected
    assert "Excluded Person" not in text and "512-555-0101" not in text
    assert "Kept Person" in names


def test_another_accounts_exclusion_changes_nothing(db_session, strategy, test_user,
                                                    guardrails_on):
    lead = make_lead(db_session, strategy)
    other_user, _ = other_account_strategy(db_session)
    guardrails.add_exclusion(db_session, other_user.id, guardrails.CONTACT, "512-555-0101",
                             reason="do_not_contact")
    db_session.commit()

    assert [row.id for row in call_sheet.select_leads(db_session, test_user.id, BAR)] == [lead.id]


def test_with_the_feature_off_the_list_is_not_read(db_session, strategy, test_user):
    lead = make_lead(db_session, strategy)
    guardrails.add_exclusion(db_session, test_user.id, guardrails.CONTACT, "512-555-0101",
                             reason="do_not_contact")
    db_session.commit()

    assert [row.id for row in call_sheet.select_leads(db_session, test_user.id, BAR)] == [lead.id]
