"""set_smtp_daily_limit: change the daily limit of mailboxes that are already
connected. Spec: docs/features/mailbox-daily-limit.md."""

from __future__ import annotations

import pytest

from app.db import models as m
from app.mcp.tools import smtp_accounts as smtp_tools
from app.services import custom_smtp_service as svc
from tests.mcp.conftest import call_tool, data, error_text, list_tools
from tests.mcp.test_display_name_tool import _audits, _mailbox, _row

WRITE = "leadpilot:read leadpilot:write"
TOOL = "set_smtp_daily_limit"


@pytest.fixture()
def boxes(world, db_session):
    made = {"a": _mailbox(db_session, world.me, "a@leadpilot.dev"),
            "b": _mailbox(db_session, world.me, "b@leadpilot.dev"),
            "off": _mailbox(db_session, world.me, "off@leadpilot.dev", active=False),
            "theirs": _mailbox(db_session, world.other, "theirs@leadpilot.dev")}
    return {name: box.id for name, box in made.items()}


def _limits(db, boxes):
    return {name: _row(db, box).daily_limit for name, box in boxes.items()}


def test_it_is_a_write_tool(world):
    assert TOOL in {t.name for t in list_tools(world.me).tools}
    assert TOOL in smtp_tools.WRITE_TOOLS


def test_one_mailbox(world, boxes, db_session):
    out = data(call_tool(world.me, TOOL, {"account_id": str(boxes["a"]), "daily_limit": 10},
                         scope=WRITE))
    assert out["changed"] == 1 and out["accounts"][0]["daily_limit"] == 10
    assert _limits(db_session, boxes) == {"a": 10, "b": 25, "off": 25, "theirs": 25}


def test_every_mailbox_of_the_workspace_and_no_one_elses(world, boxes, db_session):
    out = data(call_tool(world.me, TOOL, {"daily_limit": 10}, scope=WRITE))
    assert out["changed"] == 3, "a paused mailbox too: it keeps the limit when resumed"
    assert _limits(db_session, boxes) == {"a": 10, "b": 10, "off": 10, "theirs": 25}
    assert _row(db_session, boxes["off"]).is_active is False
    audits = _audits(db_session, TOOL)
    assert [a.details_json["outcome"] for a in audits] == ["limited"]
    again = data(call_tool(world.me, TOOL, {"daily_limit": 10}, scope=WRITE))
    assert again["changed"] == 0


def test_the_ramp_still_applies_below_a_higher_limit(world, boxes, db_session):
    data(call_tool(world.me, TOOL, {"daily_limit": 40}, scope=WRITE))
    box = _row(db_session, boxes["a"])
    assert svc.warmup_limits(db_session, [box], sunday_rest=False)[box.id] == 10


def test_refusals_change_nothing(world, boxes, db_session):
    theirs = {"account_id": str(boxes["theirs"]), "daily_limit": 10}
    assert "SMTP account not found" in error_text(call_tool(world.me, TOOL, theirs, scope=WRITE))
    for bad in (0, 51):
        error_text(call_tool(world.me, TOOL, {"daily_limit": bad}, scope=WRITE))
    error_text(call_tool(world.me, TOOL, {"daily_limit": 10}, scope="leadpilot:read"))
    assert set(_limits(db_session, boxes).values()) == {25}


def test_a_removed_mailbox_is_refused_and_skipped(world, boxes, db_session):
    svc.remove_account(db_session, boxes["a"], world.me.id)
    db_session.commit()
    one = {"account_id": str(boxes["a"]), "daily_limit": 10}
    assert "removed" in error_text(call_tool(world.me, TOOL, one, scope=WRITE))
    assert data(call_tool(world.me, TOOL, {"daily_limit": 10}, scope=WRITE))["changed"] == 2
    assert db_session.get(m.CustomSmtpAccount, boxes["a"]).daily_limit == 25
