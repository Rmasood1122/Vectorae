"""GET /interrupted-sends and the owner's two answers
(docs/features/interrupted-emails.md). The rules themselves are tested in
tests/test_interrupted_sends.py; this is who may use them and what is answered.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from app.db import models as m
from app.services import interrupted_sends as broken_off
from app.services import workspaces
from tests.conftest import auth_headers
from tests.test_interrupted_sends import _message, _stop


@pytest.fixture()
def stopped(db_session, enrolled):
    return _stop(db_session, _message(db_session, enrolled))


def _account(db, email):
    user = m.User(email=email, email_verified=True)
    db.add(user)
    db.commit()
    return user


def test_the_list_says_who_what_and_what_can_be_done(client, stopped):
    answer = client.get("/interrupted-sends")
    assert answer.status_code == 200
    body = answer.json()
    row, = body["items"]
    assert body["total"] == 1 and body["limit"] == broken_off.LIST_LIMIT
    assert (row["message_id"], row["state"]) == (str(stopped.id), "interrupted")
    assert row["can_mark_went_out"] and row["can_send_again"]
    assert "Sent folder" in row["explanation"]


def test_nothing_interrupted_is_an_empty_list(client, enrolled):
    assert client.get("/interrupted-sends").json()["items"] == []


def test_it_went_out_marks_it_sent_and_leaves_the_list(client, db_session, stopped):
    answer = client.post(f"/interrupted-sends/{stopped.id}/went-out")
    assert (answer.status_code, answer.json()["status"]) == (200, "sent")
    db_session.refresh(stopped)
    assert stopped.status is m.MessageStatus.SENT
    assert client.get("/interrupted-sends").json()["total"] == 0


def test_send_again_puts_it_back_in_the_queue(client, db_session, stopped):
    answer = client.post(f"/interrupted-sends/{stopped.id}/send-again")
    assert (answer.status_code, answer.json()["status"]) == (200, "scheduled")
    db_session.refresh(stopped)
    assert stopped.status is m.MessageStatus.SCHEDULED and stopped.body


@pytest.mark.parametrize("answer", ["went-out", "send-again"])
def test_a_second_answer_is_refused_in_words(client, stopped, answer):
    assert client.post(f"/interrupted-sends/{stopped.id}/{answer}").status_code == 200
    again = client.post(f"/interrupted-sends/{stopped.id}/{answer}")
    assert again.status_code == 409
    assert again.json()["detail"]["error"] == "interrupted_send_not_open"
    assert again.json()["detail"]["message"]


@pytest.mark.parametrize("answer", ["went-out", "send-again"])
def test_another_accounts_email_is_not_found(client, db_session, stopped, answer):
    stranger = auth_headers(_account(db_session, "other@leadpilot.dev"))
    assert client.get("/interrupted-sends", headers=stranger).json()["total"] == 0
    theirs = client.post(f"/interrupted-sends/{stopped.id}/{answer}", headers=stranger)
    missing = client.post(f"/interrupted-sends/{uuid.uuid4()}/{answer}", headers=stranger)
    assert (theirs.status_code, missing.status_code) == (404, 404)
    assert theirs.json() == missing.json()                 # it says nothing about whose it is
    assert theirs.json()["detail"]["error"] == "interrupted_send_not_found"
    db_session.refresh(stopped)
    assert stopped.status is m.MessageStatus.SENDING


def test_a_viewer_reads_and_cannot_decide(client, db_session, stopped, test_user):
    ws = workspaces.personal_workspace(db_session, test_user)
    viewer = _account(db_session, "viewer@leadpilot.dev")
    db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=viewer.id, role="viewer"))
    db_session.commit()
    headers = {**auth_headers(viewer), "X-Workspace-Id": str(ws.id)}
    assert client.get("/interrupted-sends", headers=headers).json()["total"] == 1
    refused = client.post(f"/interrupted-sends/{stopped.id}/send-again", headers=headers)
    assert refused.status_code == 403


def test_signed_out_is_refused(anon_client):
    assert anon_client.get("/interrupted-sends").status_code == 401


def test_the_doctor_sends_people_to_the_page_and_names_no_one_mail_service(
        client, db_session, stopped):
    findings = client.get("/doctor").json()["findings"]
    found, = [f for f in findings if f["code"] == "messages_stuck_sending"]
    assert found["link"] == "/interrupted" and "Gmail" not in found["fix"]
    assert "Sent folder" in found["fix"]


def test_an_email_that_is_going_out_right_now_is_not_listed(client, db_session, enrolled):
    from datetime import datetime, timezone

    message = _message(db_session, enrolled)
    message.status = m.MessageStatus.SENDING
    message.updated_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    assert client.get("/interrupted-sends").json()["total"] == 0
    refused = client.post(f"/interrupted-sends/{message.id}/send-again")
    assert refused.status_code == 409
