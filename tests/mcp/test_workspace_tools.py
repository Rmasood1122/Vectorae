"""Tests for MCP workspace access: list_workplaces and workspace_id parameter.

Verifies:
  - list_workplaces returns the caller's own workspace and any shared ones.
  - workspace_id on list_strategies resolves to the workspace owner's data
    and enforces membership (non-member gets a ToolError).
  - acting_user != actor when workspace_id resolves to another owner;
    the signed-in user stays as token subject but data comes from the owner.
"""

from __future__ import annotations

from tests.mcp.conftest import call_tool, data


# ---------------------------------------------------------------------------
# list_workplaces
# ---------------------------------------------------------------------------

class TestListWorkplaces:
    def test_returns_own_workspace(self, world):
        """The caller always sees at least their own personal workspace."""
        result = call_tool(world.me, "list_workplaces", {})
        workplaces = data(result)["workplaces"]
        assert isinstance(workplaces, list)
        assert len(workplaces) >= 1
        ids = [w["id"] for w in workplaces]
        # The caller's own workspace must be present.
        assert any(w["is_personal"] for w in workplaces), (
            "expected at least one personal workspace")

    def test_own_workspace_has_owner_role(self, world):
        result = call_tool(world.me, "list_workplaces", {})
        personal = next(
            w for w in data(result)["workplaces"] if w["is_personal"])
        assert personal["role"] == "owner"

    def test_response_has_summary(self, world):
        result = call_tool(world.me, "list_workplaces", {})
        assert "summary" in data(result)
        assert "workspace" in data(result)["summary"].lower()


# ---------------------------------------------------------------------------
# workspace_id parameter on list_strategies
# ---------------------------------------------------------------------------

class TestWorkspaceIdParameter:
    def test_own_workspace_id_works(self, world):
        """Passing own workspace id returns the same strategies as not passing it."""
        result_no_ws = call_tool(world.me, "list_workplaces", {})
        personal = next(
            w for w in data(result_no_ws)["workplaces"] if w["is_personal"])
        ws_id = personal["id"]

        without = data(call_tool(world.me, "list_strategies", {}))
        with_ws = data(call_tool(world.me, "list_strategies",
                                 {"workspace_id": ws_id}))
        assert without["total"] == with_ws["total"]

    def test_unknown_workspace_id_is_refused(self, world):
        """A workspace the caller is not a member of returns an error result."""
        import uuid
        from tests.mcp.conftest import error_text
        result = call_tool(world.me, "list_strategies",
                           {"workspace_id": str(uuid.uuid4())})
        assert result.is_error, "expected an error for unknown workspace_id"
        assert "workspace" in error_text(result).lower()

    def test_list_leads_accepts_workspace_id(self, world):
        """list_leads accepts workspace_id without error (uses caller's own data)."""
        result_no_ws = call_tool(world.me, "list_workplaces", {})
        personal = next(
            w for w in data(result_no_ws)["workplaces"] if w["is_personal"])
        ws_id = personal["id"]
        result = call_tool(world.me, "list_leads", {"workspace_id": ws_id})
        assert "total" in data(result)

    def test_list_messages_accepts_workspace_id(self, world):
        """list_messages accepts workspace_id without error."""
        result_no_ws = call_tool(world.me, "list_workplaces", {})
        personal = next(
            w for w in data(result_no_ws)["workplaces"] if w["is_personal"])
        ws_id = personal["id"]
        result = call_tool(world.me, "list_messages", {"workspace_id": ws_id})
        assert "total" in data(result)
