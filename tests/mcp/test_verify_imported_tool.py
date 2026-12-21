"""The connector's verify_imported_leads_in_workspace tool
(docs/features/bulk-import-manual-verify.md, "Bulk action").

WHY THESE ARE SUCCESS-PATH TESTS (M-91): a tool whose only tests exercise a
refusal can crash on every success and stay green. Each write here reads the
result back and checks the one audit row it must write.

Offline and deterministic (R-G6): the two-tenant `world` fixture, no network.
"""

from __future__ import annotations

import uuid

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text_safe

WRITE = "leadpilot:read leadpilot:write"
TOOL = "verify_imported_leads_in_workspace"


def _ws(user) -> str:
    personal = next(w for w in data(call_tool(user, "list_workplaces", {}))["workplaces"]
                    if w["is_personal"])
    return personal["id"]


def _imported_lead(db_session, strategy, status=m.LeadStatus.FLAGGED):
    lead = m.Lead(strategy_id=strategy.id, source="bulk_import", status=status,
                  email=f"{uuid.uuid4().hex[:8]}@example.com", title="Owner")
    db_session.add(lead)
    db_session.commit()
    return lead


def test_a_preview_counts_and_changes_nothing(db_session, world):
    lead = _imported_lead(db_session, world.mine.strategy)

    out = data(call_tool(world.me, TOOL, {
        "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
        "dry_run": True}, scope=WRITE))

    assert out["dry_run"] is True
    assert out["eligible"] == 1
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED


def test_an_apply_verifies_the_leads_and_writes_one_audit_row_each(db_session, world):
    lead = _imported_lead(db_session, world.mine.strategy)
    _imported_lead(db_session, world.mine.strategy, m.LeadStatus.EMAIL_FOUND)

    out = data(call_tool(world.me, TOOL, {
        "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
        "dry_run": False, "reason": "uploaded and checked by me", "expected_count": 2},
        scope=WRITE))

    assert out["dry_run"] is False
    assert out["verified"] == 2
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED
    rows = db_session.query(m.ComplianceAuditLog).filter_by(
        decision="lead_bulk_verified").all()
    assert len(rows) == 2
    # The connector's own audit row (CONN-AUDIT) lands in security_audit_events.
    events = db_session.query(m.SecurityAuditEvent).filter_by(
        action=f"mcp.{TOOL}").all()
    assert len(events) == 1, "one audit event per apply"
    assert events[0].user_id == world.me.id


def test_an_apply_without_expected_count_is_refused_and_changes_nothing(db_session, world):
    lead = _imported_lead(db_session, world.mine.strategy)

    result = call_tool(world.me, TOOL, {
        "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
        "dry_run": False, "reason": "ok"}, scope=WRITE)

    assert "expected_count" in error_text_safe(result)
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED


def test_a_read_token_is_refused(db_session, world):
    _imported_lead(db_session, world.mine.strategy)

    result = call_tool(world.me, TOOL, {
        "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
        "dry_run": True})

    assert "permission" in error_text_safe(result).lower(), result


def test_another_tenants_strategy_is_refused(db_session, world):
    other_lead = m.Lead(strategy_id=world.theirs.strategy.id, source="bulk_import",
                        status=m.LeadStatus.FLAGGED, email="x@example.com", title="Owner")
    db_session.add(other_lead)
    db_session.commit()

    result = call_tool(world.me, TOOL, {
        "strategy_id": str(world.theirs.strategy.id), "workspace_id": _ws(world.me),
        "dry_run": False, "reason": "try", "expected_count": 1}, scope=WRITE)

    assert result.is_error, "another tenant's strategy must not be reachable"
    db_session.expire_all()
    assert db_session.get(m.Lead, other_lead.id).status is m.LeadStatus.FLAGGED
