"""The entrypoint: a sweep anyone can run, and what it refuses.

Two properties matter more than the output:

* a command-line flag must not be able to attach hands. An operator who
  wants the Fixer to act wires it in their own code; a `--write` flag is
  how an unattended cron job acquires hands by accident.
* the demo world must hold DEFECTS. A demo of a clean account proves the
  sweep runs and teaches nothing about what it finds.
"""
from __future__ import annotations

import pytest

from auditor import demo, run, collect
from auditor.domains import ALL
from fixer import hands as hd

NOW = "2026-12-19T12:00:00+00:00"


class TestTheDemoWorld:
    def test_it_answers_every_read_the_domains_make(self):
        world = demo.fixture_world()
        c = collect.FixtureCollector(world)
        missing = []
        for domain in ALL:
            try:
                domain.run(collect.view_for(c, reads=domain.READS), now=NOW)
            except collect.OutOfBoundary as exc:       # a read it may not make
                raise AssertionError(str(exc)) from exc
            except collect.CollectionFailed as exc:
                missing.append(str(exc))
        assert not missing, missing

    def test_it_holds_real_defects(self):
        """A clean demo world is a demo of nothing."""
        report = run.sweep(collect.FixtureCollector(demo.fixture_world()),
                           domains=list(ALL), now=NOW)
        assert report.published, "the demo world produced no findings"
        assert report.verdict.passed, report.verdict.reason
        assert not report.errored, report.errored

    def test_the_display_name_defect_is_among_them(self):
        """The defect that started this is what the demo must show."""
        report = run.sweep(collect.FixtureCollector(demo.fixture_world()),
                           domains=list(ALL), now=NOW)
        codes = {f.observation.check_id for f in report.published}
        assert "mailbox_display_name_missing" in codes

    def test_every_address_in_it_is_synthetic(self):
        """R-S5: no real customer, lead or user data, anywhere."""
        import json
        text = json.dumps(demo.fixture_world())
        for at in text.split("@")[1:]:
            host = at.split('"')[0].split(" ")[0].rstrip(".,;")
            assert host.endswith(("example.com", "leadpilot.dev")), host


class TestTheEntrypointCannotAcquireHands:
    def test_no_flag_attaches_hands(self):
        """Grep the source: no branch may construct ConnectorHands."""
        import pathlib
        src = pathlib.Path("auditor/__main__.py").read_text()
        assert "ConnectorHands(" not in src, (
            "the CLI must not construct live hands -- an operator wires "
            "them in their own code, so an unattended run cannot acquire "
            "them from a flag")

    def test_no_hands_refuses_every_permitted_write(self):
        h = hd.NoHands()
        for tool in sorted(hd.PERMITTED_WRITES):
            with pytest.raises(hd.HandsNotAttached):
                h.write(tool)
