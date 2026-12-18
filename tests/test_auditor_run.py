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
        source = c.FixtureCollector(data=_data())
        report = rn.sweep(source, domains=[sending], now=NOW)
        assert report.views_used == {"sending": sorted(sending.READS & set(source.calls))}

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
