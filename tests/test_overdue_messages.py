"""Overdue emails: the list, and giving them a new time
(docs/features/overdue-reschedule.md).

The list must be the messages the Overdue numbers count, and moving them must
change their time and nothing that decides whether they may go out. Service
tests pin the clock (M-69); route tests use times days away from it.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import daily_send_approval, overdue_messages, send_queue_state, workspaces
from tests.conftest import auth_headers
from tests.test_analytics_overview import (
    _account,
    _campaign,
    _enroll,
    _lead,
    _message,
    _sequence,
)

NOW = datetime(2026, 12, 2, 18, 10, tzinfo=timezone.utc)
START = NOW + timedelta(days=1)
LATE = timedelta(hours=5)


def _queue(db, strategy, *, at, n=1, error=None, enrollment=m.EnrollmentStatus.ACTIVE,
           sequence=m.SequenceStatus.ACTIVE, status=m.MessageStatus.SCHEDULED) -> list[m.Message]:
    """`n` messages, one minute apart, the first at `at`."""
    seq = _sequence(db, strategy, status=sequence)
    out = []
    for i in range(n):
        lead = _lead(db, strategy)
        _enroll(db, seq, lead, status=enrollment)
        out.append(_message(db, seq, lead, status=status, error=error,
                            scheduled_at=at + timedelta(minutes=i)))
    db.commit()
    return out


@pytest.fixture()
def owner(db_session, test_user):
    return test_user


@pytest.fixture()
def campaign(db_session, owner):
    return _campaign(db_session, owner, "Outbound")


@pytest.fixture()
def stranger(db_session):
    return _account(db_session, "other@leadpilot.dev", tz="UTC")


def _list(db, user, **kw):
    return overdue_messages.list_overdue(db, user.id, now=NOW, **kw)


def _move(db, user, **kw):
    return overdue_messages.reschedule(db, user.id, now=NOW, **{"start_at": START, **kw})


def _counted(db, user, now=NOW) -> int:
    return sum(send_queue_state.merged(channels).overdue
               for channels in send_queue_state.read(db, user.id, now).values())


def _time(db, message) -> datetime:
    db.refresh(message)
    return message.scheduled_at.replace(tzinfo=timezone.utc)


def _ids(listing) -> list[str]:
    return [item["message_id"] for item in listing["items"]]


class TestTheList:
    def test_it_is_what_the_overdue_numbers_count(self, db_session, owner, campaign):
        db = db_session
        late = _queue(db, campaign, at=NOW - LATE, n=3)
        _queue(db, campaign, at=NOW - timedelta(minutes=5))                        # one round
        _queue(db, campaign, at=NOW + LATE)                                        # planned
        _queue(db, campaign, at=NOW - LATE, enrollment=m.EnrollmentStatus.PAUSED)
        _queue(db, campaign, at=NOW - LATE, enrollment=m.EnrollmentStatus.STOPPED)
        _queue(db, campaign, at=NOW - LATE, sequence=m.SequenceStatus.PAUSED)
        _queue(db, campaign, at=NOW - LATE, error=f"{daily_send_approval.ERROR_PREFIX}waiting")
        _queue(db, campaign, at=NOW - LATE, status=m.MessageStatus.SENT)
        _queue(db, _campaign(db, owner, "Paused", state="paused_manual"), at=NOW - LATE)
        # A message with no enrollment row still counts as due (outer join).
        seq = _sequence(db, campaign)
        orphan = _message(db, seq, _lead(db, campaign), status=m.MessageStatus.SCHEDULED,
                          scheduled_at=NOW - timedelta(hours=1, minutes=30))
        db.commit()
        listing = _list(db, owner)
        assert _ids(listing) == [str(x.id) for x in (*late, orphan)]
        assert listing["total"] == _counted(db, owner) == 4
        assert listing["next_sweep_at"] == "2026-12-02T18:34:00+00:00"

    def test_mail_todays_approval_does_not_cover_is_not_overdue(self, db_session, owner,
                                                               campaign, monkeypatch):
        _queue(db_session, campaign, at=NOW - LATE)
        monkeypatch.setattr(send_queue_state, "approval_held_channels",
                            lambda *_a: frozenset({"email"}))
        assert _list(db_session, owner)["total"] == _counted(db_session, owner) == 0

    def test_pages_and_the_strategy_filter(self, db_session, owner, campaign):
        first = _queue(db_session, campaign, at=NOW - LATE, n=3)
        other = _campaign(db_session, owner, "Second product")
        second, = _queue(db_session, other, at=NOW - timedelta(hours=9))
        page = _list(db_session, owner, limit=2, offset=1)
        assert _ids(page) == [str(first[0].id), str(first[1].id)]
        assert (page["total"], page["limit"], page["offset"]) == (4, 2, 1)
        only = _list(db_session, owner, strategy_id=other.id)
        assert _ids(only) == [str(second.id)] and only["total"] == 1

    def test_the_fields_of_one_row(self, client, db_session, campaign):
        message, = _queue(db_session, campaign, at=NOW - LATE)
        lead = db_session.get(m.Lead, message.lead_id)
        answer = client.get("/overdue-messages")
        assert answer.status_code == 200
        row, = answer.json()["items"]
        assert row == {
            "message_id": str(message.id), "lead_id": str(lead.id), "lead_name": lead.full_name,
            "lead_email": lead.email, "company": None, "strategy_id": str(campaign.id),
            "strategy_name": "Outbound", "sequence_id": str(message.sequence_id),
            "sequence_name": "Outreach", "channel": "email", "step_no": 1, "subject": None,
            "scheduled_at": (NOW - LATE).isoformat()}


class TestMoving:
    def test_the_oldest_goes_first_and_each_next_one_later(self, db_session, owner, campaign):
        rows = _queue(db_session, campaign, at=NOW - LATE, n=3)
        result = _move(db_session, owner, message_ids=[r.id for r in reversed(rows)],
                       spacing_minutes=7)
        assert result == {"rescheduled": 3, "skipped": 0, "remaining": 0,
                          "first_at": START.isoformat(),
                          "last_at": (START + timedelta(minutes=14)).isoformat()}
        assert [_time(db_session, r) for r in rows] == [
            START + timedelta(minutes=7 * i) for i in range(3)]

    def test_another_offset_is_the_same_moment(self, db_session, owner, campaign):
        row, = _queue(db_session, campaign, at=NOW - LATE)
        _move(db_session, owner, all_overdue=True,
              start_at=START.astimezone(timezone(timedelta(hours=-6))))
        assert _time(db_session, row) == START

    def test_all_overdue_takes_the_oldest_and_says_what_is_left(self, db_session, owner,
                                                                campaign, monkeypatch):
        monkeypatch.setattr(overdue_messages, "MAX_PER_CALL", 2)
        rows = _queue(db_session, campaign, at=NOW - LATE, n=3)
        other = _campaign(db_session, owner, "Second product")
        _queue(db_session, other, at=NOW - timedelta(hours=9))
        result = _move(db_session, owner, all_overdue=True, strategy_id=campaign.id)
        assert (result["rescheduled"], result["skipped"], result["remaining"]) == (2, 0, 1)
        assert _ids(_list(db_session, owner, strategy_id=campaign.id)) == [str(rows[2].id)]

    def test_only_overdue_ids_move_and_the_rest_are_counted(self, db_session, owner, campaign,
                                                            stranger):
        late, = _queue(db_session, campaign, at=NOW - LATE)
        planned, = _queue(db_session, campaign, at=NOW + LATE)
        sent, = _queue(db_session, campaign, at=NOW - LATE, status=m.MessageStatus.SENT)
        theirs, = _queue(db_session, _campaign(db_session, stranger, "Theirs"), at=NOW - LATE)
        result = _move(db_session, owner, message_ids=[
            late.id, late.id, planned.id, sent.id, theirs.id, uuid.uuid4()])
        assert (result["rescheduled"], result["skipped"]) == (1, 4)
        assert _time(db_session, planned) == NOW + LATE
        assert _time(db_session, sent) == _time(db_session, theirs) == NOW - LATE
        assert sent.status is m.MessageStatus.SENT

    def test_nothing_to_move_is_not_an_error(self, db_session, owner, campaign):
        assert _move(db_session, owner, all_overdue=True) == {
            "rescheduled": 0, "skipped": 0, "remaining": 0, "first_at": None, "last_at": None}

    @pytest.mark.parametrize("change", [
        {"status": m.MessageStatus.SENDING}, {"scheduled_at": NOW + timedelta(hours=3)}])
    def test_a_message_the_worker_took_meanwhile_is_left_alone(self, db_session, owner, campaign,
                                                               monkeypatch, change):
        """Between the read and the UPDATE: claimed, or put off."""
        row, = _queue(db_session, campaign, at=NOW - LATE)
        real = overdue_messages._move

        def _worker_first(db, *args):
            db.execute(m.Message.__table__.update().where(m.Message.id == row.id).values(**change))
            return real(db, *args)

        monkeypatch.setattr(overdue_messages, "_move", _worker_first)
        result = _move(db_session, owner, all_overdue=True)
        assert (result["rescheduled"], result["skipped"], result["first_at"]) == (0, 1, None)
        assert _time(db_session, row) == change.get("scheduled_at", NOW - LATE)
        assert db_session.query(m.ComplianceAuditLog).count() == 0

    def test_it_is_audited_and_is_not_a_refused_send(self, db_session, owner, campaign):
        row, = _queue(db_session, campaign, at=NOW - LATE)
        _move(db_session, owner, all_overdue=True)
        audit, = db_session.query(m.ComplianceAuditLog).all()
        assert (audit.decision, audit.message_id) == ("overdue_rescheduled", row.id)
        assert len(audit.decision) <= 30                      # String(30) on PostgreSQL (M-100)
        assert audit.user_id is None, "the audit panel counts an account's rows as refusals"
        assert audit.checks_json == {"account_id": str(owner.id), "actor_id": str(owner.id),
                                     "from": (NOW - LATE).isoformat(), "to": START.isoformat()}

    @pytest.mark.parametrize("error,kept", [
        (None, None),
        ("copy_unrendered_placeholder: [company]", None),
        ("no sending account: none is connected", None),
        ("unsubscribe_check_failed: no answer (attempt 2)", None),
        # A mailbox's open failures are counted from this text.
        ("smtp send failed: timed out", "smtp send failed: timed out"),
        ("send window: outside this person's hours", "send window: outside this person's hours")])
    def test_a_moved_message_waits_for_its_time_and_not_for_a_person(
            self, db_session, owner, campaign, error, kept):
        row, = _queue(db_session, campaign, at=NOW - LATE, error=error)
        row.body = "the stored words"
        db_session.commit()
        _move(db_session, owner, all_overdue=True)
        db_session.refresh(row)
        assert (row.error, row.body, row.status) == (
            kept, "the stored words", m.MessageStatus.SCHEDULED)
        queue = send_queue_state.merged(
            send_queue_state.read(db_session, owner.id, NOW)[campaign.id])
        assert (queue.overdue, queue.held.total()) == (0, 0)
        assert queue.planned + queue.put_off.total() == 1


class TestRefusals:
    @pytest.mark.parametrize("start", [
        START.replace(tzinfo=None), NOW - timedelta(minutes=2), NOW + timedelta(days=91),
        datetime.min.replace(tzinfo=timezone(timedelta(hours=5))),
        datetime.max.replace(tzinfo=timezone(timedelta(hours=-5)))])
    def test_a_start_that_cannot_be_used(self, db_session, owner, campaign, start):
        row, = _queue(db_session, campaign, at=NOW - LATE)
        with pytest.raises(overdue_messages.OverdueError) as refused:
            _move(db_session, owner, all_overdue=True, start_at=start)
        assert (refused.value.status, refused.value.code) == (422, "reschedule_time_invalid")
        assert _time(db_session, row) == NOW - LATE

    def test_the_last_email_counts_too(self, db_session, owner, campaign):
        rows = _queue(db_session, campaign, at=NOW - LATE, n=2)
        edge = NOW + timedelta(days=90)
        with pytest.raises(overdue_messages.OverdueError, match="90 days"):
            _move(db_session, owner, all_overdue=True, start_at=edge)
        assert _time(db_session, rows[0]) == NOW - LATE
        assert _move(db_session, owner, message_ids=[rows[0].id],
                     start_at=edge)["rescheduled"] == 1

    def test_a_minute_in_the_past_is_forgiven(self, db_session, owner, campaign):
        _queue(db_session, campaign, at=NOW - LATE)
        result = _move(db_session, owner, all_overdue=True, start_at=NOW - timedelta(seconds=50))
        assert (result["rescheduled"], result["remaining"]) == (1, 0)


class TestRoutes:
    @staticmethod
    def _start(days=2) -> str:
        return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()

    def test_moving_everything(self, client, db_session, campaign):
        _queue(db_session, campaign, at=NOW - LATE)
        start = self._start()
        answer = client.post("/overdue-messages/reschedule",
                             json={"all_overdue": True, "start_at": start})
        assert answer.status_code == 200
        assert answer.json() == {"rescheduled": 1, "skipped": 0, "remaining": 0,
                                 "first_at": start, "last_at": start}
        assert client.get("/overdue-messages").json()["total"] == 0

    @pytest.mark.parametrize("choice", [{}, {"all_overdue": True, "message_ids": ["ID"]}])
    def test_both_or_neither_choice_is_refused(self, client, campaign, choice):
        if "message_ids" in choice:
            choice = {**choice, "message_ids": [str(uuid.uuid4())]}
        answer = client.post("/overdue-messages/reschedule",
                             json={"start_at": self._start(), **choice})
        assert answer.status_code == 422
        assert answer.json()["detail"]["error"] == "reschedule_selection_invalid"
        assert answer.json()["detail"]["message"]

    def test_a_time_without_an_offset_is_refused(self, client, campaign):
        answer = client.post("/overdue-messages/reschedule", json={
            "all_overdue": True, "start_at": "2027-01-04T09:00:00"})
        assert answer.status_code == 422
        assert answer.json()["detail"]["error"] == "reschedule_time_invalid"

    @pytest.mark.parametrize("extra", [
        {"spacing_minutes": 0}, {"spacing_minutes": 121}, {"send_now": True},
        {"message_ids": [], "all_overdue": False}])
    def test_the_body_is_checked(self, client, extra):
        assert client.post("/overdue-messages/reschedule", json={
            "all_overdue": True, "start_at": self._start(), **extra}).status_code == 422

    def test_another_account_sees_and_moves_nothing(self, client, db_session, campaign, stranger):
        row, = _queue(db_session, campaign, at=NOW - LATE)
        headers = auth_headers(stranger)
        assert client.get("/overdue-messages", headers=headers).json()["total"] == 0
        for body in ({"message_ids": [str(row.id)]}, {"all_overdue": True}):
            answer = client.post("/overdue-messages/reschedule", headers=headers,
                                 json={"start_at": self._start(), **body})
            assert (answer.status_code, answer.json()["rescheduled"]) == (200, 0)
        assert _time(db_session, row) == NOW - LATE

    def test_a_strategy_of_someone_else_is_not_found(self, client, db_session, campaign, stranger):
        theirs = _campaign(db_session, stranger, "Theirs")
        for strategy_id in (theirs.id, uuid.uuid4()):
            answers = (
                client.get("/overdue-messages", params={"strategy_id": str(strategy_id)}),
                client.post("/overdue-messages/reschedule", json={
                    "all_overdue": True, "start_at": self._start(),
                    "strategy_id": str(strategy_id)}))
            assert [a.status_code for a in answers] == [404, 404]
            assert {a.json()["detail"]["error"] for a in answers} == {"strategy_not_found"}

    def test_a_viewer_cannot_move_and_the_audit_names_the_sdr_who_did(
            self, client, db_session, campaign, owner):
        row, = _queue(db_session, campaign, at=NOW - LATE)
        ws = workspaces.personal_workspace(db_session, owner)
        body = {"all_overdue": True, "start_at": self._start()}
        for role, answer in (("viewer", 403), ("sdr", 200)):
            user = _account(db_session, f"{role}@leadpilot.dev")
            db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=role))
            db_session.commit()
            headers = {**auth_headers(user), "X-Workspace-Id": str(ws.id)}
            assert client.get("/overdue-messages", headers=headers).json()["total"] == 1
            assert _time(db_session, row) == NOW - LATE
            assert client.post("/overdue-messages/reschedule", headers=headers,
                               json=body).status_code == answer
        assert db_session.query(m.ComplianceAuditLog).one().checks_json["actor_id"] == str(user.id)

    def test_signed_out_is_refused(self, anon_client):
        assert anon_client.get("/overdue-messages").status_code == 401


@pytest.mark.parametrize("origin", [None, "reply_copilot"])
def test_a_send_task_queued_before_the_move_does_nothing(db_session, owner, campaign,
                                                         monkeypatch, origin):
    from app.workers import outreach_tasks as tasks

    row, = _queue(db_session, campaign, at=NOW - LATE)
    row.origin = origin
    db_session.commit()
    _move(db_session, owner, all_overdue=True, start_at=NOW + timedelta(hours=2))
    db_session.refresh(row)
    monkeypatch.setattr(tasks, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(db_session, "close", lambda: None)
    monkeypatch.setattr(tasks, "_now", lambda: NOW)
    monkeypatch.setattr(tasks, "send_message_impl", lambda *_a, **_k: pytest.fail("it was tried"))
    assert tasks.send_message.run(str(row.id)) == "not_due"


@pytest.mark.parametrize("ahead,result", [(5, "sent"), (6, "not_due")])
def test_an_approved_answer_goes_within_its_guard_and_not_once_moved(db_session, campaign,
                                                                     monkeypatch, ahead, result):
    from app.workers import outreach_tasks as tasks, reply_tasks

    row, = _queue(db_session, campaign, at=NOW + timedelta(minutes=ahead))
    row.origin = "reply_copilot"
    monkeypatch.setattr(tasks, "_now", lambda: NOW)
    monkeypatch.setattr(tasks, "send_message_impl", lambda *_a, **_k: "sent")
    assert tasks._moved_later(row) is (result == "not_due")
    assert reply_tasks.send_reply_draft_impl(db_session, row.id) == result


def test_an_email_moved_while_its_checks_run_is_not_sent(db_session, enrolled, fake_channel,
                                                         monkeypatch):
    from app.workers import outreach_tasks as tasks
    from tests.conftest import NOW as TODAY

    row = db_session.query(m.Message).filter_by(sequence_id=enrolled.id).first()

    def _owner_moves_it(*_a):                       # the last check before the claim
        db_session.execute(m.Message.__table__.update().where(m.Message.id == row.id)
                           .values(scheduled_at=TODAY + timedelta(hours=2)))
        db_session.commit()

    monkeypatch.setattr(tasks, "_wait_for_contact_gap", _owner_moves_it)
    assert tasks.send_message_impl(db_session, row.id, channel=fake_channel,
                                   now=TODAY) == "lost_claim_race"
    assert (fake_channel.sent, _time(db_session, row), row.status) == (
        [], TODAY + timedelta(hours=2), m.MessageStatus.SCHEDULED)
