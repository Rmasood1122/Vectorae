"""The daily call sheet delivery: who is mailed, once, and what is remembered
(docs/features/daily-call-sheet.md, "Delivery").

Offline: the memory mail transport (the autouse `mailbox` fixture), SQLite,
no clock read -- `today` is always passed in (M-69). Names, numbers and
addresses are made up (R-S5).
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import structlog
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import call_sheet
from tests.test_call_sheet_selection import TX_RAW, make_lead, other_account_strategy

DAY1 = date(2026, 12, 7)
DAY2 = DAY1 + timedelta(days=1)
DAY3 = DAY1 + timedelta(days=2)
FIVE = [f"caller{n}@example.com" for n in range(1, 6)]
CA_RAW = {"industry": "Plumbing contractor", "city": "Fresno", "state": "ca", "country": "US"}


def digits(text: str) -> str:
    return re.sub(r"\D", "", text)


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


def runs(db):
    db.expire_all()
    return db.execute(select(m.CallSheetRun).order_by(m.CallSheetRun.run_date)).scalars().all()


def items(db):
    db.expire_all()
    return db.execute(select(m.CallSheetItem)).scalars().all()


# -- B1: every default keeps it off ------------------------------------------

def test_with_every_default_nothing_is_sent_and_nothing_is_stored(db_session, strategy, mailbox):
    make_lead(db_session, strategy)

    assert call_sheet.send_daily(db_session, DAY1) == {"skipped": "disabled"}
    assert mailbox == []
    assert runs(db_session) == [] and items(db_session) == []


def test_switched_on_with_no_recipients_sends_nothing(db_session, strategy, switched_on, mailbox):
    make_lead(db_session, strategy)
    switched_on.setattr(settings, "call_sheet_recipients", " , not-an-address")

    assert call_sheet.send_daily(db_session, DAY1) == {"skipped": "no_recipients"}
    assert mailbox == [] and runs(db_session) == []


@pytest.mark.parametrize("owner, reason", [("", "no_owner"),
                                           ("nobody@example.com", "owner_not_found")])
def test_without_a_known_owner_nothing_is_sent(db_session, strategy, switched_on, mailbox,
                                               owner, reason):
    make_lead(db_session, strategy)
    switched_on.setattr(settings, "call_sheet_owner_email", owner)

    assert call_sheet.send_daily(db_session, DAY1) == {"skipped": reason}
    assert mailbox == [] and runs(db_session) == []


def test_a_suspended_owner_gets_no_sheet(db_session, strategy, switched_on, mailbox, test_user):
    make_lead(db_session, strategy)
    test_user.is_suspended = True
    db_session.commit()

    assert call_sheet.send_daily(db_session, DAY1) == {"skipped": "owner_suspended"}
    assert mailbox == [] and runs(db_session) == []


def test_the_owner_address_is_matched_whatever_its_case(db_session, strategy, switched_on,
                                                        mailbox, test_user):
    make_lead(db_session, strategy)
    switched_on.setattr(settings, "call_sheet_owner_email", f"  {test_user.email.upper()} ")

    assert call_sheet.send_daily(db_session, DAY1)["sent"] == 5


# -- B2: one message per recipient -------------------------------------------

def test_five_recipients_get_one_identical_message_each(db_session, strategy, switched_on,
                                                        mailbox):
    make_lead(db_session, strategy)

    result = call_sheet.send_daily(db_session, DAY1)

    assert [msg["to"] for msg in mailbox] == FIVE
    assert len({(msg["subject"], msg["html"], msg["text"]) for msg in mailbox}) == 1
    assert DAY1.isoformat() in mailbox[0]["subject"]
    assert result["recipients"] == 5 and result["sent"] == 5 and result["failed"] == 0
    assert result["leads_new"] == 1
    [run] = runs(db_session)
    assert run.status == "sent" and run.run_date == DAY1 and run.finished_at is not None
    assert run.result_json == result


# -- B8: one failed recipient does not stop the rest -------------------------

def test_one_failing_recipient_does_not_stop_the_others(db_session, strategy, switched_on):
    lead = make_lead(db_session, strategy)
    seen: list[str] = []

    def send(*, to, subject, html, text):
        seen.append(to)
        if to == FIVE[1]:
            raise RuntimeError(f"refused {to}")
        return "id"

    result = call_sheet.send_daily(db_session, DAY1, send=send)

    assert seen == FIVE
    assert result["sent"] == 4 and result["failed"] == 1
    assert [item.lead_id for item in items(db_session)] == [lead.id]
    assert runs(db_session)[0].status == "sent"


def test_when_every_send_fails_the_leads_are_listed_the_next_day(db_session, strategy,
                                                                 switched_on, mailbox):
    make_lead(db_session, strategy, name="Dana Rivers")

    def send(**kwargs):
        raise RuntimeError("transport down")

    result = call_sheet.send_daily(db_session, DAY1, send=send)

    assert result["sent"] == 0 and result["failed"] == 5
    assert items(db_session) == []
    assert runs(db_session)[0].status == "failed"

    again = call_sheet.send_daily(db_session, DAY2)
    assert again["leads_new"] == 1 and "Dana Rivers" in mailbox[0]["text"]


# -- B7: once a day, each lead once ------------------------------------------

def test_a_second_run_on_the_same_date_sends_nothing(db_session, strategy, switched_on, mailbox):
    make_lead(db_session, strategy)

    call_sheet.send_daily(db_session, DAY1)
    assert call_sheet.send_daily(db_session, DAY1) == {"skipped": "already_run"}

    assert len(mailbox) == 5 and len(runs(db_session)) == 1


def test_a_failed_run_is_not_tried_again_the_same_date(db_session, strategy, switched_on,
                                                       mailbox):
    make_lead(db_session, strategy)

    def send(**kwargs):
        raise RuntimeError("transport down")

    call_sheet.send_daily(db_session, DAY1, send=send)

    assert call_sheet.send_daily(db_session, DAY1) == {"skipped": "already_run"}
    assert mailbox == []


def test_a_lead_mailed_on_day_one_is_absent_on_day_two(db_session, strategy, switched_on,
                                                       mailbox):
    make_lead(db_session, strategy, name="Dana Rivers")
    call_sheet.send_daily(db_session, DAY1)
    mailbox.clear()
    make_lead(db_session, strategy, name="Lee Marsh", phone="512-555-0102")

    result = call_sheet.send_daily(db_session, DAY2)

    assert result["leads_new"] == 1 and result["leads_resent"] == 0
    assert "Lee Marsh" in mailbox[0]["text"] and "Dana Rivers" not in mailbox[0]["text"]


def test_a_hidden_phone_lead_is_mailed_once_more_when_its_state_is_cleared(
        db_session, strategy, switched_on, mailbox):
    lead = make_lead(db_session, strategy, phone="512-555-0109")

    day1 = call_sheet.send_daily(db_session, DAY1)
    assert day1["phones_shown"] == 0 and day1["phones_hidden"] == 1
    assert "5125550109" not in digits(mailbox[0]["text"] + mailbox[0]["html"])
    [item] = items(db_session)
    assert (item.lead_id, item.first_sent_on, item.phone_shown, item.phone_shown_on) == (
        lead.id, DAY1, False, None)

    mailbox.clear()
    switched_on.setattr(settings, "call_sheet_states_cleared", "tx")
    day2 = call_sheet.send_daily(db_session, DAY2)
    assert day2["leads_new"] == 0 and day2["leads_resent"] == 1 and day2["phones_shown"] == 1
    assert "Phone: 512-555-0109" in mailbox[0]["text"]
    [item] = items(db_session)
    assert (item.first_sent_on, item.phone_shown, item.phone_shown_on) == (DAY1, True, DAY2)

    mailbox.clear()
    day3 = call_sheet.send_daily(db_session, DAY3)
    assert day3["leads_new"] == 0 and day3["leads_resent"] == 0
    assert runs(db_session)[-1].status == "empty"
    assert "512-555-0109" not in mailbox[0]["text"]


def test_a_lead_still_hidden_on_day_two_is_not_mailed_again(db_session, strategy, switched_on,
                                                            mailbox):
    make_lead(db_session, strategy, name="Dana Rivers", raw=CA_RAW, phone="559-555-0110")
    call_sheet.send_daily(db_session, DAY1)
    mailbox.clear()
    switched_on.setattr(settings, "call_sheet_states_cleared", "tx")

    result = call_sheet.send_daily(db_session, DAY2)

    assert result["leads_new"] == 0 and result["leads_resent"] == 0
    assert "Dana Rivers" not in mailbox[0]["text"]


def test_a_hidden_phone_lead_suppressed_in_between_is_not_re_sent(db_session, strategy,
                                                                  switched_on, mailbox):
    make_lead(db_session, strategy, name="Dana Rivers", phone="512-555-0111")
    call_sheet.send_daily(db_session, DAY1)
    mailbox.clear()
    db_session.add(m.SuppressionEntry(phone="+5125550111", reason="test"))
    db_session.commit()
    switched_on.setattr(settings, "call_sheet_states_cleared", "tx")

    result = call_sheet.send_daily(db_session, DAY2)

    assert result["leads_resent"] == 0
    assert "Dana Rivers" not in mailbox[0]["text"]
    assert "5125550111" not in digits(mailbox[0]["text"])


# -- B9: a day with no lead still reports ------------------------------------

def test_a_day_with_no_lead_sends_one_short_mail_each(db_session, strategy, switched_on,
                                                      mailbox):
    make_lead(db_session, strategy, score=76, name="Near Miss")

    result = call_sheet.send_daily(db_session, DAY1)

    assert [msg["to"] for msg in mailbox] == FIVE
    assert "no new leads" in mailbox[0]["subject"]
    assert "Near Miss" not in mailbox[0]["text"]
    assert result["near_misses"] == 1 and result["leads_new"] == 0
    assert runs(db_session)[0].status == "empty" and items(db_session) == []


# -- B4: one account only ----------------------------------------------------

def test_another_accounts_lead_is_never_mailed_or_remembered(db_session, strategy,
                                                             switched_on, mailbox):
    mine = make_lead(db_session, strategy, name="Dana Rivers")
    _, other_strategy = other_account_strategy(db_session)
    theirs = make_lead(db_session, other_strategy, name="Robin Vale", phone="512-555-0177")

    call_sheet.send_daily(db_session, DAY1)

    assert "Robin Vale" not in mailbox[0]["text"] + mailbox[0]["html"]
    assert "5125550177" not in digits(mailbox[0]["text"])
    assert [item.lead_id for item in items(db_session)] == [mine.id]
    assert theirs.id not in {item.lead_id for item in items(db_session)}


# -- the cut to one sheet ----------------------------------------------------

def test_the_fifty_first_lead_waits_for_the_next_date(db_session, strategy, switched_on,
                                                      mailbox):
    for n in range(51):
        make_lead(db_session, strategy, score=(100, 96, 91, 86)[n % 4],
                  name=f"Lead Number{n:02d}",
                  phone=f"512-555-{1000 + n}")

    day1 = call_sheet.send_daily(db_session, DAY1)
    assert day1["leads_new"] == 50 and day1["held_over"] == 1
    assert "Lead 50 of 50" in mailbox[0]["text"]
    assert len(items(db_session)) == 50

    mailbox.clear()
    day2 = call_sheet.send_daily(db_session, DAY2)
    assert day2["leads_new"] == 1 and day2["held_over"] == 0
    assert len(items(db_session)) == 51


# -- B11: nothing personal in a log or a stored result -----------------------

def test_no_address_name_or_number_reaches_a_log(db_session, strategy, switched_on, caplog,
                                                 monkeypatch):
    make_lead(db_session, strategy, name="Dana Rivers", phone="512-555-0142",
              email="dana@example.com")
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "tx")

    def send(*, to, subject, html, text):
        if to == FIVE[0]:
            raise RuntimeError(f"refused {to} 512-555-0142 Dana Rivers")
        return "id"

    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        call_sheet.send_daily(db_session, DAY1, send=send)
        call_sheet.send_daily(db_session, DAY1, send=send)

    logged = "\n".join([record.getMessage() for record in caplog.records]
                       + [repr(record.__dict__) for record in caplog.records]
                       + [repr(event) for event in events])
    seen = {event.get("event") for event in events}
    assert {"call_sheet_send_failed", "call_sheet_run_finished", "call_sheet_skipped"} <= seen, \
        "the capture must be seeing this module's log lines, or the scan proves nothing"
    for secret in (*FIVE, "dana@example.com", "Dana", "Rivers", "example.com"):
        assert secret not in logged
    assert "5125550142" not in digits(logged)
    assert "555-0142" not in logged


def test_the_stored_result_holds_only_counts(db_session, strategy, switched_on):
    """Counts, and one key that is not a count: `scan_resume`, where the
    run's read stopped (None here: every waiting lead was read). Requirement
    changed 2026-12-07: a run that stops at the scan cap must store where,
    or an older lead is never scored (tests/test_call_sheet_scan_rotation.py,
    which also pins that the value is a time and an id and nothing else)."""
    make_lead(db_session, strategy)

    result = call_sheet.send_daily(db_session, DAY1)

    counts = {"recipients", "dropped_recipients", "sent", "failed", "leads_new",
              "leads_resent", "phones_shown", "phones_hidden", "near_misses", "held_over",
              # added 2026-12-07, one more count (tests/test_call_sheet_out_of_reach.py)
              "strategies_out_of_reach"}
    assert set(result) == counts | {"scan_resume"}
    assert all(type(result[key]) is int for key in counts)
    assert result["scan_resume"] is None
    assert set(runs(db_session)[0].result_json) == set(result)


def test_lead_scoring_switched_off_does_not_change_the_sheet(db_session, strategy,
                                                             switched_on, mailbox):
    """Until 2026-12-06 the sheet read `ai_booking_likelihood`, so the mail
    said when lead scoring was off. The call score is worked out when the
    sheet is built and does not use that step: the lead is still listed and
    the line is gone."""
    make_lead(db_session, strategy, name="Dana Rivers")
    db_session.add(m.SystemSetting(key="lead_scoring_enabled", value_json={"v": False}))
    db_session.commit()

    result = call_sheet.send_daily(db_session, DAY1)

    assert result["leads_new"] == 1 and "scoring_on" not in result
    assert "Dana Rivers" in mailbox[0]["text"]
    assert "Lead scoring" not in mailbox[0]["text"]


# -- partition is pure -------------------------------------------------------

def plain_lead(phone="512-555-0150", raw=TX_RAW):
    return SimpleNamespace(id=uuid.uuid4(), phone=phone, source="dataset",
                           enrichment_json={"raw": dict(raw)}, country=None)


def test_partition_needs_no_database():
    fresh, shown, hidden_now_clear, still_hidden = (
        plain_lead(), plain_lead(), plain_lead(), plain_lead(raw=CA_RAW))
    done = {
        shown.id: SimpleNamespace(phone_shown=True),
        hidden_now_clear.id: SimpleNamespace(phone_shown=False),
        still_hidden.id: SimpleNamespace(phone_shown=False),
    }

    new, resend, held = call_sheet.partition(
        [fresh, shown, hidden_now_clear, still_hidden], done, frozenset({"tx"}))

    assert (new, resend, held) == ([fresh], [hidden_now_clear], 0)


def test_partition_puts_re_sends_first_and_counts_what_is_held_over():
    fresh = [plain_lead() for _ in range(3)]
    again = plain_lead()
    done = {again.id: SimpleNamespace(phone_shown=False)}

    new, resend, held = call_sheet.partition(
        [*fresh, again], done, frozenset({"tx"}), limit=2)

    assert (new, resend, held) == ([fresh[0]], [again], 2)


# -- the task and its schedule -----------------------------------------------

def test_the_task_is_registered_on_a_consumed_queue():
    """When it fires and at which hour it sends: tests/test_call_sheet_schedule.py
    (the fixed UTC hour was replaced by a local hour on 2026-12-06)."""
    from app.workers import call_sheet_tasks
    from app.workers.celery_app import celery_app

    name = "app.workers.call_sheet_tasks.send_daily_call_sheet"
    assert call_sheet_tasks.send_daily_call_sheet.name == name
    assert "app.workers.call_sheet_tasks" in celery_app.conf.include
    assert celery_app.amqp.router.route({}, name)["queue"].name == "default"
    entries = [e for e in celery_app.conf.beat_schedule.values() if e["task"] == name]
    assert len(entries) == 1


def test_the_task_does_nothing_while_the_switch_is_off(db_session, monkeypatch, mailbox):
    import app.db.base as base
    from app.workers import call_sheet_tasks

    class _Session:
        def __enter__(self):
            return db_session

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(base, "SessionLocal", lambda: _Session())

    assert call_sheet_tasks.send_daily_call_sheet.run() == {"skipped": "disabled"}
    assert mailbox == []
