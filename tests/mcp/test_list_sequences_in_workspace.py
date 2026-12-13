"""`list_sequences_in_workspace` crashed for every caller.

It called `sequence_engine.list_sequences`, which does not exist anywhere in
`app/services/` -- so the success path raised `AttributeError` and the
connector answered the bare "Error executing tool
list_sequences_in_workspace". A sixth tool of the shape GAP-OUT-16 repaired
on the same module.

Nothing caught it, for the two reasons M-91 names. The only test touching
this tool is `test_read_tools.py`'s suspended-account sweep, which refuses
every tool BEFORE its body runs; and that sweep passes a USER id as
`workspace_id`, so even unsuspended it would stop at "workspace not found"
rather than reach the call. A refusal-path test proves a tool refuses, never
that it works.

The response shape here is the one the skill reference already documents
(id, name, channel, status, created_at, step_count, enrollment_count,
newest first), so these tests pin that contract rather than invent one.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text_safe


@pytest.fixture
def ws(db_session, world):
    """`me`'s own personal workspace id."""
    from app.services import workspaces

    workspace = workspaces.personal_workspace(db_session, world.me)
    db_session.commit()
    return str(workspace.id)


def _furnish(db, world):
    """Give `mine`'s sequence two steps and one enrollment, and add a SECOND,
    newer sequence -- the counts and the ordering are what this tool reports."""
    now = datetime.now(timezone.utc)
    seq = world.mine.sequence
    seq.created_at = now - timedelta(days=2)
    for step_no in (1, 2):
        db.add(m.SequenceStep(sequence_id=seq.id, step_no=step_no,
                              template=f"brief {step_no}", delay_days=step_no - 1))
    db.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=world.mine.leads[0].id))
    newer = m.Sequence(strategy_id=world.mine.strategy.id, channel=m.ChannelType.EMAIL,
                       name="Newer sequence", created_at=now)
    db.add(newer)
    db.commit()
    return seq, newer


class TestItWorksAtAll:
    def test_the_success_path_returns_the_strategys_sequences(self, db_session, world, ws):
        """Red before the fix: the body raised before building any response."""
        _furnish(db_session, world)
        out = data(call_tool(world.me, "list_sequences_in_workspace",
                             {"strategy_id": str(world.mine.strategy.id),
                              "workspace_id": ws}))
        assert out["total"] == 2
        assert {i["name"] for i in out["items"]} == {"Sequence a", "Newer sequence"}

    def test_every_documented_field_is_present_and_real(self, db_session, world, ws):
        seq, _ = _furnish(db_session, world)
        out = data(call_tool(world.me, "list_sequences_in_workspace",
                             {"strategy_id": str(world.mine.strategy.id),
                              "workspace_id": ws}))
        row = next(i for i in out["items"] if i["id"] == str(seq.id))
        assert row["channel"] == "email"
        assert row["status"] == seq.status.value
        assert row["created_at"] is not None
        # Counted, not guessed: the broken code read `seq.enrollments_count`,
        # an attribute no model declares, behind a hasattr that hid it as 0.
        assert row["step_count"] == 2
        assert row["enrollment_count"] == 1

    def test_a_sequence_with_no_steps_or_enrollments_reports_zero(self, db_session, world, ws):
        _, newer = _furnish(db_session, world)
        out = data(call_tool(world.me, "list_sequences_in_workspace",
                             {"strategy_id": str(world.mine.strategy.id),
                              "workspace_id": ws}))
        row = next(i for i in out["items"] if i["id"] == str(newer.id))
        assert row["step_count"] == 0
        assert row["enrollment_count"] == 0


class TestTheDocumentedOrdering:
    def test_newest_first(self, db_session, world, ws):
        """`references/tools.md` promises "newest first" for this tool, and
        `list_sequences` orders that way; GAP-LV-14 added the ordering because
        "keep the newest" was otherwise unanswerable."""
        _, newer = _furnish(db_session, world)
        out = data(call_tool(world.me, "list_sequences_in_workspace",
                             {"strategy_id": str(world.mine.strategy.id),
                              "workspace_id": ws}))
        assert out["items"][0]["id"] == str(newer.id)


class TestPagingAndIsolation:
    def test_paging_reports_what_remains(self, db_session, world, ws):
        _, newer = _furnish(db_session, world)
        first = data(call_tool(world.me, "list_sequences_in_workspace",
                               {"strategy_id": str(world.mine.strategy.id),
                                "workspace_id": ws, "limit": 1}))
        assert [i["id"] for i in first["items"]] == [str(newer.id)]
        assert first["total"] == 2 and first["has_more"] is True
        second = data(call_tool(world.me, "list_sequences_in_workspace",
                                {"strategy_id": str(world.mine.strategy.id),
                                 "workspace_id": ws, "limit": 1, "offset": 1}))
        assert second["has_more"] is False
        assert [i["id"] for i in second["items"]] == [str(world.mine.sequence.id)]

    def test_another_accounts_strategy_is_not_found(self, db_session, world, ws):
        """R-C4: another tenant's id answers 404, not an empty page."""
        _furnish(db_session, world)
        res = call_tool(world.me, "list_sequences_in_workspace",
                        {"strategy_id": str(world.theirs.strategy.id),
                         "workspace_id": ws})
        assert res.is_error
        assert "not found" in error_text_safe(res).lower()

    def test_it_counts_only_this_strategys_sequences(self, db_session, world, ws):
        """The enrollment count is keyed on this page's own sequence ids, so a
        busy neighbouring strategy must not inflate it."""
        _furnish(db_session, world)
        other_strategy = m.Strategy(product_id=world.mine.strategy.product_id,
                                    flow_type=m.FlowType.WITH_CLIENTS,
                                    budget_micros=1_000_000)
        db_session.add(other_strategy)
        db_session.flush()
        db_session.add(m.Sequence(strategy_id=other_strategy.id,
                                  channel=m.ChannelType.EMAIL, name="Elsewhere"))
        db_session.commit()
        out = data(call_tool(world.me, "list_sequences_in_workspace",
                             {"strategy_id": str(world.mine.strategy.id),
                              "workspace_id": ws}))
        assert out["total"] == 2
        assert "Elsewhere" not in {i["name"] for i in out["items"]}
