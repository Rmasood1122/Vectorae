"""Run Pipeline v2 wiring, point 4: a model may move the time a step was just
queued for, inside the scheduler's own limits
(app/services/sequence_engine.py _apply_model_slot;
docs/features/run-pipeline-v2-lead-send-slot.md).

OFF IS UNCHANGED: with `lead_send_slot_model_enabled` at its default the
scheduler enters no slot code, asks no model and stores the same row.

ON: a time lead_send_slot.propose accepted (`model_within_limits`) replaces
`scheduled_at` and nothing else. Any other answer -- outside the limits, no
answer, a failure -- keeps the scheduler's own time. No send-time gate is
added or removed (R-L1): only when a message is DUE changes.

Offline: FakeClaude (M-26), pinned clock (M-69), synthetic leads (R-S5).
"""

from __future__ import annotations

import ast
import inspect
import logging
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import lead_send_slot, send_time, system_settings
from app.services import sequence_engine as engine
from tests.test_lead_send_slot import EARLIEST, NY, _local, _script

_REAL_ENABLED = send_time.enabled
INSIDE = {"local_time": "2026-08-11T10:45",
          "reason": "Owners of trade firms read mail after the morning dispatch."}
COLUMNS = [c.name for c in m.Message.__table__.columns
           if c.name not in ("id", "created_at", "updated_at")]


@pytest.fixture(autouse=True)
def best_time_on(monkeypatch):
    """conftest switches best-time scheduling off for the suite; production's
    default is on, and the model is consulted only when it is."""
    monkeypatch.setattr(send_time, "enabled", _REAL_ENABLED)


@pytest.fixture()
def lead(db_session, verified_leads):
    one = verified_leads[0]
    one.enrichment_json = {"timezone": NY, "industry": "HVAC", "city": "Albany",
                           "state": "New York", "country": "United States"}
    db_session.commit()
    return one


@pytest.fixture()
def model_on(db_session):
    system_settings.set(db_session, lead_send_slot.FLAG, True)
    db_session.commit()


def _slot_calls(fake) -> int:
    """Calls to the slot model only: enrolling also scores the lead (F-P-T-A),
    which is the same with the switch on or off."""
    return sum("per-lead send-time scheduler" in system
               for system in getattr(fake, "slot_systems", []))


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _enroll(db, sequence, lead) -> m.Message:
    assert engine.enroll_leads(db, sequence, now=EARLIEST, lead_ids=[lead.id]) == 1
    db.expire_all()
    return db.execute(select(m.Message).where(m.Message.lead_id == lead.id)).scalar_one()


def _row(msg: m.Message) -> dict:
    return {name: getattr(msg, name) for name in COLUMNS}


def _undo(db, lead) -> None:
    db.query(m.Message).filter_by(lead_id=lead.id).delete()
    db.query(m.SequenceEnrollment).filter_by(lead_id=lead.id).delete()
    db.commit()


@pytest.fixture()
def scheduler_row(db_session, email_sequence, lead, gmail_account, monkeypatch) -> dict:
    """What the scheduler stores with the wiring taken out altogether."""
    with monkeypatch.context() as patch:
        patch.setattr(engine, "_apply_model_slot", lambda *_a, **_k: None)
        row = _row(_enroll(db_session, email_sequence, lead))
    _undo(db_session, lead)
    return row


# --------------------------------------------------------------------------
# Off is unchanged
# --------------------------------------------------------------------------


class V2Entered(AssertionError):
    """Slot code ran while the switch was off."""


@pytest.fixture()
def tripwires(monkeypatch) -> list[str]:
    entered: list[str] = []
    for name in ("propose", "propose_many", "baseline", "_ask", "_limits", "build_prompt"):
        def trip(*_a, _n=name, **_k):
            entered.append(_n)
            raise V2Entered(_n)
        monkeypatch.setattr(lead_send_slot, name, trip)
    return entered


class TestOffIsUnchanged:
    def test_the_switch_is_off_by_default(self, db_session):
        assert system_settings.DEFAULTS[lead_send_slot.FLAG][0] is False
        assert lead_send_slot.model_enabled(db_session) is False

    def test_the_stored_row_is_the_schedulers_and_no_slot_code_runs(
            self, db_session, email_sequence, lead, scheduler_row, tripwires, fake_claude):
        _script(fake_claude, INSIDE)
        row = _row(_enroll(db_session, email_sequence, lead))
        assert row == scheduler_row
        assert tripwires == [] and _slot_calls(fake_claude) == 0

    def test_off_reads_the_switch_once_and_nothing_else(
            self, db_session, email_sequence, lead, gmail_account, tripwires, monkeypatch):
        reads = []
        real = lead_send_slot.model_enabled

        def spy(session):
            reads.append(1)
            return real(session)

        monkeypatch.setattr(lead_send_slot, "model_enabled", spy)
        _enroll(db_session, email_sequence, lead)
        assert reads == [1] and tripwires == []


# --------------------------------------------------------------------------
# On
# --------------------------------------------------------------------------


class TestModelSlot:
    def test_a_time_inside_every_limit_moves_scheduled_at_and_nothing_else(
            self, db_session, email_sequence, lead, scheduler_row, model_on, fake_claude):
        _script(fake_claude, INSIDE)
        row = _row(_enroll(db_session, email_sequence, lead))
        assert _utc(row["scheduled_at"]) == _local("2026-08-11T10:45")
        assert _utc(row["scheduled_at"]) >= EARLIEST
        changed = {name for name in COLUMNS if row[name] != scheduler_row[name]}
        assert changed <= {"scheduled_at"}
        assert row["status"] == m.MessageStatus.SCHEDULED
        assert _slot_calls(fake_claude) == 1, "one call for the one step queued"

    @pytest.mark.parametrize("answer", [
        {"local_time": "2026-08-11T03:00", "reason": "r"},       # outside the hours
        {"local_time": "2026-08-10T10:00", "reason": "r"},       # before the earliest time
        {"local_time": "2026-09-30T10:00", "reason": "r"},       # past the horizon
        {"local_time": "whenever", "reason": "r"},
        {},
        RuntimeError("synthetic model outage"),
    ])
    def test_any_other_answer_keeps_the_schedulers_time(
            self, db_session, email_sequence, lead, scheduler_row, model_on, fake_claude,
            answer):
        _script(fake_claude, answer)
        row = _row(_enroll(db_session, email_sequence, lead))
        assert row == scheduler_row

    def test_a_slot_failure_never_fails_the_enrollment(
            self, db_session, email_sequence, lead, scheduler_row, model_on, monkeypatch,
            caplog):
        def boom(*_a, **_k):
            raise RuntimeError(f"synthetic failure naming {lead.email}")

        monkeypatch.setattr(lead_send_slot, "propose", boom)
        with caplog.at_level(logging.DEBUG):
            row = _row(_enroll(db_session, email_sequence, lead))
        assert row == scheduler_row
        assert lead.email not in caplog.text and "RuntimeError" in caplog.text

    def test_with_best_time_scheduling_off_the_model_is_not_asked(
            self, db_session, email_sequence, lead, gmail_account, model_on, fake_claude,
            monkeypatch):
        monkeypatch.setattr(send_time, "enabled", lambda _s: False)
        _script(fake_claude, INSIDE)
        msg = _enroll(db_session, email_sequence, lead)
        assert _slot_calls(fake_claude) == 0
        assert _utc(msg.scheduled_at) != _local("2026-08-11T10:45")

    def test_the_floor_handed_to_the_model_is_the_steps_earliest_time(
            self, db_session, email_sequence, lead, gmail_account, model_on, monkeypatch):
        seen = {}
        real = lead_send_slot.propose

        def spy(session, strategy, a_lead, channel, earliest, **kw):
            seen.update(kw, earliest=earliest, strategy=strategy.id, lead=a_lead.id)
            return real(session, strategy, a_lead, channel, earliest, **{**kw,
                                                                         "use_model": False})

        monkeypatch.setattr(lead_send_slot, "propose", spy)
        _enroll(db_session, email_sequence, lead)
        assert seen["earliest"] == engine.next_window_slot(EARLIEST, engine.lead_timezone(lead))
        assert seen["step_no"] == 1 and seen["use_model"] is True
        assert seen["strategy"] == email_sequence.strategy_id and seen["lead"] == lead.id

    def test_a_message_no_longer_scheduled_is_not_moved(
            self, db_session, email_sequence, lead, gmail_account, model_on, fake_claude):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(engine, "_apply_model_slot", lambda *_a, **_k: None)
            msg = _enroll(db_session, email_sequence, lead)
        queued_for = msg.scheduled_at
        msg.status = m.MessageStatus.SENDING
        db_session.commit()
        _script(fake_claude, INSIDE)
        engine._apply_model_slot(db_session, email_sequence, lead, msg, "email",
                                 EARLIEST, EARLIEST)
        db_session.expire_all()
        assert msg.scheduled_at == queued_for and msg.status == m.MessageStatus.SENDING


def test_the_wiring_writes_one_column_and_consults_no_gate():
    """R-L1: nothing here can release, hold, cancel or send a message."""
    tree = ast.parse(inspect.getsource(engine._apply_model_slot))
    values = [kw.arg for node in ast.walk(tree)
              if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "values"
              for kw in node.keywords]
    assert values == ["scheduled_at"]
    called = {node.func.attr for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert called <= {"model_enabled", "propose", "execute", "values", "where", "is_",
                      "execution_options", "commit", "refresh", "rollback", "warning"}
