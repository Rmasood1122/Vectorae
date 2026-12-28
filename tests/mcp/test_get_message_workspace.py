"""get_message reads every message list_messages can show.

`list_messages` takes a workspace_id and `get_message` did not, so each
message of a shared workspace could be listed and none could be read: the
connector answered "message not found" for an id it had just handed out, and
a workspace_id passed anyway was ignored without a word.
Spec: docs/features/dashboard-queue-truth.md section 6.
"""

from __future__ import annotations

import pytest

from app.db import models as m
from app.services import workspaces
from tests.mcp.conftest import call_tool, data, error_text


@pytest.fixture()
def shared(world, db_session):
    """`me` is an SDR in the other account's workspace."""
    ws = workspaces.personal_workspace(db_session, world.other)
    db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=world.me.id, role="sdr"))
    db_session.commit()
    return str(ws.id)


def test_a_message_listed_from_a_workspace_can_be_read(world, shared):
    listed = data(call_tool(world.me, "list_messages", {"workspace_id": shared}))["items"]
    assert len(listed) == 2

    for item in listed:
        out = data(call_tool(world.me, "get_message",
                             {"message_id": item["id"], "workspace_id": shared}))
        assert out["id"] == item["id"]
        assert out["untrusted_content"]["body"] == "body text"


def test_without_the_workspace_the_refusal_says_what_to_pass(world, shared):
    theirs = str(world.theirs.messages[0].id)
    text = error_text(call_tool(world.me, "get_message", {"message_id": theirs}))
    assert "message not found" in text
    assert "workspace_id" in text and "message_id" in text


def test_a_workspace_i_am_not_in_stays_closed(world, db_session):
    ws = workspaces.personal_workspace(db_session, world.other)
    text = error_text(call_tool(world.me, "get_message", {
        "message_id": str(world.theirs.messages[0].id), "workspace_id": str(ws.id)}))
    assert "workspace not found" in text


def test_a_workspace_id_does_not_open_a_third_accounts_message(world, shared):
    """The message must belong to the workspace that was named."""
    text = error_text(call_tool(world.me, "get_message", {
        "message_id": str(world.mine.messages[0].id), "workspace_id": shared}))
    assert "message not found" in text


@pytest.mark.parametrize("status", list(m.MessageStatus), ids=lambda s: s.value)
def test_every_status_can_be_listed_and_read(world, db_session, status):
    message = world.mine.messages[0]
    message.status = status
    message.subject = message.body = None
    db_session.commit()

    listed = data(call_tool(world.me, "list_messages", {"status": status.value}))["items"]
    assert str(message.id) in [item["id"] for item in listed]
    out = data(call_tool(world.me, "get_message", {"message_id": str(message.id)}))
    assert out["status"] == status.value
