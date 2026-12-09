"""Every waiting lead is scored within a bounded number of runs
(docs/features/daily-call-sheet.md, "The read is bounded").

Found 2026-12-07: one run scored the newest SCAN_CAP never-listed leads. A
lead under the bar leaves no row, so the same newest below-bar leads filled
the window on every run, and a qualifying lead older than them was never
scored at all -- while the mail said more leads "will be listed tomorrow".

Now a run that stops at the cap stores where it stopped (the run row's
`result_json["scan_resume"]`) and the next run goes on from there, starting
again at the newest lead once it has reached the oldest.

Offline, SQLite; every created_at is pinned (M-69); made-up data (R-S5).
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import call_sheet
from tests.test_call_sheet_selection import BAR, T0, make_lead

DAYS = [date(2026, 12, 7) + timedelta(days=n) for n in range(4)]


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.fixture()
def switched_on(monkeypatch, test_user):
    monkeypatch.setattr(settings, "call_sheet_enabled", True)
    monkeypatch.setattr(settings, "call_sheet_recipients", "caller@example.com")
    monkeypatch.setattr(settings, "call_sheet_owner_email", test_user.email)
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "tx")
    monkeypatch.setattr(settings, "call_sheet_score_threshold", BAR)


@pytest.fixture()
def mails():
    sent: list[dict] = []
    return sent, lambda **kw: sent.append(kw) or "ok"


def _below_bar(db, strategy, count, start=1):
    return [make_lead(db, strategy, score=52, phone=f"512-555-02{n:02d}",
                      created_at=T0 + timedelta(hours=n)) for n in range(start, start + count)]


def test_an_old_lead_behind_newer_leads_under_the_bar_is_listed(
        db_session, strategy, switched_on, mails, monkeypatch):
    monkeypatch.setattr(call_sheet, "SCAN_CAP", 3)
    _, send = mails
    good = make_lead(db_session, strategy, score=86, phone="512-555-0101", created_at=T0)
    _below_bar(db_session, strategy, 4)

    runs = [call_sheet.send_daily(db_session, day, send=send) for day in DAYS[:2]]

    assert [run["leads_new"] for run in runs] == [0, 1]
    assert db_session.execute(select(m.CallSheetItem.lead_id)).scalars().all() == [good.id]


def test_a_run_that_stops_at_the_cap_does_not_promise_tomorrow(
        db_session, strategy, switched_on, mails, monkeypatch):
    """The first run reads three of five and lists one: it has not seen that
    any other lead qualifies, so it may not say one "will be listed tomorrow"."""
    monkeypatch.setattr(call_sheet, "SCAN_CAP", 3)
    sent, send = mails
    make_lead(db_session, strategy, score=86, phone="512-555-0109",
              created_at=T0 + timedelta(hours=9))
    _below_bar(db_session, strategy, 4)

    call_sheet.send_daily(db_session, DAYS[0], send=send)

    text = sent[0]["text"]
    assert "will be listed tomorrow" not in text
    assert "Not every lead was read today" in text


def test_the_place_is_stored_as_a_time_and_an_id_only(
        db_session, strategy, switched_on, mails, monkeypatch):
    monkeypatch.setattr(call_sheet, "SCAN_CAP", 3)
    _, send = mails
    _below_bar(db_session, strategy, 5)

    call_sheet.send_daily(db_session, DAYS[0], send=send)

    stored = db_session.execute(select(m.CallSheetRun)).scalar_one().result_json
    assert set(stored["scan_resume"]) == {"created_at", "id"}
    call_sheet.send_daily(db_session, DAYS[1], send=send)
    second = db_session.execute(select(m.CallSheetRun).where(
        m.CallSheetRun.run_date == DAYS[1])).scalar_one().result_json
    assert second["scan_resume"] is None, "the oldest lead was reached: start again at the newest"


def test_a_new_lead_is_scored_after_the_round_ends(
        db_session, strategy, switched_on, mails, monkeypatch):
    monkeypatch.setattr(call_sheet, "SCAN_CAP", 3)
    _, send = mails
    _below_bar(db_session, strategy, 5)
    call_sheet.send_daily(db_session, DAYS[0], send=send)
    fresh = make_lead(db_session, strategy, score=86, phone="512-555-0150",
                      created_at=T0 + timedelta(days=1))

    runs = [call_sheet.send_daily(db_session, day, send=send) for day in DAYS[1:3]]

    assert sum(run["leads_new"] for run in runs) == 1
    assert db_session.execute(select(m.CallSheetItem.lead_id)).scalars().all() == [fresh.id]


def test_a_preview_reads_the_place_and_moves_nothing(
        db_session, strategy, test_user, switched_on, mails, monkeypatch):
    monkeypatch.setattr(call_sheet, "SCAN_CAP", 3)
    _, send = mails
    good = make_lead(db_session, strategy, score=86, phone="512-555-0101", created_at=T0)
    _below_bar(db_session, strategy, 4)
    call_sheet.send_daily(db_session, DAYS[0], send=send)

    for _ in range(2):
        body = call_sheet.preview(db_session, DAYS[1])
        assert body["leads_new"] == 1 and "512-555-0101" in body["text"]
    assert db_session.execute(select(m.CallSheetRun)).scalars().all().__len__() == 1
    assert db_session.execute(select(m.CallSheetItem)).scalars().all() == []
    assert good.id is not None


def test_a_failed_run_does_not_move_the_place(
        db_session, strategy, switched_on, monkeypatch):
    monkeypatch.setattr(call_sheet, "SCAN_CAP", 3)
    good = make_lead(db_session, strategy, score=86, phone="512-555-0101", created_at=T0)
    _below_bar(db_session, strategy, 4)

    def refuse(**kw):
        raise RuntimeError("mail gateway down")

    call_sheet.send_daily(db_session, DAYS[0], send=lambda **kw: "ok")
    failed = call_sheet.send_daily(db_session, DAYS[1], send=refuse)
    after = call_sheet.send_daily(db_session, DAYS[2], send=lambda **kw: "ok")

    assert (failed["sent"], failed["leads_new"]) == (0, 1)
    assert after["leads_new"] == 1
    assert db_session.execute(select(m.CallSheetItem.lead_id)).scalars().all() == [good.id]


def test_an_account_under_the_cap_reads_everything_every_run(
        db_session, strategy, test_user, switched_on, mails):
    _, send = mails
    _below_bar(db_session, strategy, 3)
    first = call_sheet.send_daily(db_session, DAYS[0], send=send)
    late = make_lead(db_session, strategy, score=86, phone="512-555-0160",
                     created_at=T0 - timedelta(days=30))
    second = call_sheet.send_daily(db_session, DAYS[1], send=send)

    assert (first["leads_new"], second["leads_new"]) == (0, 1)
    assert late.id is not None
