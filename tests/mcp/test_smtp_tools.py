"""Connector SMTP mailbox tools: every tool's SUCCESS path, plus tenancy,
scope and audit for the four writes.

The first tests of these tools exercised refusals only, so handlers that
crashed on success (`ctx.call.user`, a mis-called `audit`) shipped. Each test
here therefore calls the tool as its owner and reads the result. No SMTP
connection is opened: `SmtpChannel.health_check` is patched (R-S6).
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.crypto import encrypt
from app.db import models as m
from app.mcp.tools import smtp_accounts as smtp_tools
from app.services import custom_smtp_service as svc
from app.services.smtp_channel import SmtpChannel
from tests.mcp.conftest import call_tool, data, error_text, list_tools, mcp_token
from tests.mcp.test_write_tools import MCP_HEADERS

WRITE = "leadpilot:read leadpilot:write"
NEW = {"email_address": "new@leadpilot.dev", "smtp_host": "smtp.leadpilot.dev",
       "smtp_username": "new@leadpilot.dev", "smtp_password": "not-a-real-secret"}


def _mailbox(db, user, email, *, active=True) -> m.CustomSmtpAccount:
    row = m.CustomSmtpAccount(
        user_id=user.id, email_address=email, smtp_host="smtp.leadpilot.dev",
        smtp_port=587, smtp_username=email,
        smtp_password_ciphertext=encrypt("not-a-real-secret"),
        use_tls=True, daily_limit=25, is_active=active)
    db.add(row)
    db.commit()
    return row


@pytest.fixture()
def boxes(world, db_session):
    return {"live": _mailbox(db_session, world.me, "live@leadpilot.dev"),
            "paused": _mailbox(db_session, world.me, "paused@leadpilot.dev", active=False),
            "theirs": _mailbox(db_session, world.other, "theirs@leadpilot.dev")}


def _audits(db, tool):
    db.expire_all()
    return db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == f"mcp.{tool}")).scalars().all()


def _row(db, account_id) -> m.CustomSmtpAccount:
    db.expire_all()
    return db.get(m.CustomSmtpAccount, account_id)


def test_write_tools_are_registered_destructive_and_scope_challenged(world):
    tools = {t.name: t for t in list_tools(world.me).tools}
    for name in smtp_tools.WRITE_TOOLS:
        hints = tools[name].annotations
        assert hints.destructive_hint is True and hints.read_only_hint is False, name
        assert hints.title == tools[name].title, name
    for name in ("list_smtp_accounts", *smtp_tools.WRITE_TOOLS):
        assert "history" not in tools[name].description, name
        assert "cannot be undone" not in tools[name].description.lower(), name


def test_list_shows_paused_mailboxes_and_only_mine(world, boxes):
    out = data(call_tool(world.me, "list_smtp_accounts"))
    by_email = {a["email_address"]: a for a in out["accounts"]}
    assert set(by_email) == {"live@leadpilot.dev", "paused@leadpilot.dev"}
    assert by_email["live@leadpilot.dev"]["is_active"] is True
    assert by_email["paused@leadpilot.dev"]["is_active"] is False
    assert by_email["paused@leadpilot.dev"]["id"] == str(boxes["paused"].id)
    assert out["count"] == 2 and out["active_count"] == 1
    assert by_email["live@leadpilot.dev"]["sends_today"] == 0
    assert "password" not in str(out).lower()


def test_send_path_listing_stays_active_only(world, boxes, db_session):
    """The send path picks from list_accounts(); the opt-in must not leak in."""
    assert [a.id for a in svc.list_accounts(db_session, world.me.id)] == [boxes["live"].id]
    assert {a.id for a in svc.list_accounts(db_session, world.me.id, include_inactive=True)} \
        == {boxes["live"].id, boxes["paused"].id}


def test_add_creates_one_mailbox_and_one_audit_row(world, db_session):
    out = data(call_tool(world.me, "add_smtp_account", NEW, scope=WRITE))
    row = _row(db_session, __import__("uuid").UUID(out["id"]))
    assert row.user_id == world.me.id and row.is_active is True
    assert row.smtp_password_ciphertext != NEW["smtp_password"]
    audits = _audits(db_session, "add_smtp_account")
    assert len(audits) == 1 and audits[0].target_id == out["id"]
    assert audits[0].details_json["outcome"] == "added"
    assert audits[0].details_json["actor_channel"] == "mcp"
    assert NEW["smtp_password"] not in str(audits[0].details_json)


def test_test_reports_ok_without_a_real_connection(world, boxes, db_session, monkeypatch):
    monkeypatch.setattr(SmtpChannel, "health_check", lambda self: True)
    out = data(call_tool(world.me, "test_smtp_account",
                         {"account_id": str(boxes["live"].id)}, scope=WRITE))
    assert out["ok"] is True
    assert [a.details_json["outcome"] for a in _audits(db_session, "test_smtp_account")] \
        == ["ok"]
    monkeypatch.setattr(SmtpChannel, "health_check", lambda self: False)
    assert "connection failed" in error_text(call_tool(
        world.me, "test_smtp_account", {"account_id": str(boxes["live"].id)}, scope=WRITE))
    assert len(_audits(db_session, "test_smtp_account")) == 2


def test_test_names_the_reason_and_audits_the_code_only(world, boxes, db_session,
                                                        monkeypatch):
    """The server's own text, the username and the password appear in neither."""
    import smtplib
    from unittest.mock import MagicMock

    raw = b"5.7.8 RAWSERVERTEXT not accepted for live@leadpilot.dev"
    conn = MagicMock()
    conn.__enter__.return_value.login.side_effect = smtplib.SMTPAuthenticationError(535, raw)
    monkeypatch.setattr(smtplib, "SMTP", lambda *args, **kwargs: conn)
    message = error_text(call_tool(
        world.me, "test_smtp_account", {"account_id": str(boxes["live"].id)}, scope=WRITE))
    assert "credentials_rejected" in message and "535" in message
    assert "app-specific password" in message
    (row,) = _audits(db_session, "test_smtp_account")
    assert row.details_json["outcome"] == "failed"
    assert row.details_json["detail"] == "reason=credentials_rejected smtp_code=535"
    for secret in ("RAWSERVERTEXT", "not-a-real-secret", "live@leadpilot.dev"):
        assert secret not in message and secret not in str(row.details_json)
    assert _row(db_session, boxes["live"].id).is_active is True     # a test changes nothing


def test_update_status_resumes_a_paused_mailbox(world, boxes, db_session):
    out = data(call_tool(world.me, "update_smtp_account_status",
                         {"account_id": str(boxes["paused"].id), "is_active": True},
                         scope=WRITE))
    assert out["is_active"] is True and out["status"] == "resumed"
    assert _row(db_session, boxes["paused"].id).is_active is True
    audits = _audits(db_session, "update_smtp_account_status")
    assert [a.details_json["outcome"] for a in audits] == ["resumed"]


def test_delete_deactivates_and_keeps_the_row(world, boxes, db_session):
    out = data(call_tool(world.me, "delete_smtp_account",
                         {"account_id": str(boxes["live"].id)}, scope=WRITE))
    assert out["is_active"] is False and out["status"] == "deactivated"
    assert _row(db_session, boxes["live"].id).is_active is False     # row kept
    assert [a.details_json["outcome"] for a in _audits(db_session, "delete_smtp_account")] \
        == ["deactivated"]
    listed = data(call_tool(world.me, "list_smtp_accounts"))
    assert str(boxes["live"].id) in {a["id"] for a in listed["accounts"]}


WRITE_CALLS = [("test_smtp_account", {}), ("delete_smtp_account", {}),
               ("update_smtp_account_status", {"is_active": False})]


@pytest.mark.parametrize("tool,extra", WRITE_CALLS)
def test_another_accounts_mailbox_is_not_found_and_untouched(world, boxes, db_session,
                                                             monkeypatch, tool, extra):
    monkeypatch.setattr(SmtpChannel, "health_check", lambda self: pytest.fail("connected"))
    text = error_text(call_tool(world.me, tool,
                                {"account_id": str(boxes["theirs"].id), **extra},
                                scope=WRITE))
    assert "SMTP account not found" in text
    assert _row(db_session, boxes["theirs"].id).is_active is True
    assert [a.details_json["outcome"] for a in _audits(db_session, tool)] == ["refused_404"]


@pytest.mark.parametrize("tool,extra", [("add_smtp_account", NEW), *WRITE_CALLS])
def test_a_read_only_token_is_refused_and_changes_nothing(world, boxes, db_session,
                                                          monkeypatch, tool, extra):
    monkeypatch.setattr(SmtpChannel, "health_check", lambda self: pytest.fail("connected"))
    args = extra if tool == "add_smtp_account" else {
        "account_id": str(boxes["live"].id), **extra}
    assert "leadpilot:write" in error_text(call_tool(world.me, tool, args))
    assert _row(db_session, boxes["live"].id).is_active is True
    assert db_session.query(m.CustomSmtpAccount).filter_by(user_id=world.me.id).count() == 2


def test_http_scope_challenge_covers_the_smtp_writes(client, world, boxes):
    for tool in sorted(smtp_tools.WRITE_TOOLS):
        r = client.post("/mcp", headers={**MCP_HEADERS,
                                         "Authorization": f"Bearer {mcp_token(world.me)}"},
                        json={"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                              "params": {"name": tool, "arguments": {}}})
        assert r.status_code == 403, tool
        assert 'error="insufficient_scope"' in r.headers["www-authenticate"], tool
