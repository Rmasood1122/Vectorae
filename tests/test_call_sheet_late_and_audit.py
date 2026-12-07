"""Four defects the 2026-12-07 verification found still real in the daily call
sheet (docs/features/daily-call-sheet.md). Each test here failed before its fix.

1. A run that died after the mail went out mailed the same lead and phone
   again the next day: the listed-lead rows were written only in the last
   commit, after every send.
2. A task picked up after the wanted local hour sent nothing that day and
   logged nothing.
3. The admin preview shows another account's leads and wrote no audit row.
4. CALL_SHEET_SCORE_THRESHOLD "-5" became a bar of 0 (every lead listed) and
   "80.5" became 77 (lower than asked).

Offline: SQLite, memory mail, every clock pinned (R-G6, M-69). Names, numbers
and addresses are made up (R-S5).
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
import structlog
from sqlalchemy import select

from app.config import Settings, settings
from app.db import models as m
from app.services import call_sheet
from tests.conftest import auth_headers
from tests.test_call_sheet_delivery import DAY1, DAY2, items, runs
from tests.test_call_sheet_schedule import NY, run_dates, task, utc  # noqa: F401 -- fixture
from tests.test_call_sheet_selection import make_lead

PHONE = "512-555-0101"


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.fixture()
def switched_on(monkeypatch, test_user):
    monkeypatch.setattr(settings, "call_sheet_enabled", True)
    monkeypatch.setattr(settings, "call_sheet_recipients", "caller1@example.com")
    monkeypatch.setattr(settings, "call_sheet_owner_email", test_user.email)
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "tx")
    monkeypatch.setattr(settings, "call_sheet_score_threshold", 77)
    return monkeypatch


# -- 1: a failure after the mail went out -------------------------------------

def test_a_run_that_dies_after_the_mail_does_not_mail_the_lead_again(
        db_session, strategy, switched_on, mailbox):
    make_lead(db_session, strategy, phone=PHONE)
    real_commit = db_session.commit
    state = {"mailed": False}

    def send(*, to, subject, html, text):
        mailbox.append({"to": to, "text": text})
        state["mailed"] = True
        return "sent"

    def commit():
        if state["mailed"]:
            raise RuntimeError("the worker was killed")
        return real_commit()

    switched_on.setattr(db_session, "commit", commit)
    with pytest.raises(RuntimeError):
        call_sheet.send_daily(db_session, DAY1, send=send)
    db_session.rollback()
    switched_on.setattr(db_session, "commit", real_commit)
    state["mailed"] = False

    second = call_sheet.send_daily(db_session, DAY2, send=send)

    assert sum(PHONE in mail["text"] for mail in mailbox) == 1
    assert second["leads_new"] == 0 and second["phones_shown"] == 0
    assert [item.first_sent_on for item in items(db_session)] == [DAY1]
    assert [(run.run_date, run.status) for run in runs(db_session)] == [
        (DAY1, call_sheet.RUN_FAILED), (DAY2, call_sheet.RUN_EMPTY)]


def test_the_interrupted_run_says_how_many_leads_it_had_marked(
        db_session, strategy, switched_on, mailbox):
    make_lead(db_session, strategy, phone=PHONE)
    real_commit = db_session.commit
    state = {"mailed": False}

    def send(*, to, subject, html, text):
        state["mailed"] = True
        return "sent"

    def commit():
        if state["mailed"]:
            raise RuntimeError("the worker was killed")
        return real_commit()

    switched_on.setattr(db_session, "commit", commit)
    with pytest.raises(RuntimeError):
        call_sheet.send_daily(db_session, DAY1, send=send)
    db_session.rollback()
    switched_on.setattr(db_session, "commit", real_commit)
    state["mailed"] = False

    with structlog.testing.capture_logs() as logs:
        call_sheet.send_daily(db_session, DAY2, send=send)

    (line,) = [log for log in logs if log["event"] == "call_sheet_run_interrupted"]
    assert line["leads_marked"] == 1
    (first, _) = runs(db_session)
    assert first.result_json == {"stage": "interrupted", "leads_marked": 1}


def test_when_every_send_fails_no_lead_stays_marked(db_session, strategy, switched_on):
    make_lead(db_session, strategy, phone=PHONE)

    def refuse(*, to, subject, html, text):
        raise OSError("refused")

    first = call_sheet.send_daily(db_session, DAY1, send=refuse)
    assert first["sent"] == 0 and items(db_session) == []

    sent = []
    second = call_sheet.send_daily(
        db_session, DAY2, send=lambda **mail: sent.append(mail) or "sent")
    assert second["leads_new"] == 1 and PHONE in sent[0]["text"]


def test_a_re_sent_lead_goes_back_to_hidden_when_every_send_fails(
        db_session, strategy, switched_on):
    switched_on.setattr(settings, "call_sheet_states_cleared", "")
    make_lead(db_session, strategy, phone=PHONE)
    call_sheet.send_daily(db_session, DAY1, send=lambda **mail: "sent")
    (item,) = items(db_session)
    assert item.phone_shown is False
    switched_on.setattr(settings, "call_sheet_states_cleared", "tx")

    def refuse(*, to, subject, html, text):
        raise OSError("refused")

    call_sheet.send_daily(db_session, DAY2, send=refuse)

    (item,) = items(db_session)
    assert item.phone_shown is False and item.phone_shown_on is None


# -- 2: a task picked up late -------------------------------------------------

def test_late_date_is_none_until_the_wanted_hour_has_passed():
    assert call_sheet.late_date(utc(2027, 1, 15, 12), 8, NY) is None     # 7:04
    assert call_sheet.late_date(utc(2027, 1, 15, 13), 8, NY) is None     # 8:04, due
    assert call_sheet.late_date(utc(2027, 1, 15, 14), 8, NY) == (date(2027, 1, 15), 1)
    assert call_sheet.late_date(utc(2027, 1, 16, 4), 8, NY) == (date(2027, 1, 15), 15)
    assert call_sheet.late_date(utc(2027, 1, 16, 5), 8, NY) is None      # midnight: new date


def test_late_date_counts_real_hours_on_a_changeover_day():
    # 2027-03-14: 8 a.m. New York is 12:00 UTC.
    assert call_sheet.late_date(utc(2027, 3, 14, 12), 8, NY) is None
    assert call_sheet.late_date(utc(2027, 3, 14, 13), 8, NY) == (date(2027, 3, 14), 1)
    with pytest.raises(ValueError):
        call_sheet.late_date(datetime(2027, 3, 14, 13), 8, NY)


def test_a_task_picked_up_late_still_sends_that_days_sheet_once(
        db_session, strategy, task, mailbox):  # noqa: F811
    make_lead(db_session, strategy)

    with structlog.testing.capture_logs() as logs:
        late = task(utc(2027, 1, 15, 15))            # 10:04 New York, two hours late
        again = task(utc(2027, 1, 15, 16))

    assert late["sent"] == 1 and len(mailbox) == 1
    assert again == {"skipped": "already_run"}
    assert run_dates(db_session) == [date(2027, 1, 15)]
    (line,) = [log for log in logs if log["event"] == "call_sheet_sent_late"]
    assert line == {"event": "call_sheet_sent_late", "log_level": "warning",
                    "service": "workers.call_sheet_tasks",
                    "run_date": "2027-01-15", "hours_late": 2}


def test_a_late_start_after_the_days_run_logs_no_late_line(
        db_session, strategy, task, mailbox):  # noqa: F811
    make_lead(db_session, strategy)
    assert task(utc(2027, 1, 15, 13))["sent"] == 1

    with structlog.testing.capture_logs() as logs:
        assert task(utc(2027, 1, 15, 14)) == {"skipped": "already_run"}

    assert [log for log in logs if log["event"] == "call_sheet_sent_late"] == []
    assert len(mailbox) == 1


def test_nothing_is_sent_before_the_wanted_hour(db_session, strategy, task, mailbox):  # noqa: F811
    make_lead(db_session, strategy)
    for hour in range(5, 13):                        # midnight to 7:04 New York
        assert task(utc(2027, 1, 15, hour)) == {"skipped": "not_the_hour"}
    assert mailbox == [] and run_dates(db_session) == []


# -- 3: the preview leaves an audit row ---------------------------------------

def test_a_preview_writes_one_audit_row_with_counts_only(
        client, db_session, strategy, test_user, monkeypatch, mailbox):
    from app.api import admin as admin_api

    admin = m.User(email="admin@example.com", is_admin=True, email_verified=True)
    db_session.add(admin)
    db_session.commit()
    monkeypatch.setattr(settings, "call_sheet_enabled", False)
    monkeypatch.setattr(settings, "call_sheet_recipients", "")
    monkeypatch.setattr(settings, "call_sheet_owner_email", test_user.email)
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "tx")
    monkeypatch.setattr(settings, "call_sheet_score_threshold", 77)
    monkeypatch.setattr(admin_api, "_call_sheet_clock",
                        lambda: datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc))
    lead = make_lead(db_session, strategy, phone=PHONE)

    response = client.get("/admin/call-sheet/preview", headers=auth_headers(admin))

    assert response.status_code == 200, response.text
    assert PHONE in response.json()["text"]
    db_session.expire_all()
    (row,) = db_session.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == "admin.call_sheet_previewed")).scalars().all()
    assert row.user_id == admin.id and row.owner_user_id == test_user.id
    assert row.target_type == "user" and row.target_id == str(test_user.id)
    assert row.details_json == {"run_date": "2026-12-07", "leads_new": 1, "leads_resent": 0,
                                "phones_shown": 1, "phones_hidden": 0}
    stored = repr(row.details_json) + (row.target_id or "")
    assert "555" not in stored and "Dana" not in stored and str(lead.id) not in stored
    assert mailbox == []
    assert db_session.execute(select(m.CallSheetRun)).first() is None
    assert db_session.execute(select(m.CallSheetItem)).first() is None


def test_a_refused_preview_writes_no_audit_row(client, db_session, monkeypatch):
    admin = m.User(email="admin@example.com", is_admin=True, email_verified=True)
    db_session.add(admin)
    db_session.commit()
    monkeypatch.setattr(settings, "call_sheet_owner_email", "")

    response = client.get("/admin/call-sheet/preview", headers=auth_headers(admin))

    assert response.status_code == 409
    assert db_session.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == "admin.call_sheet_previewed")).first() is None


# -- 4: the threshold ---------------------------------------------------------

@pytest.mark.parametrize("value", [-5, -1, 101, 1000, True, "80", None, 80.5])
def test_a_threshold_out_of_range_gives_the_default_and_a_warning(value):
    with structlog.testing.capture_logs() as logs:
        assert call_sheet.threshold(value) == 77
    assert [log["event"] for log in logs] == ["call_sheet_threshold_unusable"]


@pytest.mark.parametrize("value", [0, 1, 77, 100])
def test_a_threshold_in_range_is_kept_without_a_warning(value):
    with structlog.testing.capture_logs() as logs:
        assert call_sheet.threshold(value) == value
    assert logs == []


@pytest.mark.parametrize("text, expected", [
    ("80.5", 81), ("80.0", 80), ("76.01", 77), ("-5", -5), ("101", 101), ("8e1", 77),
    ("80.5.1", 77), (".5", 77), ("80.", 77),
])
def test_a_decimal_threshold_is_rounded_up_never_down(monkeypatch, text, expected):
    monkeypatch.setenv("CALL_SHEET_SCORE_THRESHOLD", text)
    assert Settings(_env_file=None).call_sheet_score_threshold == expected


def test_a_negative_threshold_does_not_list_every_lead(db_session, strategy, switched_on):
    switched_on.setattr(settings, "call_sheet_score_threshold", -5)
    make_lead(db_session, strategy, score=52, phone="512-555-0113")

    result = call_sheet.send_daily(db_session, DAY1, send=lambda **mail: "sent")

    assert result["leads_new"] == 0
