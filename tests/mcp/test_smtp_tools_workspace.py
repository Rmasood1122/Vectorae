"""The mailbox tools act on the workspace they are TOLD to, and say which.

Before this they took no workspace at all: every call went to the signed-in
user's own account whatever workspace a browser had selected, so adding the
same mailboxes "to each of two workspaces" put both sets in one of them, and
nothing in any response said so (docs/features/smtp-tools-workspace.md).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.db import models as m
from app.mcp.tools import smtp_accounts as smtp_tools
from app.services import workspaces
from app.services.smtp_channel import SmtpChannel
from tests.mcp.conftest import call_tool, data, error_text, list_tools
from tests.mcp.test_smtp_tools import NEW, WRITE, _audits, _mailbox, _row

ALL_TOOLS = sorted({"list_smtp_accounts"} | smtp_tools.WRITE_TOOLS)


def _join(db, world, role: str) -> str:
    """`world.me` becomes a `role` member of `world.other`'s workspace."""
    ws = workspaces.personal_workspace(db, world.other)
    db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=world.me.id, role=role))
    db.commit()
    return str(ws.id)


@pytest.fixture()
def two(world, db_session):
    """A = my personal workspace, B = one I manage; one mailbox in each."""
    a = workspaces.personal_workspace(db_session, world.me)
    b = _join(db_session, world, "manager")
    return {"a": str(a.id), "b": b, "a_name": a.name,
            "a_box": _mailbox(db_session, world.me, "a@leadpilot.dev"),
            "b_box": _mailbox(db_session, world.other, "b@leadpilot.dev")}


def _listed(world, **args) -> dict:
    return data(call_tool(world.me, "list_smtp_accounts", args))


def _ids(out) -> set[str]:
    return {a["id"] for a in out["accounts"]}


def test_every_mailbox_tool_takes_a_workspace_id(world):
    tools = {t.name: t for t in list_tools(world.me).tools}
    for name in ALL_TOOLS:
        schema = tools[name].input_schema
        assert "workspace_id" in schema["properties"], name
        assert "workspace_id" not in schema.get("required", []), name


@pytest.mark.parametrize("target,elsewhere", [("a", "b"), ("b", "a")])
def test_a_mailbox_added_to_one_workspace_is_only_in_that_one(
        world, two, db_session, target, elsewhere):
    out = data(call_tool(world.me, "add_smtp_account",
                         {**NEW, "workspace_id": two[target]}, scope=WRITE))
    assert out["workspace_id"] == two[target] and out["workspace_defaulted"] is False
    here, there = (_listed(world, workspace_id=two[w]) for w in (target, elsewhere))
    assert out["id"] in _ids(here) and out["id"] not in _ids(there)
    assert {a["workspace_id"] for a in here["accounts"]} == {two[target]}
    assert {a["workspace_id"] for a in there["accounts"]} == {two[elsewhere]}
    # The web app lists by the workspace OWNER's id, so this is what it shows.
    owner = {"a": world.me, "b": world.other}[target]
    assert _row(db_session, uuid.UUID(out["id"])).user_id == owner.id


def test_adding_without_a_workspace_is_refused_when_there_is_a_choice(world, two, db_session):
    text = error_text(call_tool(world.me, "add_smtp_account", NEW, scope=WRITE))
    assert "workspace_id is required" in text and "Nothing was added" in text
    assert two["a"] in text and two["b"] in text
    assert NEW["smtp_password"] not in text
    assert db_session.query(m.CustomSmtpAccount).count() == 2
    audits = _audits(db_session, "add_smtp_account")
    assert [a.details_json["outcome"] for a in audits] == ["refused_422"]


def test_adding_with_one_workspace_defaults_and_says_so(world, db_session):
    out = data(call_tool(world.me, "add_smtp_account", NEW, scope=WRITE))
    mine = workspaces.personal_workspace(db_session, world.me)
    assert out["workspace_id"] == str(mine.id) and out["workspace_defaulted"] is True
    assert mine.name in out["summary"] and "no workspace_id was given" in out["summary"]


def test_listing_without_a_workspace_names_the_personal_one(world, two):
    out = _listed(world)
    assert _ids(out) == {str(two["a_box"].id)}
    assert out["workspace_id"] == two["a"] and out["workspace_defaulted"] is True
    assert two["a_name"] in out["summary"]


ID_TOOLS = [("test_smtp_account", {}), ("update_smtp_account_status", {"is_active": False}),
            ("set_smtp_display_name", {"display_name": "Dana Reyes"}),
            ("set_smtp_daily_limit", {"daily_limit": 10}),
            ("delete_smtp_account", {})]


@pytest.mark.parametrize("tool,extra", ID_TOOLS)
def test_a_mailbox_is_reached_only_through_its_own_workspace(
        world, two, db_session, monkeypatch, tool, extra):
    box = str(two["b_box"].id)
    monkeypatch.setattr(SmtpChannel, "health_check", lambda self: pytest.fail("connected"))
    for wrong in ({}, {"workspace_id": two["a"]}):
        text = error_text(call_tool(world.me, tool, {"account_id": box, **extra, **wrong},
                                    scope=WRITE))
        assert "SMTP account not found" in text and two["a_name"] in text
    assert _row(db_session, two["b_box"].id).is_active is True

    monkeypatch.setattr(SmtpChannel, "health_check", lambda self: True)
    out = data(call_tool(world.me, tool, {"account_id": box, **extra, "workspace_id": two["b"]},
                         scope=WRITE))
    assert out["workspace_id"] == two["b"] and out["workspace_defaulted"] is False
    # Logged as the member who did it, on the owner's data -- not as the owner.
    done = _audits(db_session, tool)[-1]
    assert (done.user_id, done.owner_user_id) == (world.me.id, world.other.id)


def test_add_and_delete_name_the_member_in_the_service_audit_too(world, two, db_session):
    added = data(call_tool(world.me, "add_smtp_account", {**NEW, "workspace_id": two["b"]},
                           scope=WRITE))
    data(call_tool(world.me, "delete_smtp_account",
                   {"account_id": added["id"], "workspace_id": two["b"]}, scope=WRITE))
    rows = db_session.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action.in_(["smtp_account.added", "smtp_account.removed"])
    )).scalars().all()
    assert len(rows) == 2
    assert {(r.user_id, r.owner_user_id) for r in rows} == {(world.me.id, world.other.id)}
    assert _row(db_session, uuid.UUID(added["id"])).removed_by_user_id == world.me.id


@pytest.mark.parametrize("role,tool,extra,allowed", [
    ("viewer", "update_smtp_account_status", {"is_active": False}, False),
    ("viewer", "delete_smtp_account", {}, False),
    ("sdr", "update_smtp_account_status", {"is_active": False}, True),
    ("sdr", "delete_smtp_account", {}, False),
])
def test_roles_match_the_web_app(world, db_session, role, tool, extra, allowed):
    ws = _join(db_session, world, role)
    box = _mailbox(db_session, world.other, "b@leadpilot.dev")
    result = call_tool(world.me, tool, {"account_id": str(box.id), "workspace_id": ws, **extra},
                       scope=WRITE)
    if allowed:
        assert data(result)["workspace_id"] == ws
    else:
        error_text(result)
        assert _row(db_session, box.id).is_active is True
    # A read is open to every member, as GET is in the web app.
    assert _ids(_listed(world, workspace_id=ws)) == {str(box.id)}


@pytest.mark.parametrize("tool,extra", [("list_smtp_accounts", {}), ("add_smtp_account", NEW)])
def test_a_workspace_i_am_not_in_does_not_exist(world, db_session, tool, extra):
    theirs = workspaces.personal_workspace(db_session, world.other)
    text = error_text(call_tool(world.me, tool, {**extra, "workspace_id": str(theirs.id)},
                                scope=WRITE))
    assert "workspace not found" in text
    assert db_session.query(m.CustomSmtpAccount).count() == 0
