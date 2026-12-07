"""The daily call sheet run under bad luck (docs/features/daily-call-sheet.md,
"Delivery").

Each test here failed before its fix: a run left at `claimed` for good after
an error, a killed run nobody was told about, a task time-out counted as one
recipient's refusal, and a run whose work grew with every lead the account
ever listed.

Offline: memory mail, SQLite, `today` always passed in (M-69). Names, numbers
and addresses are made up (R-S5).
"""
from __future__ import annotations

import pytest
import structlog
from celery.exceptions import SoftTimeLimitExceeded

from app.config import settings
from app.db import models as m
from app.services import call_sheet
from app.workers import lead_tasks
from tests.test_call_sheet_delivery import DAY1, DAY2, FIVE, items, runs
from tests.test_call_sheet_selection import make_lead


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.fixture()
def switched_on(monkeypatch, test_user):
    """The feature on for the canonical test account, five recipients, no
    state cleared."""
    monkeypatch.setattr(settings, "call_sheet_enabled", True)
    monkeypatch.setattr(settings, "call_sheet_recipients", ", ".join(FIVE))
    monkeypatch.setattr(settings, "call_sheet_owner_email", test_user.email)
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "")
    monkeypatch.setattr(settings, "call_sheet_score_threshold", 77)
    return monkeypatch


# -- E4 / F5: a run that raises is closed, not left claimed -------------------

def test_an_error_before_sending_closes_the_run_as_failed(db_session, strategy, switched_on,
                                                          mailbox, monkeypatch):
    make_lead(db_session, strategy, name="Dana Rivers")

    def boom(*args, **kwargs):
        raise RuntimeError("Dana Rivers 512-555-0101")

    monkeypatch.setattr(call_sheet, "build_entries", boom)
    with structlog.testing.capture_logs() as events, pytest.raises(RuntimeError):
        call_sheet.send_daily(db_session, DAY1)

    run = runs(db_session)[0]
    assert (run.status, run.finished_at is not None) == ("failed", True)
    assert run.result_json == {"stage": "build", "error_class": "RuntimeError"}
    assert mailbox == [] and items(db_session) == []
    failed = [event for event in events if event.get("event") == "call_sheet_run_failed"]
    assert len(failed) == 1 and failed[0]["log_level"] == "error"
    assert "Dana" not in repr(events) and "0101" not in repr(events)
    monkeypatch.undo()
    monkeypatch.setattr(settings, "call_sheet_enabled", True)
    monkeypatch.setattr(settings, "call_sheet_recipients", ", ".join(FIVE))
    monkeypatch.setattr(settings, "call_sheet_owner_email",
                        db_session.get(m.User, run.owner_id).email)
    assert call_sheet.send_daily(db_session, DAY1) == {"skipped": "already_run"}
    assert call_sheet.send_daily(db_session, DAY2)["leads_new"] == 1, \
        "no item was written, so the lead is listed on the next date"


def test_a_run_killed_on_an_earlier_date_is_reported_on_the_next_run(
        db_session, strategy, switched_on, test_user):
    killed = m.CallSheetRun(owner_id=test_user.id, run_date=DAY1, status="claimed")
    db_session.add(killed)
    db_session.commit()

    with structlog.testing.capture_logs() as events:
        call_sheet.send_daily(db_session, DAY2)

    day1, day2 = runs(db_session)
    # `leads_marked` added 2026-12-07: leads are now marked before the send,
    # so an interrupted run says how many it had marked (none here).
    assert (day1.status, day1.result_json) == ("failed", {"stage": "interrupted",
                                                          "leads_marked": 0})
    assert day1.finished_at is not None
    assert day2.status == "empty"
    flagged = [event for event in events if event.get("event") == "call_sheet_run_interrupted"]
    assert len(flagged) == 1 and flagged[0]["log_level"] == "error"
    assert flagged[0]["run_date"] == DAY1.isoformat()


def test_todays_own_claim_is_not_called_interrupted(db_session, strategy, switched_on,
                                                    test_user):
    db_session.add(m.CallSheetRun(owner_id=test_user.id, run_date=DAY1, status="claimed"))
    db_session.commit()
    assert call_sheet.send_daily(db_session, DAY1) == {"skipped": "already_run"}
    assert runs(db_session)[0].status == "claimed"


# -- F14: the task's time limit is not one recipient's refusal -----------------

def test_a_time_limit_stops_the_sending_and_is_raised_again(db_session, strategy, switched_on):
    lead = make_lead(db_session, strategy)
    calls: list[str] = []

    def send(*, to, subject, html, text):
        calls.append(to)
        if len(calls) == 3:
            raise SoftTimeLimitExceeded()
        return "id"

    with structlog.testing.capture_logs() as events, pytest.raises(SoftTimeLimitExceeded):
        call_sheet.send_daily(db_session, DAY1, send=send)

    assert calls == FIVE[:3], "no address is tried after the time limit"
    run = runs(db_session)[0]
    assert run.status == "sent" and run.finished_at is not None
    assert (run.result_json["sent"], run.result_json["failed"]) == (2, 3)
    assert [item.lead_id for item in items(db_session)] == [lead.id], \
        "two people have the sheet, so the lead is remembered as listed"
    names = [event.get("event") for event in events]
    assert "call_sheet_send_failed" not in names
    assert "call_sheet_run_out_of_time" in names


# -- F6: the work of a run is bounded -----------------------------------------

@pytest.fixture()
def suppression_calls(monkeypatch):
    calls: list[str | None] = []
    real = lead_tasks.is_suppressed

    def counting(session, email=None, phone=None, linkedin=None):
        calls.append(phone)
        return real(session, email=email, phone=phone, linkedin=linkedin)

    monkeypatch.setattr(lead_tasks, "is_suppressed", counting)
    return calls


def test_a_lead_already_listed_with_its_phone_costs_the_next_run_nothing(
        db_session, strategy, switched_on, suppression_calls):
    switched_on.setattr(settings, "call_sheet_states_cleared", "tx")
    for n in range(6):
        make_lead(db_session, strategy, phone=f"512-555-01{n:02d}")
    call_sheet.send_daily(db_session, DAY1)
    assert len(suppression_calls) == 6
    suppression_calls.clear()
    new = make_lead(db_session, strategy, phone="512-555-0177")

    day2 = call_sheet.send_daily(db_session, DAY2)

    assert day2["leads_new"] == 1
    assert suppression_calls == [new.phone], "only the never-listed lead is screened"


def test_a_hidden_lead_whose_state_is_still_not_cleared_is_not_screened_again(
        db_session, strategy, switched_on, suppression_calls):
    make_lead(db_session, strategy)
    call_sheet.send_daily(db_session, DAY1)        # listed, phone hidden: nothing is cleared
    suppression_calls.clear()

    assert call_sheet.send_daily(db_session, DAY2)["leads_resent"] == 0
    assert suppression_calls == []


def test_no_more_than_the_cap_is_read_and_the_mail_says_at_least(
        db_session, strategy, switched_on, suppression_calls, mailbox, monkeypatch):
    monkeypatch.setattr(call_sheet, "CANDIDATE_CAP", 3)
    for n in range(6):
        make_lead(db_session, strategy, score=(100, 96, 91, 90, 86, 81)[n],
                  phone=f"512-555-01{n:02d}")

    day1 = call_sheet.send_daily(db_session, DAY1)

    assert len(suppression_calls) == 3
    assert (day1["leads_new"], day1["held_over"]) == (3, 0)
    assert "More leads are waiting and will be listed tomorrow." in mailbox[0]["text"]
    mailbox.clear()
    call_sheet.send_daily(db_session, DAY2)
    assert "waiting" not in mailbox[0]["text"], "nothing is left unread on the second date"
    assert len(items(db_session)) == 6, "every lead is listed in the end, best first"
