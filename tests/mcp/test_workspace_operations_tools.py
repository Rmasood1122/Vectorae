"""GAP-OUT-16: the workspace_operations tools raised for every caller.

Five tools in `app/mcp/tools/workspace_operations.py` called
`call.db.model('<name>')`. A SQLAlchemy `Session` has no `model` method, so
each raised `AttributeError` the first time anyone used it -- the register
named three, but `enroll_leads_in_sequence_cross_workspace` and
`activate_sequence_in_workspace` did it too. Two of the names passed to it
(`EmailMessage`) do not exist as models at all; the message model is
`Message`.

Repairing the crash alone was not enough, and the register said so:

* `workspace_summary` counted `Lead` and `EmailMessage` with NO owner filter
  and `Strategy` by a `user_id` column `Strategy` does not have, so a working
  version would have reported every account's totals (R-C4). The two-tenant
  `world` fixture is what proves it: 3 of my leads beside 2 of another
  account's, so an unscoped count reads 5.
* `list_messages_in_workspace` filtered `Message.strategy_id`, which does not
  exist (M-88 recorded the same mistake in the reschedule tool). A message
  reaches its strategy through `Sequence`.
* `workspace_operations.WRITE_TOOLS` was absent from `all_write_tools` in
  `app/mcp/server.py`, so its three write tools got no scope challenge (M-89).
"""

from __future__ import annotations

import uuid

import pytest

from tests.mcp.conftest import call_tool, data, error_text_safe, list_tools

WRITE = "leadpilot:read leadpilot:write"


def _ws(user) -> str:
    personal = next(w for w in data(call_tool(user, "list_workplaces", {}))["workplaces"]
                    if w["is_personal"])
    return personal["id"]


# ---------------------------------------------------------------------------
# The crash. Before the fix every one of these raised AttributeError.
# ---------------------------------------------------------------------------

class TestTheToolsRunAtAll:
    def test_get_leads_in_workspace_returns_my_leads(self, world):
        out = data(call_tool(world.me, "get_leads_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me)}))
        assert out["total"] == 3, out
        assert len(out["items"]) == 3
        assert {i["email"] for i in out["items"]} == {
            lead.email for lead in world.mine.leads}

    def test_list_messages_in_workspace_returns_my_messages(self, world):
        out = data(call_tool(world.me, "list_messages_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me)}))
        assert out["total"] == 3, out
        assert {i["id"] for i in out["items"]} == {
            str(msg.id) for msg in world.mine.messages}

    def test_workspace_summary_runs(self, world):
        out = data(call_tool(world.me, "workspace_summary",
                             {"workspace_id": _ws(world.me)}))
        assert out["workspace_id"] == _ws(world.me)
        assert isinstance(out["leads_total"], int)

    def test_enroll_cross_workspace_enrols_for_real(self, world, db_session):
        """M-91: a refusal-only test proves nothing -- all five of these tools
        were green while they crashed on every success. The fixture sequence
        has no steps, so `enroll_leads` rightly refuses it; give it one and
        assert rows were actually written.

        REQUIREMENT CHANGED (sequence-permissions): this tool now runs the
        same launch gate as the REST route (strategy VERIFIED, campaign
        active), so the fixture's PENDING strategy must be verified first --
        before this fix the tool enrolled with no check on the strategy at
        all, which is the "no launch checks" half of the gap it closes."""
        from app.db import models as m

        db_session.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=1,
                                      template="brief", delay_days=0))
        world.mine.strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()

        out = data(call_tool(world.me, "enroll_leads_in_sequence_cross_workspace",
                             {"sequence_id": str(world.mine.sequence.id),
                              "workspace_id": _ws(world.me)}, scope=WRITE))
        assert out["enrolled"] == 3, out
        assert db_session.query(m.SequenceEnrollment).filter_by(
            sequence_id=world.mine.sequence.id).count() == 3

    def test_enroll_writes_exactly_one_audit_row(self, world, db_session):
        from app.db import models as m

        db_session.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=1,
                                      template="brief", delay_days=0))
        db_session.commit()
        call_tool(world.me, "enroll_leads_in_sequence_cross_workspace",
                  {"sequence_id": str(world.mine.sequence.id),
                   "workspace_id": _ws(world.me)}, scope=WRITE)
        rows = db_session.query(m.SecurityAuditEvent).filter_by(
            action="mcp.enroll_leads_in_sequence_cross_workspace").all()
        assert len(rows) == 1, [r.action for r in rows]

    def test_activate_sequence_in_workspace_runs(self, world, db_session):
        # REQUIREMENT CHANGED (sequence-permissions): activation now runs the
        # same launch gate as the REST route (strategy VERIFIED, campaign
        # active); the fixture's strategy starts PENDING.
        from app.db import models as m

        world.mine.strategy.status = m.StrategyStatus.VERIFIED
        db_session.commit()
        out = data(call_tool(world.me, "activate_sequence_in_workspace",
                             {"sequence_id": str(world.mine.sequence.id),
                              "workspace_id": _ws(world.me)}, scope=WRITE))
        assert out["status"] in ("active", "draft"), out


# ---------------------------------------------------------------------------
# R-C4. The register's second point: do not fix the crash alone.
# ---------------------------------------------------------------------------

class TestWorkspaceSummaryCountsOnlyThisOwner:
    def test_leads_are_owner_scoped(self, world):
        """3 of mine, 2 of another account's. Unscoped reads 5."""
        out = data(call_tool(world.me, "workspace_summary",
                             {"workspace_id": _ws(world.me)}))
        assert out["leads_total"] == 3, (
            f"counted {out['leads_total']} leads; another account's 2 leaked in")

    def test_messages_are_owner_scoped(self, world):
        out = data(call_tool(world.me, "workspace_summary",
                             {"workspace_id": _ws(world.me)}))
        assert out["messages"]["sent"] == 3, (
            f"counted {out['messages']['sent']} sent; another account's leaked in")

    def test_strategies_are_owner_scoped(self, world):
        out = data(call_tool(world.me, "workspace_summary",
                             {"workspace_id": _ws(world.me)}))
        assert out["strategies_count"] == 1, (
            f"counted {out['strategies_count']} strategies, expected only mine")

    def test_the_other_account_sees_its_own_totals(self, world):
        """The same call for the other tenant must read 2, not 5 and not 3."""
        out = data(call_tool(world.other, "workspace_summary",
                             {"workspace_id": _ws(world.other)}))
        assert out["leads_total"] == 2, out
        assert out["strategies_count"] == 1, out


class TestAnotherTenantsStrategyIsRefused:
    def test_get_leads_refuses(self, world):
        result = call_tool(world.me, "get_leads_in_workspace", {
            "strategy_id": str(world.theirs.strategy.id), "workspace_id": _ws(world.me)})
        assert "not found" in error_text_safe(result).lower(), result

    def test_list_messages_refuses(self, world):
        result = call_tool(world.me, "list_messages_in_workspace", {
            "strategy_id": str(world.theirs.strategy.id), "workspace_id": _ws(world.me)})
        assert "not found" in error_text_safe(result).lower(), result

    def test_enroll_refuses_another_tenants_sequence(self, world):
        result = call_tool(world.me, "enroll_leads_in_sequence_cross_workspace",
                           {"sequence_id": str(world.theirs.sequence.id),
                            "workspace_id": _ws(world.me)}, scope=WRITE)
        assert "not found" in error_text_safe(result).lower(), result

    def test_activate_refuses_another_tenants_sequence(self, world):
        result = call_tool(world.me, "activate_sequence_in_workspace",
                           {"sequence_id": str(world.theirs.sequence.id),
                            "workspace_id": _ws(world.me)}, scope=WRITE)
        assert "not found" in error_text_safe(result).lower(), result


# ---------------------------------------------------------------------------
# sequence-permissions: a team member acting in another account's workspace
# may enroll into / activate a sequence only if their role is owner/manager,
# or an owner/manager explicitly granted them can_manage_sequences --
# before this, `workspaces.resolve()` computed the member's role but
# `tool_call()` discarded it, so any member with a write-scoped token could
# do either, whatever their actual role. The audit row must also name the
# real signed-in person, not the workspace owner whose data was acted on.
# ---------------------------------------------------------------------------

class TestSequencePermissionsCrossWorkspace:
    def _sdr_member(self, db_session, workspace_id, *, can_manage: bool):
        from app.db import models as m

        person = m.User(email=f"sdr-{can_manage}@team.example", email_verified=True)
        db_session.add(person)
        db_session.flush()
        db_session.add(m.WorkspaceMember(
            workspace_id=uuid.UUID(str(workspace_id)), user_id=person.id, role="sdr",
            can_manage_sequences=can_manage))
        db_session.commit()
        return person

    def _verified_sequence(self, db_session, world):
        from app.db import models as m

        world.mine.strategy.status = m.StrategyStatus.VERIFIED
        db_session.add(m.SequenceStep(sequence_id=world.mine.sequence.id, step_no=1,
                                      template="brief", delay_days=0))
        db_session.commit()

    def test_ungranted_sdr_cannot_enroll_and_is_audited_as_themself(self, world, db_session):
        from app.db import models as m

        ws_id = _ws(world.me)
        self._verified_sequence(db_session, world)
        sdr = self._sdr_member(db_session, ws_id, can_manage=False)

        result = call_tool(sdr, "enroll_leads_in_sequence_cross_workspace",
                           {"sequence_id": str(world.mine.sequence.id),
                            "workspace_id": ws_id}, scope=WRITE)
        text = error_text_safe(result).lower()
        assert "owner" in text and "manager" in text, result
        assert db_session.query(m.SequenceEnrollment).filter_by(
            sequence_id=world.mine.sequence.id).count() == 0

        rows = db_session.query(m.SecurityAuditEvent).filter_by(
            action="mcp.enroll_leads_in_sequence_cross_workspace").all()
        assert len(rows) == 1
        # The real actor (the sdr), not the workspace owner whose data it is.
        assert rows[0].user_id == sdr.id
        assert rows[0].owner_user_id == world.me.id
        assert rows[0].details_json["outcome"] == "refused_403"

    def test_granted_sdr_can_enroll_and_is_audited_as_themself(self, world, db_session):
        from app.db import models as m

        ws_id = _ws(world.me)
        self._verified_sequence(db_session, world)
        sdr = self._sdr_member(db_session, ws_id, can_manage=True)

        out = data(call_tool(sdr, "enroll_leads_in_sequence_cross_workspace",
                             {"sequence_id": str(world.mine.sequence.id),
                              "workspace_id": ws_id}, scope=WRITE))
        assert out["enrolled"] == 3, out

        rows = db_session.query(m.SecurityAuditEvent).filter_by(
            action="mcp.enroll_leads_in_sequence_cross_workspace").all()
        assert len(rows) == 1
        assert rows[0].user_id == sdr.id             # not world.me.id
        assert rows[0].owner_user_id == world.me.id
        assert rows[0].details_json["outcome"] == "enrolled"

    def test_ungranted_viewer_cannot_activate(self, world, db_session):
        ws_id = _ws(world.me)
        self._verified_sequence(db_session, world)
        from app.db import models as m

        viewer = m.User(email="viewer@team.example", email_verified=True)
        db_session.add(viewer)
        db_session.flush()
        db_session.add(m.WorkspaceMember(workspace_id=uuid.UUID(str(ws_id)),
                                         user_id=viewer.id, role="viewer"))
        db_session.commit()

        result = call_tool(viewer, "activate_sequence_in_workspace",
                           {"sequence_id": str(world.mine.sequence.id),
                            "workspace_id": ws_id}, scope=WRITE)
        # The refusal is the ROLE gate (rbac.enforce), whose message is about
        # read-only access; it fires before the owner/manager grant gate is
        # consulted, so it never mentions an owner (M-62: the assertion named
        # the wrong gate's wording and could not pass).
        assert "read-only" in error_text_safe(result).lower(), result
        db_session.refresh(world.mine.sequence)
        assert world.mine.sequence.status is not m.SequenceStatus.ACTIVE

    def test_granted_viewer_is_still_refused(self, world, db_session):
        """CHANGED REQUIREMENT (owner decision 2026-12-13, R-G2/M-62): a viewer
        stays read-only even when granted `can_manage_sequences`.

        This test previously expected the grant to let a viewer activate a
        sequence. It never could: `rbac.enforce(role, "POST", "/")` in
        `app/mcp/context.py` refuses every viewer before any tool runs, which
        mirrors the REST API exactly. The owner was asked which of the two was
        right and chose the code -- activating a sequence starts mail to real
        prospects, and a viewer is a guest. So the grant is a finer gate ON TOP
        of the role, never a way round it: to let someone handle sequences,
        make them an sdr and grant it.
        """
        from app.db import models as m

        ws_id = _ws(world.me)
        self._verified_sequence(db_session, world)
        viewer = m.User(email="viewer-granted@team.example", email_verified=True)
        db_session.add(viewer)
        db_session.flush()
        db_session.add(m.WorkspaceMember(workspace_id=uuid.UUID(str(ws_id)),
                                         user_id=viewer.id, role="viewer",
                                         can_manage_sequences=True))
        db_session.commit()

        result = call_tool(viewer, "activate_sequence_in_workspace",
                           {"sequence_id": str(world.mine.sequence.id),
                            "workspace_id": ws_id}, scope=WRITE)
        assert result.is_error, result
        assert "read-only" in error_text_safe(result).lower(), result
        db_session.refresh(world.mine.sequence)
        assert world.mine.sequence.status is not m.SequenceStatus.ACTIVE


# ---------------------------------------------------------------------------
# The premise behind the message join (M-88).
# ---------------------------------------------------------------------------

def test_message_has_no_strategy_id_column():
    """Pins why the message query must join Sequence. If a strategy_id column
    is ever added to messages this test fails and the join can be simplified
    -- it is not a bug report, it is the premise the code depends on."""
    from app.db.models import Message

    assert not hasattr(Message, "strategy_id"), (
        "messages gained a strategy_id; the Sequence join is now optional")


def test_there_is_no_email_message_model():
    """The broken code asked for 'EmailMessage'. No such model exists."""
    from app.db import models

    assert not hasattr(models, "EmailMessage")
    assert hasattr(models, "Message")


def test_session_has_no_model_method():
    """The one call that made all five tools raise."""
    from sqlalchemy.orm import Session

    assert not hasattr(Session, "model"), (
        "Session grew a .model(); the original code would now work by accident")


# ---------------------------------------------------------------------------
# M-89: the hand-written union in server.py is its own place.
# ---------------------------------------------------------------------------

def test_the_scope_challenge_covers_this_module():
    import inspect

    from app.mcp import server as mcp_server
    from app.mcp.tools import workspace_operations

    assert workspace_operations.WRITE_TOOLS == {
        "enroll_leads_in_sequence_cross_workspace",
        "activate_sequence_in_workspace",
        "run_outbound_in_workspace"}

    source = inspect.getsource(mcp_server.running.__wrapped__)
    union = source.split("all_write_tools")[1].split(")")[0]
    assert "workspace_operations.WRITE_TOOLS" in union, (
        "workspace_operations.WRITE_TOOLS is missing from server.py's "
        "all_write_tools union")


class TestScope:
    @pytest.mark.parametrize("name", ["enroll_leads_in_sequence_cross_workspace",
                                      "activate_sequence_in_workspace"])
    def test_a_read_token_is_refused(self, world, name):
        result = call_tool(world.me, name,
                           {"sequence_id": str(world.mine.sequence.id),
                            "workspace_id": _ws(world.me)})
        assert "permission" in error_text_safe(result).lower(), result

    @pytest.mark.parametrize("name", ["get_leads_in_workspace",
                                      "list_messages_in_workspace"])
    def test_read_tools_are_annotated_read_only(self, world, name):
        tool = {t.name: t for t in list_tools(world.me).tools}[name]
        assert tool.annotations.read_only_hint is True


# ---------------------------------------------------------------------------
# Paging and filters, which never ran before.
# ---------------------------------------------------------------------------

class TestPagingAndFilters:
    def test_limit_and_offset_page_the_leads(self, world):
        first = data(call_tool(world.me, "get_leads_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
            "limit": 2, "offset": 0}))
        second = data(call_tool(world.me, "get_leads_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
            "limit": 2, "offset": 2}))
        assert first["total"] == 3 and len(first["items"]) == 2
        assert first["has_more"] is True
        assert len(second["items"]) == 1
        assert second["has_more"] is False
        assert not ({i["id"] for i in first["items"]}
                    & {i["id"] for i in second["items"]})

    def test_status_filter_selects(self, world):
        out = data(call_tool(world.me, "get_leads_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
            "status": "verified"}))
        assert out["total"] == 3, out

    def test_status_filter_excludes(self, world):
        out = data(call_tool(world.me, "get_leads_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
            "status": "dropped"}))
        assert out["total"] == 0, out

    def test_an_unknown_status_is_refused_not_silently_empty(self, world):
        """A typo must say so. Returning 0 rows reads as 'no such leads'."""
        result = call_tool(world.me, "get_leads_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
            "status": "not-a-status"})
        assert "not-a-status" in error_text_safe(result), result

    def test_message_status_filter(self, world):
        out = data(call_tool(world.me, "list_messages_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
            "status": "sent"}))
        assert out["total"] == 3, out

    def test_an_unknown_message_status_is_refused(self, world):
        result = call_tool(world.me, "list_messages_in_workspace", {
            "strategy_id": str(world.mine.strategy.id), "workspace_id": _ws(world.me),
            "status": "nope"})
        assert "nope" in error_text_safe(result), result
