"""Seven blind agents: each reaches only the data its own domain needs.

The owner's requirement -- the agents "cannot see other's work and have only
access for those which is related to their work". That has to be enforced,
not documented: a domain that can read everything is one domain wearing
seven hats, and the first defect it reports from outside its boundary is the
one nobody can trace.
"""
from __future__ import annotations

import pytest

from auditor import collect as c


def _fixture():
    return c.FixtureCollector(data={
        "list_smtp_accounts": {"count": 2, "accounts": []},
        "list_messages": {"total": 0, "items": []},
        "list_leads": {"total": 0, "items": []},
    })


class TestTheBlindBoundary:
    def test_a_domain_reads_what_it_declares(self):
        view = c.view_for(_fixture(), reads=frozenset({"list_smtp_accounts"}))
        assert view.call("list_smtp_accounts")["count"] == 2

    def test_a_domain_reading_outside_its_boundary_is_refused(self):
        view = c.view_for(_fixture(), reads=frozenset({"list_smtp_accounts"}))
        with pytest.raises(c.OutOfBoundary) as exc:
            view.call("list_leads")
        assert "list_leads" in str(exc.value)

    def test_a_boundary_may_not_declare_a_denied_tool(self):
        """A domain cannot widen the read-only boundary by declaring its way
        past it -- readonly.guard still runs on every call."""
        with pytest.raises(Exception):
            c.view_for(_fixture(), reads=frozenset({"run_outbound"}))

    def test_a_view_cannot_see_another_views_calls(self):
        fixture = _fixture()
        a = c.view_for(fixture, reads=frozenset({"list_smtp_accounts"}))
        b = c.view_for(fixture, reads=frozenset({"list_messages"}))
        a.call("list_smtp_accounts")
        assert b.calls == []
        assert a.calls == ["list_smtp_accounts"]


class TestEveryCallIsGuarded:
    def test_the_collector_refuses_a_write_even_if_asked_directly(self):
        fixture = _fixture()
        with pytest.raises(Exception):
            fixture.call("pause_campaign")

    def test_an_unknown_tool_is_refused_at_the_collector_too(self):
        fixture = _fixture()
        with pytest.raises(Exception):
            fixture.call("a_tool_shipped_next_week")


class TestACheckThatCannotReadReportsThat:
    def test_a_missing_fixture_is_an_error_not_an_empty_answer(self):
        """An absent answer must never read as 'nothing is wrong'. This is
        the same property the sweep's ran/errored record protects."""
        view = c.view_for(c.FixtureCollector(data={}),
                          reads=frozenset({"list_smtp_accounts"}))
        with pytest.raises(c.CollectionFailed):
            view.call("list_smtp_accounts")


class TestPagingIsNeverAssumed:
    def test_a_default_page_is_refused_as_a_total(self):
        """M-97: the Pipeline page called listLeads with no params at all,
        got the default 50, and treated it as the whole thing -- three
        screens then disagreed about the same account's counts with nothing
        signalling that any was incomplete. A list call with an unstated
        limit is not safe to sum, count or treat as a total."""
        page = {"total": 562, "limit": 50, "offset": 0, "has_more": True,
                "items": [{"id": i} for i in range(50)]}
        with pytest.raises(c.PartialPage):
            c.whole(page)

    def test_a_complete_page_passes(self):
        page = {"total": 2, "limit": 50, "offset": 0, "has_more": False,
                "items": [{"id": 1}, {"id": 2}]}
        assert len(c.whole(page)) == 2

    def test_a_page_whose_total_disagrees_with_its_items_is_refused(self):
        page = {"total": 9, "limit": 50, "offset": 0, "has_more": False,
                "items": [{"id": 1}]}
        with pytest.raises(c.PartialPage):
            c.whole(page)


class TestTheCollectorCannotBeMisBuilt:
    """A dataclass's inherited field comes first, so a positional argument
    lands on the call log and the fixture world is silently dropped. It
    happened to ``SqlStore`` once already."""

    WORLD = {"list_smtp_accounts": {"accounts": []}}

    def test_positional_data_is_the_fixture_world(self):
        src = c.FixtureCollector(self.WORLD)
        assert src.data == self.WORLD
        assert src.calls == []

    def test_keyword_data_still_works(self):
        src = c.FixtureCollector(data=self.WORLD)
        assert src.data == self.WORLD

    def test_both_spellings_read_the_same(self):
        a = c.FixtureCollector(self.WORLD).call("list_smtp_accounts")
        b = c.FixtureCollector(data=self.WORLD).call("list_smtp_accounts")
        assert a == b == {"accounts": []}
