"""`update_icp` must work for any strategy, and must actually steer sourcing.

Both halves were broken, measured live on 2026-12-11:

  update_icp(a45c0562) -> "No autopilot record for this strategy - run the
  pipeline first."

and even with a record it would not have helped, because
`source_dataset_leads` calls `extract_icp_criteria`, which re-derives criteria
from the strategy's research with a fresh model call and never read what
`update_icp` wrote. So the tool the refusal told you to use was both locked
and, once unlocked, ignored.
"""

from __future__ import annotations

from sqlalchemy import select

from app.db import models as m
from app.services import icp_extraction
from tests.mcp.conftest import call_tool, data, error_text

WRITE = "leadpilot:read leadpilot:write"


def test_it_works_with_no_autopilot_record(world, db_session):
    """The live failure: a strategy that never ran autopilot could not have
    its ICP set at all."""
    assert db_session.execute(
        select(m.AutopilotLaunch).where(
            m.AutopilotLaunch.strategy_id == world.mine.strategy.id)
    ).scalar_one_or_none() is None

    out = data(call_tool(world.me, "update_icp",
                         {"strategy_id": str(world.mine.strategy.id),
                          "industries": ["contractor"], "keywords": ["hvac"]},
                         scope=WRITE))

    assert out["criteria"]["industries"] == ["contractor"]
    assert out["criteria"]["keywords"] == ["hvac"]


def test_what_it_writes_is_what_sourcing_then_uses(world, db_session, monkeypatch):
    """The second half: the value has to reach `extract_icp_criteria`, which
    is what `source_dataset_leads` calls."""
    data(call_tool(world.me, "update_icp",
                   {"strategy_id": str(world.mine.strategy.id),
                    "industries": ["contractor"]}, scope=WRITE))

    monkeypatch.setattr(icp_extraction, "criteria_from_research",
                        lambda research: (_ for _ in ()).throw(
                            AssertionError("extraction must not run over an override")))
    db_session.expire_all()
    strategy = db_session.get(m.Strategy, world.mine.strategy.id)

    assert icp_extraction.extract_icp_criteria(
        db_session, strategy)["industries"] == ["contractor"]


def test_an_existing_autopilot_record_is_still_updated(world, db_session):
    """The old behaviour is kept: autopilot reads its own cached ICP."""
    launch = m.AutopilotLaunch(strategy_id=world.mine.strategy.id,
                               icp_json={"titles": ["owner"]})
    db_session.add(launch)
    db_session.commit()

    data(call_tool(world.me, "update_icp",
                   {"strategy_id": str(world.mine.strategy.id),
                    "industries": ["contractor"]}, scope=WRITE))

    db_session.expire_all()
    reloaded = db_session.get(m.AutopilotLaunch, launch.id)
    assert reloaded.icp_json["industries"] == ["contractor"]
    assert reloaded.icp_json["titles"] == ["owner"], "unnamed fields are kept"


def test_another_accounts_strategy_is_refused(world, db_session):
    """R-C4."""
    text = error_text(call_tool(world.me, "update_icp",
                                {"strategy_id": str(world.theirs.strategy.id),
                                 "industries": ["contractor"]}, scope=WRITE))
    assert text
    db_session.expire_all()
    assert icp_extraction.icp_override(
        db_session.get(m.Strategy, world.theirs.strategy.id)) is None
