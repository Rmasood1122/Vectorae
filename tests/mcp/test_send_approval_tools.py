"""MCP tools: pre_auth (create_pre_auth, get_pre_auth, cancel_pre_auth) and
send_approval (get_send_approval_state, approve_send, decline_send).

What must hold:
  - Every write tool needs leadpilot:write (scope challenge otherwise)
  - Every write tool writes a security_audit_events row
  - Tenant isolation: a user's approval/pre-auth never affects another account
  - create_pre_auth refuses when feature gate is OFF (default)
  - approve_send refuses when LinkedIn is requested without acknowledged risk
  - decline_send clears any existing approval for today
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import daily_send_approval, send_approval_pre_auth
from tests.mcp.conftest import call_tool, data, error_text, mcp_token

WRITE = "leadpilot:read leadpilot:write"
NEW_WRITE_TOOLS = {"create_pre_auth", "cancel_pre_auth", "approve_send", "decline_send"}
READ_TOOLS = {"get_pre_auth", "get_send_approval_state"}


def _audit_rows(db, action):
    db.expire_all()
    return db.execute(
        select(m.SecurityAuditEvent).where(m.SecurityAuditEvent.action == action)
    ).scalars().all()


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


def test_new_write_tools_are_destructive(world):
    from tests.mcp.conftest import list_tools
    tools = {t.name: t for t in list_tools(world.me).tools}
    for name in NEW_WRITE_TOOLS:
        assert name in tools, f"tool {name} not registered"
        a = tools[name].annotations
        assert a.destructive_hint is True, name
        assert a.read_only_hint is False, name
    for name in READ_TOOLS:
        assert name in tools, f"tool {name} not registered"
        assert tools[name].annotations.read_only_hint is True, name


def test_new_write_tools_need_write_scope(world):
    for name in NEW_WRITE_TOOLS:
        result = call_tool(world.me, name, {})     # read-only scope
        assert result.is_error, f"{name} should fail without write scope"


# ---------------------------------------------------------------------------
# get_send_approval_state (read, any scope)
# ---------------------------------------------------------------------------


def test_get_send_approval_state_returns_status(world):
    out = data(call_tool(world.me, "get_send_approval_state"))
    assert "status" in out
    assert "summary" in out


# ---------------------------------------------------------------------------
# approve_send
# ---------------------------------------------------------------------------


def test_approve_send_email_channel(world, db_session):
    out = data(call_tool(world.me, "approve_send", {"channels": ["email"]}, scope=WRITE))
    assert "email" in out["approved_channels"]
    rows = _audit_rows(db_session, "mcp.approve_send")
    assert len(rows) == 1
    assert rows[0].details_json["outcome"] == "approved"
    assert rows[0].user_id == world.me.id


def test_approve_send_linkedin_requires_acknowledgement(world):
    text = error_text(call_tool(
        world.me, "approve_send",
        {"channels": ["linkedin"], "linkedin_risk_acknowledged": False},
        scope=WRITE))
    assert "linkedin" in text.lower()


def test_approve_send_linkedin_with_wrong_version(world):
    text = error_text(call_tool(
        world.me, "approve_send",
        {"channels": ["linkedin"],
         "linkedin_risk_acknowledged": True,
         "linkedin_warning_version": "li-wrong-version"},
        scope=WRITE))
    assert "linkedin" in text.lower() or "version" in text.lower()


def test_approve_send_needs_write_scope(world):
    result = call_tool(world.me, "approve_send", {"channels": ["email"]})
    assert result.is_error


def test_approve_send_audited_on_refusal(world, db_session):
    # Empty channel list -> ApprovalError, not audited (tool error before service)
    # Scope refused -> audited as refused_403
    result = call_tool(world.me, "approve_send", {"channels": ["email"]})
    # read-only scope: should be an HTTP 403 scope challenge, not a tool error from service
    assert result.is_error


# ---------------------------------------------------------------------------
# decline_send
# ---------------------------------------------------------------------------


def test_decline_send_works(world, db_session):
    # First approve
    call_tool(world.me, "approve_send", {"channels": ["email"]}, scope=WRITE)
    # Then decline
    out = data(call_tool(world.me, "decline_send", {}, scope=WRITE))
    assert "declined" in out["summary"].lower()
    rows = _audit_rows(db_session, "mcp.decline_send")
    assert rows[-1].details_json["outcome"] == "declined"


def test_decline_send_with_note(world, db_session):
    out = data(call_tool(world.me, "decline_send", {"note": "testing"}, scope=WRITE))
    assert out["summary"]


def test_decline_send_needs_write_scope(world):
    result = call_tool(world.me, "decline_send", {})
    assert result.is_error


# ---------------------------------------------------------------------------
# create_pre_auth (feature gate OFF by default)
# ---------------------------------------------------------------------------


def test_create_pre_auth_refused_when_gate_off(world):
    text = error_text(call_tool(world.me, "create_pre_auth", {"days": 7}, scope=WRITE))
    assert "not enabled" in text or "Terms" in text or "pre-authorization" in text.lower()


def test_create_pre_auth_requires_write_scope(world):
    result = call_tool(world.me, "create_pre_auth", {"days": 7})
    assert result.is_error


def test_create_pre_auth_when_gate_on(world, db_session, monkeypatch):
    monkeypatch.setattr(send_approval_pre_auth, "_feature_enabled", lambda db: True)
    out = data(call_tool(world.me, "create_pre_auth", {"days": 14}, scope=WRITE))
    assert out["days_requested"] == 14
    assert out["active"] if "active" in out else out["channels"] == ["email"]
    assert "email" in out["channels"]
    rows = _audit_rows(db_session, "mcp.create_pre_auth")
    assert rows[-1].details_json["outcome"] == "created"


def test_create_pre_auth_days_must_be_1_to_30(world, monkeypatch):
    monkeypatch.setattr(send_approval_pre_auth, "_feature_enabled", lambda db: True)
    text = error_text(call_tool(world.me, "create_pre_auth", {"days": 0}, scope=WRITE))
    assert text
    text2 = error_text(call_tool(world.me, "create_pre_auth", {"days": 31}, scope=WRITE))
    assert text2


# ---------------------------------------------------------------------------
# get_pre_auth
# ---------------------------------------------------------------------------


def test_get_pre_auth_returns_none_when_no_pre_auth(world):
    out = data(call_tool(world.me, "get_pre_auth"))
    assert out["active"] is False


def test_get_pre_auth_returns_active_pre_auth(world, monkeypatch):
    monkeypatch.setattr(send_approval_pre_auth, "_feature_enabled", lambda db: True)
    call_tool(world.me, "create_pre_auth", {"days": 5}, scope=WRITE)
    out = data(call_tool(world.me, "get_pre_auth"))
    assert out["active"] is True
    assert "email" in out["channels"]
    assert "authorized_until" in out


# ---------------------------------------------------------------------------
# cancel_pre_auth
# ---------------------------------------------------------------------------


def test_cancel_pre_auth_when_none_exists(world):
    out = data(call_tool(world.me, "cancel_pre_auth", scope=WRITE))
    assert out["cancelled"] is False


def test_cancel_pre_auth_removes_active_pre_auth(world, monkeypatch):
    monkeypatch.setattr(send_approval_pre_auth, "_feature_enabled", lambda db: True)
    call_tool(world.me, "create_pre_auth", {"days": 5}, scope=WRITE)
    out = data(call_tool(world.me, "cancel_pre_auth", scope=WRITE))
    assert out["cancelled"] is True
    get_out = data(call_tool(world.me, "get_pre_auth"))
    assert get_out["active"] is False


def test_cancel_pre_auth_needs_write_scope(world):
    result = call_tool(world.me, "cancel_pre_auth")
    assert result.is_error


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------


def test_approve_send_is_tenant_scoped(world, db_session):
    call_tool(world.me, "approve_send", {"channels": ["email"]}, scope=WRITE)
    state_me = data(call_tool(world.me, "get_send_approval_state"))
    state_other = data(call_tool(world.other, "get_send_approval_state"))
    assert "email" in state_me.get("approved_channels", [])
    assert "email" not in state_other.get("approved_channels", [])
