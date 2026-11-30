"""`append_sequence_steps`: the tool's scope, tenancy, audit row and
registration. The success path reads the result and the stored rows (M-91);
the operation itself is covered in tests/test_sequence_append_steps.py."""

from __future__ import annotations

import inspect
import json

from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import sequence_admin
from app.mcp import server as mcp_server
from app.mcp.tools import sequence_ops
from tests.mcp.conftest import call_tool, data, error_text, list_tools

WRITE = "leadpilot:read leadpilot:write"
TOOL = "append_sequence_steps"
BRIEF = "Share one short customer story and ask whether a call next week suits."


def _step_nos(db, sequence) -> list[int]:
    db.expire_all()
    return sorted(db.execute(select(m.SequenceStep.step_no).where(
        m.SequenceStep.sequence_id == sequence.id)).scalars())


def _outcomes(db) -> list[str]:
    db.expire_all()
    return [row.details_json["outcome"] for row in db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == f"mcp.{TOOL}")).scalars()]


def _seed(db, sequence, count: int) -> None:
    db.add_all(m.SequenceStep(sequence_id=sequence.id, step_no=n, template="existing brief",
                              delay_days=3) for n in range(1, count + 1))
    db.commit()


def _args(sequence, count: int = 1, brief: str = BRIEF) -> dict:
    return {"sequence_id": str(sequence.id), "steps": [{"brief": brief, "delay_days": 4}] * count}


def test_it_appends_persists_and_writes_one_audit_row(world, db_session):
    """The fixture's sequence has SENT mail, which is the case that matters."""
    sequence = world.mine.sequence
    _seed(db_session, sequence, 3)
    db_session.add(m.SequenceEnrollment(sequence_id=sequence.id, lead_id=world.mine.leads[0].id,
                                        status=m.EnrollmentStatus.COMPLETED, current_step=3))
    db_session.commit()

    out = data(call_tool(world.me, TOOL, _args(sequence, 2), scope=WRITE))

    assert out["added_step_nos"] == [4, 5] and out["step_count"] == 5
    assert out["enrollments"]["completed_not_resumed"] == 1
    assert "1 completed" in out["summary"]
    assert _step_nos(db_session, sequence) == [1, 2, 3, 4, 5]
    stored = db_session.execute(select(m.SequenceStep).where(
        m.SequenceStep.sequence_id == sequence.id, m.SequenceStep.step_no == 4)).scalar_one()
    assert (stored.template, stored.delay_days) == (BRIEF, 4)
    assert _outcomes(db_session) == ["appended"]


def test_a_read_scoped_token_or_another_accounts_sequence_adds_nothing(world, db_session):
    assert "leadpilot:write" in error_text(call_tool(world.me, TOOL, _args(world.mine.sequence)))
    theirs = call_tool(world.me, TOOL, _args(world.theirs.sequence), scope=WRITE)
    assert "not found" in error_text(theirs)
    assert _step_nos(db_session, world.mine.sequence) == []
    assert _step_nos(db_session, world.theirs.sequence) == []


def test_a_refusal_is_audited_explained_and_adds_nothing(world, db_session):
    sequence = world.mine.sequence
    _seed(db_session, sequence, 4)
    over = error_text(call_tool(world.me, TOOL, _args(sequence, 2), scope=WRITE))
    assert "plan allows 5 sequence steps" in over
    blocked = _args(sequence, brief="Tell them results are guaranteed, act now.")
    assert "guaranteed" in error_text(call_tool(world.me, TOOL, blocked, scope=WRITE))
    assert _step_nos(db_session, sequence) == [1, 2, 3, 4]
    assert _outcomes(db_session) == ["refused", "refused"]


def test_it_is_a_write_tool_everywhere_a_write_tool_must_be(world):
    """M-89: the scope challenge is built from a hand-written union."""
    tool = {t.name: t for t in list_tools(world.me).tools}[TOOL]
    assert tool.annotations.destructive_hint is True
    assert tool.annotations.read_only_hint is not True
    assert TOOL in sequence_ops.WRITE_TOOLS
    union = inspect.getsource(mcp_server.running.__wrapped__).split("all_write_tools")[1]
    assert "sequence_ops.WRITE_TOOLS" in union.split(")")[0]


def test_another_accounts_sequence_reads_exactly_like_a_missing_one(world):
    """S-9: differing messages told a caller which sequence ids exist."""
    theirs = error_text(call_tool(world.me, TOOL, _args(world.theirs.sequence), scope=WRITE))
    missing = error_text(call_tool(world.me, TOOL, {
        **_args(world.mine.sequence), "sequence_id": "3f2b9c1e-0000-4000-8000-000000000000"},
        scope=WRITE))
    assert theirs == missing


def test_the_tool_shares_the_routes_brief_cap_and_rate_limit(world, db_session, monkeypatch):
    """S-7. One constant for the cap; one hourly bucket for route and tool."""
    tool = {t.name: t for t in list_tools(world.me).tools}[TOOL]
    assert f'"maxLength": {sequence_admin.STEP_BRIEF_MAX_CHARS}' in json.dumps(tool.input_schema)
    monkeypatch.setattr(settings, "RATE_LIMIT_CRM_WRITE", 1)
    data(call_tool(world.me, TOOL, _args(world.mine.sequence), scope=WRITE))
    assert "rate limit exceeded" in error_text(
        call_tool(world.me, TOOL, _args(world.mine.sequence), scope=WRITE))
    assert _step_nos(db_session, world.mine.sequence) == [1]
    assert _outcomes(db_session) == ["appended", "refused_429"]


def test_losing_a_race_for_the_step_number_is_an_audited_refusal(world, db_session, monkeypatch):
    real = sequence_admin.validate_step_channels

    def a_rival_takes_step_1_first(db, steps, **kwargs):
        real(db, steps, **kwargs)
        db.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=1,
                              template="the rival's step", delay_days=3))
        db.flush()

    monkeypatch.setattr(sequence_admin, "validate_step_channels", a_rival_takes_step_1_first)
    text = error_text(call_tool(world.me, TOOL, _args(world.mine.sequence), scope=WRITE))
    # The SDK prefixes every ToolError; a crash is that prefix and nothing else.
    assert "at the same moment" in text and not text.endswith(TOOL)
    assert _step_nos(db_session, world.mine.sequence) == []
    assert _outcomes(db_session) == ["refused"]
