"""The five SMTP-account connector tools, driven through the real server.

What must hold:

1. Each tool actually RUNS. The merged version reached for `ctx.call.user`
   while `tool_call()` yields a `ToolCall` whose fields are exactly
   (db, user, token), so every one of the five raised AttributeError on
   every call -- a paying customer got a crash, not an answer. The only
   test that touched this module called `list_smtp_accounts` on a SUSPENDED
   account, which refuses inside `tool_call` before the tool body runs, so
   nothing covered the body (tests/mcp/test_read_tools.py).
2. `audit()` / `refused()` are keyword-only after `(call, tool)`; the merged
   version called them positionally with a user id, so even a tool that got
   past the first fault would have raised in the audit write.
3. The four write tools need `leadpilot:write`: both at the tool (`tool_call`)
   and in server.py's `all_write_tools` union, which builds the HTTP scope
   challenge. The union omitted this module entirely.
4. R-C4: another account's SMTP account is neither readable nor mutable.

Offline (R-G6): `SmtpChannel.health_check` opens a real socket, so every
test that reaches it stubs it. No test here connects to anything.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import custom_smtp_service as svc
from app.services.smtp_channel import SmtpChannel
from tests.mcp.conftest import call_tool, data, error_text, list_tools

WRITE = "leadpilot:read leadpilot:write"
SMTP_WRITE_TOOLS = ("add_smtp_account", "test_smtp_account",
                    "update_smtp_account_status", "delete_smtp_account",
                    "set_smtp_display_name", "set_smtp_daily_limit")


def _account(db, user, *, email="mailbox@example.com", host="smtp.example.com"):
    account = svc.add_account(
        session=db, user_id=user.id, email_address=email, smtp_host=host,
        smtp_port=587, smtp_username=email, smtp_password="synthetic-secret",
        display_name="Sales mailbox", use_tls=True, daily_limit=25,
    )
    db.commit()
    return account


def _audit(db, action):
    db.expire_all()
    return db.execute(select(m.SecurityAuditEvent)
                      .where(m.SecurityAuditEvent.action == action)).scalars().all()


@pytest.fixture()
def healthy(monkeypatch):
    """health_check succeeds without opening a socket (R-S6)."""
    monkeypatch.setattr(SmtpChannel, "health_check", lambda self: True)


@pytest.fixture()
def unhealthy(monkeypatch):
    monkeypatch.setattr(SmtpChannel, "health_check", lambda self: False)


# ---------------------------------------------------------------------------
# Each tool executes and returns
# ---------------------------------------------------------------------------


def test_list_smtp_accounts_returns_the_connected_mailboxes(world, db_session):
    """The regression test for `ctx.call.user`: before the fix this raised
    AttributeError instead of listing anything."""
    account = _account(db_session, world.me)

    out = data(call_tool(world.me, "list_smtp_accounts", {}))

    assert out["count"] == 1
    row = out["accounts"][0]
    assert row["id"] == str(account.id)
    assert row["email_address"] == "mailbox@example.com"
    assert row["smtp_host"] == "smtp.example.com"
    assert row["is_active"] is True
    assert row["sends_today"] == 0
    # The password must never leave the service layer in any form.
    assert not any("password" in k or "cipher" in k for k in row)


def test_add_smtp_account_stores_it_encrypted_and_audits(world, db_session):
    out = data(call_tool(world.me, "add_smtp_account", {
        "email_address": "new@example.com",
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_username": "new@example.com",
        "smtp_password": "synthetic-secret",
    }, scope=WRITE))

    assert out["status"] == "added"
    row = db_session.get(m.CustomSmtpAccount, __import__("uuid").UUID(out["id"]))
    assert row is not None and row.user_id == world.me.id
    assert row.is_active is True
    assert row.smtp_password_ciphertext != "synthetic-secret"

    events = _audit(db_session, "mcp.add_smtp_account")
    assert len(events) == 1
    assert events[0].details_json["actor_channel"] == "mcp"
    assert events[0].details_json["outcome"] == "added"
    assert events[0].target_id == out["id"]
    # R-S1 / CONN-AUDIT: the audit detail must not carry the credential.
    assert "synthetic-secret" not in str(events[0].details_json)


def test_add_beyond_the_account_cap_is_refused_and_audited(world, db_session,
                                                           monkeypatch):
    monkeypatch.setattr(svc, "MAX_ACCOUNTS", 1)
    _account(db_session, world.me)

    message = error_text(call_tool(world.me, "add_smtp_account", {
        "email_address": "second@example.com",
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_username": "second@example.com",
        "smtp_password": "synthetic-secret",
    }, scope=WRITE))

    assert "maximum 1 SMTP accounts" in message
    assert db_session.execute(
        select(m.CustomSmtpAccount).where(
            m.CustomSmtpAccount.email_address == "second@example.com")
    ).scalar_one_or_none() is None
    events = _audit(db_session, "mcp.add_smtp_account")
    assert [e.details_json["outcome"] for e in events] == ["refused_400"]


def test_test_smtp_account_reports_a_working_connection(world, db_session, healthy):
    account = _account(db_session, world.me)

    out = data(call_tool(world.me, "test_smtp_account",
                         {"account_id": str(account.id)}, scope=WRITE))

    assert out["ok"] is True
    events = _audit(db_session, "mcp.test_smtp_account")
    assert [e.details_json["outcome"] for e in events] == ["ok"]


def test_test_smtp_account_reports_a_failing_connection(world, db_session, unhealthy):
    account = _account(db_session, world.me)

    message = error_text(call_tool(world.me, "test_smtp_account",
                                   {"account_id": str(account.id)}, scope=WRITE))

    assert "SMTP connection failed" in message
    events = _audit(db_session, "mcp.test_smtp_account")
    assert [e.details_json["outcome"] for e in events] == ["failed"]


def test_update_smtp_account_status_pauses_and_resumes(world, db_session):
    account = _account(db_session, world.me)

    out = data(call_tool(world.me, "update_smtp_account_status",
                         {"account_id": str(account.id), "is_active": False},
                         scope=WRITE))

    assert out["status"] == "paused"
    db_session.expire_all()
    assert db_session.get(m.CustomSmtpAccount, account.id).is_active is False

    out = data(call_tool(world.me, "update_smtp_account_status",
                         {"account_id": str(account.id), "is_active": True},
                         scope=WRITE))

    assert out["status"] == "resumed"
    db_session.expire_all()
    assert db_session.get(m.CustomSmtpAccount, account.id).is_active is True
    assert [e.details_json["outcome"]
            for e in _audit(db_session, "mcp.update_smtp_account_status")] == [
        "paused", "resumed"]


def test_delete_smtp_account_removes_the_mailbox_and_keeps_the_row(world, db_session):
    """REQUIREMENT CHANGED (founder decision 2026-12-03, GAP-OUT-15,
    docs/features/inactive-mailboxes.md): removing a mailbox erases its stored
    password, hides it from its owner and cannot be undone by resuming it.
    This test was `test_delete_smtp_account_soft_deletes_the_row` and pinned
    status "deactivated" and a row that stayed listed. The row still SURVIVES
    -- history names a mailbox by `messages.sender_ref`."""
    account = _account(db_session, world.me)

    out = data(call_tool(world.me, "delete_smtp_account",
                         {"account_id": str(account.id)}, scope=WRITE))

    assert out["status"] == "removed"
    db_session.expire_all()
    row = db_session.get(m.CustomSmtpAccount, account.id)
    assert row is not None, "the row is kept for history"
    assert row.is_active is False
    assert row.smtp_password_ciphertext is None and row.removed_at is not None
    assert [e.details_json["outcome"]
            for e in _audit(db_session, "mcp.delete_smtp_account")] == ["removed"]
    # A removed mailbox is not listed to its owner any more.
    listed = data(call_tool(world.me, "list_smtp_accounts", {}))
    assert listed["count"] == 0 and listed["active_count"] == 0


@pytest.mark.parametrize("tool,args", [
    ("test_smtp_account", {}),
    ("update_smtp_account_status", {"is_active": False}),
    ("delete_smtp_account", {}),
])
def test_a_malformed_account_id_is_refused(world, tool, args):
    message = error_text(call_tool(world.me, tool,
                                   {"account_id": "not-a-uuid", **args}, scope=WRITE))
    assert "account_id" in message


# ---------------------------------------------------------------------------
# R-C4 tenant isolation
# ---------------------------------------------------------------------------


def test_another_accounts_mailbox_is_not_listed(world, db_session):
    _account(db_session, world.other, email="theirs@example.com")

    out = data(call_tool(world.me, "list_smtp_accounts", {}))

    assert out["count"] == 0


@pytest.mark.parametrize("tool,args", [
    ("test_smtp_account", {}),
    ("update_smtp_account_status", {"is_active": False}),
    ("delete_smtp_account", {}),
])
def test_another_accounts_mailbox_is_not_found_and_untouched(world, db_session,
                                                             healthy, tool, args):
    theirs = _account(db_session, world.other, email="theirs@example.com")

    message = error_text(call_tool(world.me, tool,
                                   {"account_id": str(theirs.id), **args},
                                   scope=WRITE))

    assert "not found" in message.lower()
    db_session.expire_all()
    row = db_session.get(m.CustomSmtpAccount, theirs.id)
    assert row is not None and row.is_active is True


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool,args", [
    ("add_smtp_account", {"email_address": "x@example.com",
                          "smtp_host": "smtp.example.com", "smtp_port": 587,
                          "smtp_username": "x@example.com",
                          "smtp_password": "synthetic-secret"}),
    ("test_smtp_account", {"account_id": "00000000-0000-0000-0000-000000000001"}),
    ("update_smtp_account_status",
     {"account_id": "00000000-0000-0000-0000-000000000001", "is_active": False}),
    ("delete_smtp_account", {"account_id": "00000000-0000-0000-0000-000000000001"}),
])
def test_a_read_only_token_cannot_call_a_write_tool(world, db_session, tool, args):
    message = error_text(call_tool(world.me, tool, args))

    assert "leadpilot:write" in message
    # Nothing was created by the refused add.
    assert db_session.execute(
        select(m.CustomSmtpAccount)).scalars().all() == []


def test_the_write_tools_are_declared_destructive(world):
    tools = {t.name: t for t in list_tools(world.me).tools}
    for name in SMTP_WRITE_TOOLS:
        annotations = tools[name].annotations
        assert annotations.destructive_hint is True, name
        assert annotations.read_only_hint is not True, name


def test_the_scope_challenge_covers_this_module():
    """server.py builds the scope challenge from a hand-written union of each
    module's WRITE_TOOLS, and smtp_accounts.WRITE_TOOLS was absent from it, so
    a read-scoped token got no leadpilot:write challenge for any of the four.
    Assert the module declares them AND that the union names the module."""
    import inspect

    from app.mcp import server as mcp_server
    from app.mcp.tools import smtp_accounts

    assert set(SMTP_WRITE_TOOLS) == set(smtp_accounts.WRITE_TOOLS)

    source = inspect.getsource(mcp_server.running.__wrapped__)
    union = source.split("all_write_tools")[1].split(")")[0]
    assert "smtp_accounts.WRITE_TOOLS" in union, (
        "smtp_accounts.WRITE_TOOLS is missing from server.py's all_write_tools union")
