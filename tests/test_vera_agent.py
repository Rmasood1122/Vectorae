"""Vera -- the support agent's name, and the actions she can take.

The assistant had no name, so it could not be asked for by name and had no
identity to hold to. It also had a one-sided set of powers: it could
`approve_send` and start outreach going, with NO tool to stop it. These tests
pin both.

Offline (R-G6): no model call, no network.
"""

from __future__ import annotations

import pytest

from app.db import models as m
from app.services import agent_tools, support_chat


class TestSheHasAName:
    def test_the_prompt_names_her(self):
        assert "You are Vera" in support_chat.SYSTEM_PROMPT_HEADER

    def test_the_agent_prompt_keeps_the_name(self):
        """Agent mode extends the header; the name must survive that."""
        assert "You are Vera" in support_chat.AGENT_SYSTEM_PROMPT

    def test_she_does_not_claim_to_be_a_person_or_name_a_model(self):
        prompt = support_chat.SYSTEM_PROMPT_HEADER.lower()
        assert "do not claim to be a person" in prompt
        assert "claude" in prompt          # named only to be forbidden
        assert "do not say you are" in prompt


class TestEveryToolWorks:
    def test_every_declared_tool_has_a_handler(self):
        """A tool the model is offered but cannot run answers 'Unknown tool'
        to the user, which reads like a product fault."""
        declared = {t["name"] for t in agent_tools.TOOLS}
        assert declared <= set(agent_tools._HANDLERS)  # noqa: SLF001

    def test_every_handler_is_declared(self):
        """A handler no tool declares is dead code the model can never call."""
        assert set(agent_tools._HANDLERS) <= {t["name"] for t in agent_tools.TOOLS}  # noqa: SLF001

    def test_every_tool_describes_itself(self):
        for tool in agent_tools.TOOLS:
            assert tool["description"].strip(), tool["name"]
            assert tool["input_schema"]["type"] == "object"


class TestSheCanStopAsWellAsStart:
    """approve_send shipped without a counterpart: Vera could start sending
    and had no way to stop it. A support agent must be able to do both."""

    def test_she_can_stop_todays_sends(self):
        assert "decline_send" in agent_tools._HANDLERS  # noqa: SLF001

    def test_she_can_stop_sending_for_good(self):
        assert "pause_all_campaigns" in agent_tools._HANDLERS  # noqa: SLF001

    def test_she_can_read_the_state_before_changing_it(self):
        assert "get_send_approval_state" in agent_tools._HANDLERS  # noqa: SLF001

    @pytest.mark.parametrize("name", ["decline_send", "pause_all_campaigns"])
    def test_a_stop_tool_says_it_is_only_for_an_explicit_ask(self, name):
        """These change what a customer's outreach does. The description must
        tell the model not to fire them on a vague question."""
        tool = next(t for t in agent_tools.TOOLS if t["name"] == name)
        assert "ask" in tool["description"].lower()


class TestPauseTouchesOneAccountOnly:
    """R-C4. A support tool that paused another account's campaigns would be
    a cross-tenant write triggered by chat text."""

    def test_another_users_campaign_is_not_paused(self, db_session, test_user):
        other = m.User(email="someone-else@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.flush()
        their_product = m.Product(user=other, name="Theirs",
                                  type=m.ProductType.SKILL, description="not mine")
        db_session.add(their_product)
        db_session.flush()
        theirs = m.Strategy(product_id=their_product.id,
                            flow_type=m.FlowType.WITH_CLIENTS,
                            status=m.StrategyStatus.VERIFIED)
        db_session.add(theirs)
        db_session.commit()
        before = theirs.campaign_state

        out = agent_tools._pause_all_campaigns(db_session, test_user.id)  # noqa: SLF001

        db_session.refresh(theirs)
        assert theirs.campaign_state == before
        assert "Nothing to pause" in out

    def test_it_says_so_when_there_is_nothing_running(self, db_session, test_user):
        out = agent_tools._pause_all_campaigns(db_session, test_user.id)  # noqa: SLF001
        assert "Nothing to pause" in out
