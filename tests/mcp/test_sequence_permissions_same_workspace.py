"""Connector half of GAP-OUT-16, same-workspace tools (sequence_ops.py).

`tool_call()` gives these tools no `workspace_id` (none of them take one),
so it assumes the caller acts on their own data and defaults
`role`/`can_manage_sequences` to owner/True (app/mcp/context.py). But the
ownership check these tools use, `crm_service.owned_strategy` /
`_owned_sequence`, lets ANY workspace member through -- a tenant check
(R-C4), not an RBAC one -- so a team member signed in as themselves, acting
on the workspace OWNER's own sequence, kept that unconditional owner
default. Before this fix, a viewer or an un-granted sdr could call
`create_sequence`, `enroll_leads_in_sequence`, `update_step_brief`,
`delete_sequence`, `append_sequence_steps` or `approve_sequence` on another
account's sequence and it worked exactly as if they were the owner -- the
sequence-permissions work on the REST routes and the cross-workspace tools
(`tests/mcp/test_workspace_operations_tools.py::TestSequencePermissionsCrossWorkspace`)
never reached this module at all.

`approve_sequence` also called `crm_service.owned_sequence`, a function
that does not exist anywhere in `app/services/` -- every call raised
AttributeError before any role could be checked (the M-91 shape: a write
tool with no success-path test hides its defects behind one crash). Fixed
here alongside the permission gate.
"""

from __future__ import annotations

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text_safe

WRITE = "leadpilot:read leadpilot:write"


def _member(db_session, owner, *, role: str, can_manage: bool = False, tag: str):
    """A team member of `owner`'s personal workspace, signed in as
    themselves (no workspace_id -- these tools take none)."""
    from app.services import workspaces  # noqa: PLC0415

    ws = workspaces.personal_workspace(db_session, owner)  # created on first use
    person = m.User(email=f"{tag}@team.example", email_verified=True)
    db_session.add(person)
    db_session.flush()
    db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=person.id,
                                     role=role, can_manage_sequences=can_manage))
    db_session.commit()
    return person


def _verified(db_session, world):
    world.mine.strategy.status = m.StrategyStatus.VERIFIED
    db_session.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=1,
                                  template="brief", delay_days=0))
    db_session.commit()


def _audited_refusal(db_session, tool: str, actor):
    """These same-workspace tools never resolve call.user to the sequence's
    real owner (unlike the cross-workspace tools, which take an explicit
    workspace_id) -- out of scope here, reported not fixed: audit() writes
    owner_user_id=call.user.id, which for this code path is the actor
    themselves, not the account whose sequence they tried to touch. Only
    the refusal itself, and that it names the real actor, are this fix's
    job."""
    rows = db_session.query(m.SecurityAuditEvent).filter_by(
        action=f"mcp.{tool}").all()
    assert len(rows) == 1, rows
    assert rows[0].user_id == actor.id          # the real caller
    assert "refused" in rows[0].details_json["outcome"]


class TestCreateSequence:
    def test_ungranted_sdr_cannot_create_on_another_users_strategy(self, world, db_session):
        sdr = _member(db_session, world.me, role="sdr", tag="sdr-create")
        result = call_tool(sdr, "create_sequence", {
            "strategy_id": str(world.mine.strategy.id), "name": "Hijacked",
            "steps": [{"step_no": 1, "template": "hi", "delay_days": 0}]}, scope=WRITE)
        text = error_text_safe(result).lower()
        assert "owner" in text and "manager" in text, result
        assert db_session.query(m.Sequence).filter_by(name="Hijacked").count() == 0
        _audited_refusal(db_session, "create_sequence", sdr)

    def test_granted_sdr_can_create(self, world, db_session):
        sdr = _member(db_session, world.me, role="sdr", can_manage=True, tag="sdr-create-ok")
        out = data(call_tool(sdr, "create_sequence", {
            "strategy_id": str(world.mine.strategy.id), "name": "Granted",
            "steps": [{"step_no": 1, "template": "hi", "delay_days": 0}]}, scope=WRITE))
        assert out["name"] == "Granted", out

    def test_the_owner_is_unaffected(self, world):
        out = data(call_tool(world.me, "create_sequence", {
            "strategy_id": str(world.mine.strategy.id), "name": "Owner made this",
            "steps": [{"step_no": 1, "template": "hi", "delay_days": 0}]}, scope=WRITE))
        assert out["name"] == "Owner made this", out


class TestEnrollLeadsInSequence:
    def test_ungranted_viewer_cannot_enroll(self, world, db_session):
        _verified(db_session, world)
        viewer = _member(db_session, world.me, role="viewer", tag="viewer-enroll")
        result = call_tool(viewer, "enroll_leads_in_sequence",
                           {"sequence_id": str(world.mine.sequence.id)}, scope=WRITE)
        assert "owner" in error_text_safe(result).lower(), result
        assert db_session.query(m.SequenceEnrollment).filter_by(
            sequence_id=world.mine.sequence.id).count() == 0
        _audited_refusal(db_session, "enroll_leads_in_sequence", viewer)

    def test_granted_viewer_can_enroll(self, world, db_session):
        _verified(db_session, world)
        viewer = _member(db_session, world.me, role="viewer", can_manage=True,
                         tag="viewer-enroll-ok")
        out = data(call_tool(viewer, "enroll_leads_in_sequence",
                             {"sequence_id": str(world.mine.sequence.id)}, scope=WRITE))
        assert out["enrolled"] == 3, out


class TestUpdateStepBrief:
    def test_ungranted_sdr_cannot_edit_the_brief(self, world, db_session):
        db_session.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=1,
                                      template="original", delay_days=0))
        db_session.commit()
        sdr = _member(db_session, world.me, role="sdr", tag="sdr-brief")
        result = call_tool(sdr, "update_step_brief", {
            "sequence_id": str(world.mine.sequence.id), "step_no": 1,
            "brief": "a hijacked brief, long enough"}, scope=WRITE)
        assert "owner" in error_text_safe(result).lower(), result
        step = db_session.query(m.SequenceStep).filter_by(
            sequence_id=world.mine.sequence.id, step_no=1).one()
        assert step.template == "original"

    def test_granted_sdr_can_edit_the_brief(self, world, db_session):
        db_session.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=1,
                                      template="original", delay_days=0))
        db_session.commit()
        sdr = _member(db_session, world.me, role="sdr", can_manage=True, tag="sdr-brief-ok")
        out = data(call_tool(sdr, "update_step_brief", {
            "sequence_id": str(world.mine.sequence.id), "step_no": 1,
            "brief": "a new, approved brief"}, scope=WRITE))
        assert out["step_no"] == 1, out


class TestAppendSequenceSteps:
    def test_ungranted_viewer_cannot_append(self, world, db_session):
        viewer = _member(db_session, world.me, role="viewer", tag="viewer-append")
        result = call_tool(viewer, "append_sequence_steps", {
            "sequence_id": str(world.mine.sequence.id),
            "steps": [{"brief": "a brand new follow-up brief", "delay_days": 3}]},
            scope=WRITE)
        assert "owner" in error_text_safe(result).lower(), result

    def test_granted_manager_can_append(self, world, db_session):
        manager = _member(db_session, world.me, role="manager", tag="mgr-append")
        out = data(call_tool(manager, "append_sequence_steps", {
            "sequence_id": str(world.mine.sequence.id),
            "steps": [{"brief": "a brand new follow-up brief", "delay_days": 3}]},
            scope=WRITE))
        assert out["added_step_nos"], out


class TestDeleteSequence:
    def _fresh_sequence(self, db_session, world):
        seq = m.Sequence(strategy_id=world.mine.strategy.id, channel=m.ChannelType.EMAIL,
                         name="Disposable")
        db_session.add(seq)
        db_session.commit()
        return seq

    def test_ungranted_sdr_cannot_delete(self, world, db_session):
        seq = self._fresh_sequence(db_session, world)
        sdr = _member(db_session, world.me, role="sdr", tag="sdr-delete")
        result = call_tool(sdr, "delete_sequence",
                           {"sequence_id": str(seq.id)}, scope=WRITE)
        assert "owner" in error_text_safe(result).lower(), result
        assert db_session.get(m.Sequence, seq.id) is not None

    def test_granted_sdr_can_delete(self, world, db_session):
        seq = self._fresh_sequence(db_session, world)
        seq_id = seq.id  # read before the delete expires/removes the row
        sdr = _member(db_session, world.me, role="sdr", can_manage=True, tag="sdr-delete-ok")
        out = data(call_tool(sdr, "delete_sequence",
                             {"sequence_id": str(seq_id)}, scope=WRITE))
        assert out["name"] == "Disposable", out
        db_session.expire_all()  # the tool mutated through its own session
        assert db_session.query(m.Sequence).filter_by(id=seq_id).first() is None


class TestApproveSequence:
    """Also proves the crm_service.owned_sequence crash is gone: before
    this fix every call -- owner, manager, granted or not -- raised
    AttributeError, so a permission check could never have run either."""

    def test_the_owner_can_approve_their_own_draft(self, world, db_session):
        world.mine.strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()
        out = data(call_tool(world.me, "approve_sequence",
                             {"sequence_id": str(world.mine.sequence.id)}, scope=WRITE))
        assert out["status"] == "active", out
        db_session.refresh(world.mine.sequence)
        assert world.mine.sequence.status is m.SequenceStatus.ACTIVE

    def test_ungranted_viewer_cannot_approve(self, world, db_session):
        world.mine.strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()
        viewer = _member(db_session, world.me, role="viewer", tag="viewer-approve")
        result = call_tool(viewer, "approve_sequence",
                           {"sequence_id": str(world.mine.sequence.id)}, scope=WRITE)
        assert "owner" in error_text_safe(result).lower(), result
        db_session.refresh(world.mine.sequence)
        assert world.mine.sequence.status is not m.SequenceStatus.ACTIVE

    def test_granted_viewer_can_approve(self, world, db_session):
        world.mine.strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()
        viewer = _member(db_session, world.me, role="viewer", can_manage=True,
                         tag="viewer-approve-ok")
        out = data(call_tool(viewer, "approve_sequence",
                             {"sequence_id": str(world.mine.sequence.id)}, scope=WRITE))
        assert out["status"] == "active", out
