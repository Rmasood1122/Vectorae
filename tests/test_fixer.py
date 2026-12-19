"""The Fixer: a closed catalogue, an independent verifier, and a reversal.

The property that carries everything: "the agent says it fixed it" is never
accepted. A fix is confirmed only by re-running the ORIGINAL check against a
fresh read and finding its fingerprint absent.
"""
from __future__ import annotations

import pytest

from auditor import collect as c
from auditor import record as r
from auditor import sweep as s
from auditor.domains import ALL, sending
from fixer import catalogue as cat
from fixer import dispatch as dp
from fixer import hands as hd
from tests.doctor_world import breaking, healing

NOW = "2026-12-18T19:00:00+00:00"

YOUNG_WITH_HIGH_CAP = {
    "count": 1, "active_count": 1,
    "accounts": [{"id": "mb-1", "email_address": "a@example.com",
                  "display_name": "Real Person", "daily_limit": 25,
                  "is_active": True, "sends_today": 0,
                  "created_at": "2026-12-16T17:00:00+00:00"}],
}
FIXED_CAP = {**YOUNG_WITH_HIGH_CAP, "accounts": [
    {**YOUNG_WITH_HIGH_CAP["accounts"][0], "daily_limit": 20}]}
QUIET = {"total": 0, "limit": 50, "offset": 0, "has_more": False, "items": []}
APPROVAL = {"status": "approved", "valid_until": "2026-12-18T23:59:59+00:00",
            "approved_channels": ["email"], "queued": {}, "queued_total": 0}


def _world(boxes):
    return {"list_smtp_accounts": boxes, "list_messages": QUIET,
            "get_send_approval_state": APPROVAL, "get_pre_auth": {"active": False}}


def _finding(boxes=YOUNG_WITH_HIGH_CAP, check="mailbox_cap_above_warmup"):
    obs = [o for o in sending.run(
        c.view_for(c.FixtureCollector(data=_world(boxes)), reads=sending.READS),
        now=NOW) if o.check_id == check]
    assert obs, f"fixture did not produce {check}"
    store = s.Store()
    store.record_many(obs, ran=set(sending.CHECKS))
    return store.get(s.fingerprint(obs[0]))


class TestTheCatalogueIsClosed:
    def test_there_are_exactly_ten(self):
        assert len(cat.CATALOGUE) == 10

    def test_every_fix_answers_a_real_check(self):
        every_check = set().union(*(d.CHECKS for d in ALL))
        for fix in cat.CATALOGUE.values():
            assert fix.fixes in every_check, fix.fix_id

    def test_no_two_fixes_answer_the_same_check(self):
        seen = {}
        for fix in cat.CATALOGUE.values():
            assert fix.fixes not in seen, (fix.fixes, seen[fix.fixes])
            seen[fix.fixes] = fix.fix_id

    def test_every_fix_states_WHY_its_disposition(self):
        for fix in cat.CATALOGUE.values():
            assert len(fix.why.split()) >= 8, fix.fix_id

    def test_an_escalate_only_fix_may_not_plan_a_change(self):
        with pytest.raises(ValueError):
            cat.Fix("x", "mailbox_display_name_missing", cat.ESCALATE_ONLY,
                    "a reason long enough to pass the other test here",
                    plan=lambda ctx: None)

    def test_an_acting_fix_must_be_able_to_plan(self):
        with pytest.raises(ValueError):
            cat.Fix("x", "mailbox_cap_above_warmup", cat.AUTO,
                    "a reason long enough to pass the other test here")

    def test_a_finding_with_no_fix_is_reported_not_guessed_at(self):
        found = _finding(check="mailbox_display_name_missing",
                         boxes={"count": 1, "active_count": 1, "accounts": [
                             {"id": "mb-1", "email_address": "a@example.com",
                              "display_name": None, "daily_limit": 20,
                              "is_active": True, "sends_today": 0,
                              "created_at": "2020-01-01T00:00:00+00:00"}]})
        out = dp.repair(found, source=c.FixtureCollector(data={}),
                        domain=sending, now=NOW)
        assert out.result == dp.ESCALATED


class TestNothingWritesByDefault:
    def test_no_hands_means_no_change(self):
        found = _finding()
        out = dp.repair(found,
                        source=c.FixtureCollector(_world(YOUNG_WITH_HIGH_CAP)),
                        domain=sending, now=NOW)
        assert out.result == dp.NOT_FIXED
        assert "no hands are attached" in out.detail

    def test_a_fix_that_cannot_plan_reports_instead_of_crashing(self):
        """A crashed Fixer leaves every other finding unattempted, so a fix
        called without the facts it needs must report, not raise.

        CHANGED CASE: the fix used to fail for want of a context key. It
        now reads its own facts, so the real shape of this failure is a read
        that fails while the plan is being built -- the provider down at
        exactly that moment."""
        found = _finding()
        blind = c.view_for(c.FixtureCollector({}), reads=sending.READS)
        out = dp.repair(found, source=c.FixtureCollector(_world(FIXED_CAP)),
                        domain=sending, now=NOW, hands=hd.RecordingHands(),
                        context={"view": blind})
        assert out.result == dp.REFUSED, out.detail
        assert "could not plan" in out.detail

    def test_a_fix_may_not_name_a_write_outside_the_permitted_set(self):
        hands = hd.RecordingHands()
        with pytest.raises(hd.NotPermitted):
            hands.write("approve_message", message_id="m-1")

    def test_the_refusals_each_carry_a_reason(self):
        for tool, reason in hd.REFUSED_WITH_REASON.items():
            assert len(reason.split()) >= 5, tool

    def test_a_write_nobody_reasoned_about_is_refused(self):
        hands = hd.RecordingHands()
        with pytest.raises(hd.NotPermitted) as exc:
            hands.write("a_write_shipped_next_week")
        assert "on no permitted list" in str(exc.value)

    def test_the_fixer_may_never_send(self):
        for forbidden in ("approve_message", "bulk_approve_messages",
                          "resume_campaign"):
            assert forbidden not in hd.PERMITTED_WRITES
            assert forbidden in hd.REFUSED_WITH_REASON

    def test_the_fixer_may_never_write_prospect_facing_copy(self):
        assert "update_step_brief" in hd.REFUSED_WITH_REASON
        assert "copy" in hd.REFUSED_WITH_REASON["update_step_brief"]


class TestTheIndependentVerifier:
    def test_a_fix_whose_finding_is_gone_is_confirmed(self):
        found = _finding()
        world, hands = healing(_world(YOUNG_WITH_HIGH_CAP), _world(FIXED_CAP))
        out = dp.repair(found, source=world, domain=sending, now=NOW,
                        hands=hands)
        assert out.result == dp.FIXED, out.detail
        assert out.applied == ["update_smtp_account_status"]

    def test_a_fix_whose_finding_REMAINS_is_reversed(self):
        """The agent did the work, the world did not change, so the change is
        taken back. This is the case a self-reported 'done' would hide."""
        found = _finding()
        hands = hd.RecordingHands()
        out = dp.repair(found,
                        source=c.FixtureCollector(_world(YOUNG_WITH_HIGH_CAP)),
                        domain=sending, now=NOW, hands=hands)
        assert out.result == dp.NOT_FIXED
        assert out.reversed_steps == ["update_smtp_account_status"]
        assert len(hands.performed) == 2        # the change, then the undo

    def test_the_undo_restores_the_EXACT_prior_value(self):
        found = _finding()
        hands = hd.RecordingHands()
        dp.repair(found, source=c.FixtureCollector(_world(YOUNG_WITH_HIGH_CAP)),
                  domain=sending, now=NOW, hands=hands)
        assert hands.performed[-1][1]["daily_limit"] == 25

    def test_a_verifier_that_CANNOT_RUN_is_not_a_pass(self):
        found = _finding()
        world, hands = breaking(_world(YOUNG_WITH_HIGH_CAP))
        out = dp.repair(found, source=world, domain=sending, now=NOW,
                        hands=hands)
        assert out.result == dp.UNVERIFIABLE, out.detail

    def test_an_unverifiable_change_is_NOT_reversed_blindly(self):
        """Reversing on a failed read can undo something that did work."""
        found = _finding()
        world, hands = breaking(_world(YOUNG_WITH_HIGH_CAP))
        out = dp.repair(found, source=world, domain=sending, now=NOW,
                        hands=hands, context={"warmup_daily_cap": 20,
                                 "mailboxes": YOUNG_WITH_HIGH_CAP["accounts"]})
        assert out.reversed_steps == []
        assert len(hands.performed) == 1

    def test_the_verifier_never_asks_the_fixer(self):
        """Structural: dispatch re-runs the domain's own check. If it ever
        read a result the fixer reported, this would be the test to break."""
        import inspect
        src = inspect.getsource(dp._reverify)
        assert "domain.run" in src
        assert "hands" not in src


class TestAuthorization:
    def test_a_fix_needing_authorization_escalates_without_one(self):
        fix = cat.CATALOGUE["pause_overlapping_sequence"]
        assert fix.disposition == cat.NEEDS_AUTHORIZATION

    def test_silence_is_not_authorization(self):
        assert not dp.Authorizations().allows("pause_overlapping_sequence", "fp")

    def test_an_authorization_names_the_FINDING_not_just_the_fix(self):
        """R-G2, M-62: the requirement changed. A blanket per-fix grant
        authorizes pausing every cadence the Doctor ever reports."""
        granted = dp.Authorizations(
            granted=frozenset({("pause_draft_that_sends", "fp-1")}))
        assert granted.allows("pause_draft_that_sends", "fp-1")
        assert not granted.allows("pause_draft_that_sends", "fp-2")
        assert not granted.allows("pause_overlapping_sequence", "fp-1")

    def test_a_grant_is_spent_when_it_is_used(self):
        granted = dp.Authorizations(
            granted=frozenset({("pause_draft_that_sends", "fp-1")}))
        assert granted.consume("pause_draft_that_sends", "fp-1")
        assert not granted.allows("pause_draft_that_sends", "fp-1")

    def test_the_durable_store_has_the_same_interface(self):
        from fixer import authorize as az
        for name in ("allows", "consume", "granted_by"):
            assert hasattr(az.NoAuthorizations(), name)
            assert hasattr(az.SqlAuthorizations, name)


class TestAHalfAppliedPlanIsUndone:
    def test_a_failing_second_step_undoes_the_first(self):
        two = {"count": 2, "active_count": 2, "accounts": [
            {"id": "mb-1", "email_address": "a@example.com",
             "display_name": "A Person", "daily_limit": 25, "is_active": True,
             "sends_today": 0, "created_at": "2026-12-16T17:00:00+00:00"},
            {"id": "mb-2", "email_address": "b@example.com",
             "display_name": "B Person", "daily_limit": 30, "is_active": True,
             "sends_today": 0, "created_at": "2026-12-16T17:00:00+00:00"}]}
        found = _finding(boxes=two)

        class FailsSecond(hd.RecordingHands):
            def _do(self, tool, **kwargs):
                if len(self.performed) == 2:
                    raise RuntimeError("second write failed")
                return {"ok": True}

        hands = FailsSecond()
        out = dp.repair(found, source=c.FixtureCollector(data=_world(two)),
                        domain=sending, now=NOW, hands=hands,
                        context={"warmup_daily_cap": 20,
                                 "mailboxes": two["accounts"]})
        assert out.result == dp.NOT_FIXED
        assert "second write failed" in out.detail
        assert out.reversed_steps == ["update_smtp_account_status"]


class TestTheSpamExample:
    """The owner's own example, end to end: the Doctor finds a spam phrase,
    the Fixer holds the message, and the verifier confirms it."""

    def test_a_spam_phrase_in_a_queued_body_has_an_auto_fix(self):
        fix = cat.for_check("spam_phrase_in_queued_body")
        assert fix is not None and fix.disposition == cat.AUTO

    def test_that_fix_holds_rather_than_rewriting(self):
        plan = cat.CATALOGUE["hold_message_with_spam_phrase"].plan(
            {"sequence_id": "q1", "fix_id": "hold_message_with_spam_phrase"})
        assert [st.tool for st in plan.steps] == ["pause_sequence"]
        assert plan.reversible
        # It holds. It does not touch the body, and it cannot: writing copy
        # is refused at the hands, not merely avoided here.
        assert "update_step_brief" in hd.REFUSED_WITH_REASON

    def test_a_spam_phrase_in_a_BRIEF_can_only_escalate(self):
        """Different remedy, deliberately: rewriting a brief is writing
        prospect-facing copy."""
        fix = cat.for_check("spam_phrase_in_brief")
        assert fix.disposition == cat.ESCALATE_ONLY


class TestTheOwnersExampleEndToEnd:
    """Doctor finds a spam phrase in a queued body -> Fixer holds the
    sequence -> an independent verifier re-reads and confirms it.

    The whole chain, with no step trusting the one before it.
    """

    from auditor.domains import copy as _copy

    def _world(self, body, *, queue=True):
        return {
            "list_strategies": {"total": 1, "limit": 50, "offset": 0,
                                "has_more": False, "items": [{"id": "s1"}]},
            "list_sequences": {"total": 1, "limit": 50, "offset": 0,
                               "has_more": False, "items": [
                                   {"id": "q1", "name": "Outreach",
                                    "steps": [{"step_no": 1,
                                               "untrusted_content": {
                                                   "brief": "Keep it short."}}]}]},
            "list_review_queue": ({"total": 1, "items": [
                {"id": "rv-1", "message_id": "m-1", "status": "pending",
                 "untrusted_content": {"body": body}}]} if queue
                else {"total": 0, "items": []}),
        }

    def _finding(self, world):
        from auditor.domains import copy
        obs = [o for o in copy.run(
            c.view_for(c.FixtureCollector(data=world), reads=copy.READS), now=NOW)
            if o.check_id == "spam_phrase_in_queued_body"]
        assert obs, "the Doctor did not find the spam phrase"
        store = s.Store()
        store.record_many(obs, ran=set(copy.CHECKS))
        return store.get(s.fingerprint(obs[0]))

    def test_the_doctor_finds_it_and_the_fixer_holds_it(self):
        from auditor.domains import copy
        dirty = self._world("Act now for a guaranteed result.")
        found = self._finding(dirty)
        hands = hd.RecordingHands()
        # After the hold, the message is no longer pending, so the Doctor's
        # own check no longer yields it -- which is what the verifier reads.
        after = self._world("Act now for a guaranteed result.", queue=False)
        out = dp.repair(found, source=c.FixtureCollector(data=after),
                        domain=copy, now=NOW, hands=hands,
                        context={"sequence_id": "q1"})
        assert out.result == dp.FIXED, out.detail
        assert hands.performed == [("pause_sequence", {"sequence_id": "q1"})]

    def test_if_the_hold_did_not_take_the_change_is_reversed(self):
        from auditor.domains import copy
        dirty = self._world("Act now for a guaranteed result.")
        found = self._finding(dirty)
        hands = hd.RecordingHands()
        out = dp.repair(found, source=c.FixtureCollector(data=dirty),
                        domain=copy, now=NOW, hands=hands,
                        context={"sequence_id": "q1"})
        assert out.result == dp.NOT_FIXED
        assert [t for t, _ in hands.performed] == ["pause_sequence", "resume_sequence"]

    def test_the_fixer_never_touched_the_body(self):
        from auditor.domains import copy
        dirty = self._world("Act now for a guaranteed result.")
        found = self._finding(dirty)
        hands = hd.RecordingHands()
        dp.repair(found, source=c.FixtureCollector(data=self._world("x", queue=False)),
                  domain=copy, now=NOW, hands=hands, context={"sequence_id": "q1"})
        for tool, _ in hands.performed:
            assert "brief" not in tool and "approve" not in tool


class TestNoDeadCodeInTheWriteSurface:
    """A dead allowlist beside a live one is the next reader's trap: it
    looks authoritative and governs nothing. `REVERSIBLE_WRITES` was exactly
    that -- a tool-to-undo map nothing consulted, while the real reversal
    lives per Step in the plan."""

    def test_the_only_lists_are_the_ones_that_govern(self):
        import pathlib
        src = pathlib.Path("fixer/hands.py").read_text()
        assert "REVERSIBLE_WRITES" not in src
        assert "PERMITTED_WRITES" in src and "REFUSED_WITH_REASON" in src

    def test_every_permitted_write_is_reachable_from_some_fix(self):
        """A permitted write no fix can make is a widened surface with no
        purpose."""
        planned = set()
        for fix in cat.CATALOGUE.values():
            if fix.plan is None:
                continue
            probe_view = c.view_for(
                c.FixtureCollector(_world(YOUNG_WITH_HIGH_CAP)),
                reads=sending.READS)
            for ctx in ({"sequence_id": "q1", "fix_id": fix.fix_id},
                        {"fix_id": fix.fix_id, "view": probe_view,
                         "now": NOW, "sequence_id": "q1"}):
                try:
                    plan = fix.plan(ctx)
                except Exception:          # noqa: BLE001, S112
                    continue
                for step in plan.steps:
                    planned.add(step.tool)
                    if step.undo_tool:
                        planned.add(step.undo_tool)
        assert hd.PERMITTED_WRITES <= planned, hd.PERMITTED_WRITES - planned
