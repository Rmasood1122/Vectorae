"""The sweep runner: seven blind agents, three supervisors, one report."""
from __future__ import annotations

from auditor import collect as c
from auditor import run as rn
from auditor.domains import sending
from tests.test_auditor_domain_sending import APPROVAL_OK, NINE_MAILBOXES, NO_HOLDS

NOW = "2026-12-18T19:00:00+00:00"


def _data(**over):
    d = {"list_smtp_accounts": NINE_MAILBOXES, "list_messages": NO_HOLDS,
         "get_send_approval_state": APPROVAL_OK, "get_pre_auth": {"active": False}}
    d.update(over)
    return d


class TestASweep:
    def test_it_reports_findings_and_passes_review(self):
        report = rn.sweep(c.FixtureCollector(data=_data()), domains=[sending],
                          now=NOW)
        assert report.verdict.passed, report.verdict.reason
        assert report.published

    def test_each_domain_gets_its_own_blind_view(self):
        """CHANGED ASSERTION: this compared the recorded call list against a
        sorted SET, which held only while every tool was called exactly once.
        A check that reads one tool twice -- `list_messages` with
        `status=sent` and again with `status=bounced` -- made it fail with
        no boundary having been crossed. The invariant is the boundary, so
        that is what is asserted; the per-call guard in `View.call` fails
        the sweep if a domain reaches outside it."""
        source = c.FixtureCollector(data=_data())
        report = rn.sweep(source, domains=[sending], now=NOW)
        assert set(report.views_used) == {"sending"}
        used = set(report.views_used["sending"])
        assert used <= set(sending.READS), used - set(sending.READS)
        assert used == sending.READS & set(source.calls)

    def test_a_domain_that_raises_is_recorded_as_errored_not_as_clean(self):
        """The whole point. A crashed agent must not read as 'found nothing'."""
        report = rn.sweep(c.FixtureCollector(data={}), domains=[sending], now=NOW)
        assert not report.verdict.passed
        assert "sending" in report.errored
        assert report.published == []

    def test_an_errored_sweep_closes_no_finding(self):
        source = c.FixtureCollector(data=_data())
        store = rn.sweep(source, domains=[sending], now=NOW).store
        open_before = len(store.all_open())
        rn.sweep(c.FixtureCollector(data={}), domains=[sending], now=NOW, store=store)
        rn.sweep(c.FixtureCollector(data={}), domains=[sending], now=NOW, store=store)
        rn.sweep(c.FixtureCollector(data={}), domains=[sending], now=NOW, store=store)
        assert len(store.all_open()) == open_before

    def test_a_defect_that_is_fixed_closes_itself_across_sweeps(self):
        named = {**NINE_MAILBOXES, "accounts": [
            {**a, "display_name": "Real Person"} for a in NINE_MAILBOXES["accounts"]]}
        store = None
        store = rn.sweep(c.FixtureCollector(data=_data()), domains=[sending],
                         now=NOW).store
        assert any(f.observation.check_id == "mailbox_display_name_missing"
                   for f in store.all_open())
        for _ in range(3):
            rn.sweep(c.FixtureCollector(data=_data(list_smtp_accounts=named)),
                     domains=[sending], now=NOW, store=store)
        assert not any(f.observation.check_id == "mailbox_display_name_missing"
                       for f in store.all_open())

    def test_the_report_is_rendered_without_any_pii(self):
        report = rn.sweep(c.FixtureCollector(data=_data()), domains=[sending],
                          now=NOW)
        text = rn.render(report)
        assert "@example.com" not in text
        assert "mailbox_display_name_missing" in text


class TestTheDeclaredChecks:
    def test_every_emitted_check_is_declared(self):
        """A check absent from CHECKS can never resolve itself: the sweep
        would not know it ran. Caught at the runner, named, and the sweep
        fails rather than publishing a finding that can never close."""
        import types

        fake = types.SimpleNamespace(
            DOMAIN="sending", READS=sending.READS,
            CHECKS=frozenset({"something_else"}),
            run=sending.run)
        report = rn.sweep(c.FixtureCollector(data=_data()), domains=[fake], now=NOW)
        assert not report.verdict.passed
        assert "undeclared" in report.errored["sending"]

    def test_the_domain_declares_every_id_in_its_source(self):
        """Read as code, so a comment mentioning an id does not count."""
        import io
        import tokenize

        src = open(sending.__file__, "rb").read()
        emitted = set()
        toks = list(tokenize.tokenize(io.BytesIO(src).readline))
        for i, tok in enumerate(toks):
            if tok.type == tokenize.NAME and tok.string == "check_id":
                for nxt in toks[i + 1:i + 4]:
                    if nxt.type == tokenize.STRING:
                        emitted.add(nxt.string.strip('"\''))
                        break
        assert emitted, "found no check_id= in the source"
        assert emitted <= set(sending.CHECKS), emitted - set(sending.CHECKS)


class TestAllSevenAgents:
    def _world(self):
        from tests.test_auditor_domains import EMPTY_PAGE
        strat = {"total": 1, "limit": 50, "offset": 0, "has_more": False,
                 "items": [{"id": "s1", "product_name": "TopLine",
                            "status": "verified",
                            "campaign_state": "paused_manual"}]}
        return _data(
            list_strategies=strat,
            get_strategy={"product_name": "TopLine",
                          "campaign_pause_reason": "paused by user",
                          "budget_usd": 10.0, "spent_usd": 12.5},
            list_sequences={"total": 1, "limit": 50, "offset": 0,
                            "has_more": False, "items": [
                                {"id": "q1", "name": "Outreach",
                                 "channel": "email", "status": "draft",
                                 "enrollment_count": 142, "steps": [
                                     {"step_no": 1, "delay_days": 0,
                                      "untrusted_content": {
                                          "brief": "SIGN-OFF: always end with "
                                                   "the owner's name."}}]}]},
            list_leads=EMPTY_PAGE,
            list_review_queue={"total": 0, "items": []},
            get_pipeline_health_report={"findings": [], "actions": [],
                                        "checks_failed": []},
            list_workplaces={"items": [{"id": "w1", "is_personal": True,
                                        "role": "owner"}]},
            workspace_summary={})

    def test_seven_agents_run_and_the_sweep_is_trusted(self):
        from auditor.domains import ALL
        report = rn.sweep(c.FixtureCollector(data=self._world()),
                          domains=list(ALL), now=NOW)
        assert report.verdict.passed, report.verdict.reason
        assert report.errored == {}
        assert set(report.views_used) == {d.DOMAIN for d in ALL}

    def test_each_agents_view_log_holds_only_its_own_reads(self):
        from auditor.domains import ALL
        report = rn.sweep(c.FixtureCollector(data=self._world()),
                          domains=list(ALL), now=NOW)
        for domain in ALL:
            used = set(report.views_used[domain.DOMAIN])
            assert used <= domain.READS, (domain.DOMAIN, used - domain.READS)

    def test_one_crashed_agent_blocks_the_whole_sweep(self):
        """Not just its own findings: a silent check makes self-resolution
        unsound for every finding it owns, and a report that quietly omits a
        domain reads as a clean bill of health."""
        from auditor.domains import ALL
        world = self._world()
        del world["get_pipeline_health_report"]
        report = rn.sweep(c.FixtureCollector(data=world), domains=list(ALL),
                          now=NOW)
        assert not report.verdict.passed
        assert "platform" in report.errored
        assert report.published == []

    def test_the_rendered_report_carries_no_address(self):
        from auditor.domains import ALL
        report = rn.sweep(c.FixtureCollector(data=self._world()),
                          domains=list(ALL), now=NOW)
        text = rn.render(report)
        assert "@example.com" not in text
        assert "example.com" not in text
