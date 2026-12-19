"""A plan is built from a FRESH read, not from the finding's snapshot.

Two defects this pins, both found by running the CLI end to end:

* ``lower_cap_to_warmup_ramp`` -- one of the two fixes permitted to run by
  itself -- read ``ctx["warmup_daily_cap"]`` and ``ctx["mailboxes"]``,
  which nothing supplied. Every attempt returned REFUSED with a KeyError,
  so the fix could never once have run. A finding carries measurements and
  evidence, never rows (``auditor/record.py`` restricts what a check may
  write), so the rows have to come from a read.
* a plan built from the finding's snapshot acts on the state at SWEEP time.
  Between the sweep and the repair a person may have fixed it by hand, and
  the undo would then restore a value they deliberately changed.
"""
from __future__ import annotations

import pathlib

from auditor import collect as c, record as rec, sweep as sw
from auditor.domains import sending
from fixer import catalogue as cat, dispatch as dp, hands as hd

NOW = "2026-12-19T12:00:00+00:00"


def _world(limit: int = 50, created: str = "2026-12-17T00:00:00+00:00") -> dict:
    return {"list_smtp_accounts": {"count": 1, "active_count": 1, "accounts": [
        {"id": "mb-1", "email_address": "person1@example.com",
         "display_name": "A Person", "daily_limit": limit,
         "is_active": True, "sends_today": 0, "created_at": created}]}}


def _finding(check_id: str) -> sw.Finding:
    obs = rec.Observation(
        check_id=check_id, domain=sending.DOMAIN, subject="smtp_warmup",
        statement="a mailbox is inside the warm-up window above the ramp.",
        evidence=[rec.Evidence("api", "GET /smtp-accounts", observed_value="1")],
        suggested_fix="Lower it to the ramp.")
    return sw.Finding(fingerprint="fp-1", observation=obs, severity="major",
                      status="open", first_seen=1, last_seen=1)


class TestTheRampComesFromTheCheck:
    """A second hard-coded ramp in the catalogue would drift from the check's
    own constant silently, and the fix would then 'succeed' while leaving the
    finding open for ever.

    The first version of this asserted ``cat.WARMUP_RAMP is
    sending.WARMUP_DAILY_CAP`` -- which CANNOT FAIL. CPython interns small
    integers, so a hard-coded ``20`` is the same object as the constant's
    ``20`` and the identity holds. Sabotage caught it; review did not. So
    the binding is checked by reading the SOURCE, through ``tokenize`` and
    not a grep, which is the only way to tell a literal in the code from one
    in a comment or a docstring.
    """

    def test_the_value_agrees_with_the_check(self):
        assert cat.WARMUP_RAMP == sending.WARMUP_DAILY_CAP

    def test_the_catalogue_carries_no_ramp_literal_of_its_own(self):
        import io
        import tokenize
        src = pathlib.Path("fixer/catalogue.py").read_text()
        ramp = str(sending.WARMUP_DAILY_CAP)
        hits = [t for t in tokenize.generate_tokens(io.StringIO(src).readline)
                if t.type == tokenize.NUMBER and t.string == ramp]
        assert not hits, (
            f"fixer/catalogue.py writes the ramp {ramp} as a literal at "
            f"line(s) {[t.start[0] for t in hits]}; bind it to "
            f"sending.WARMUP_DAILY_CAP instead, or the two drift apart in "
            f"silence")

    def test_it_is_bound_to_the_checks_constant_by_name(self):
        src = pathlib.Path("fixer/catalogue.py").read_text()
        assert "WARMUP_RAMP = sending.WARMUP_DAILY_CAP" in src


class TestThePlanIsBuiltFromAFreshRead:
    def test_it_plans_without_a_context_dict(self):
        source = c.FixtureCollector(_world())
        out = dp.repair(_finding("mailbox_cap_above_warmup"), source=source,
                        domain=sending, now=NOW, hands=hd.RecordingHands())
        assert out.result != dp.REFUSED, out.detail
        assert "KeyError" not in out.detail

    def test_it_lowers_the_cap_to_the_ramp(self):
        hands = hd.RecordingHands()
        dp.repair(_finding("mailbox_cap_above_warmup"),
                  source=c.FixtureCollector(_world(limit=50)),
                  domain=sending, now=NOW, hands=hands)
        wrote = [k for _, k in hands.performed]
        assert wrote, "nothing was written"
        assert all(k["daily_limit"] == sending.WARMUP_DAILY_CAP for k in wrote)

    def test_the_undo_restores_the_exact_prior_value(self):
        source = c.FixtureCollector(_world(limit=37))
        plan = cat.for_check("mailbox_cap_above_warmup").plan(
            {"view": c.view_for(source, reads=sending.READS)})
        assert plan.steps
        for step in plan.steps:
            assert step.undo_kwargs["daily_limit"] == 37

    def test_a_mailbox_already_at_the_ramp_is_not_touched(self):
        """Re-reading means a cap a person has already lowered is left
        alone, where the sweep-time snapshot would have rewritten it."""
        source = c.FixtureCollector(_world(limit=sending.WARMUP_DAILY_CAP))
        plan = cat.for_check("mailbox_cap_above_warmup").plan(
            {"view": c.view_for(source, reads=sending.READS)})
        assert plan.steps == []

    def test_a_mailbox_out_of_the_warmup_window_is_not_touched(self):
        source = c.FixtureCollector(_world(created="2025-01-01T00:00:00+00:00"))
        plan = cat.for_check("mailbox_cap_above_warmup").plan(
            {"view": c.view_for(source, reads=sending.READS), "now": NOW})
        assert plan.steps == []


class TestTheReadStaysInsideTheDomainsBoundary:
    def test_the_plan_reads_only_what_its_own_domain_may_read(self):
        """The Fixer must not widen the Doctor's blind boundary: a plan for
        a `sending` finding reads what the sending agent reads, no more."""
        source = c.FixtureCollector(_world())
        view = c.view_for(source, reads=sending.READS)
        cat.for_check("mailbox_cap_above_warmup").plan({"view": view})
        assert set(view.calls) <= set(sending.READS)
