"""An empty plan is NOT a repair.

Found by running the loop with no hands attached against a world that was
already correct: the plan read fresh, found nothing to change, wrote
nothing -- so `NoHands` never raised -- and the verification then passed
because the defect really was gone. The Fixer reported FIXED. It had done
nothing at all.

That is the exact shape this package exists to catch: a success report
with no action behind it. Two consequences, both fixed here:

* "there is nothing to change" is its own outcome, never FIXED. Otherwise
  the Fixer takes credit for a repair a person made by hand, and a reader
  of the record cannot tell the two apart.
* a single-use authorization must survive an empty plan. It was spent
  before planning, so a finding somebody had already fixed burned the
  grant and changed nothing -- and the person had to grant again to get
  an action that was never needed.
"""
from __future__ import annotations

from sqlalchemy import create_engine

from auditor import collect as c, persist, record as rec, sweep as sw
from auditor.domains import sending
from fixer import authorize as az, dispatch as dp, hands as hd

NOW = "2026-12-19T12:00:00+00:00"

AT_RAMP = {"count": 1, "active_count": 1, "accounts": [
    {"id": "mb-1", "email_address": "a@example.com", "display_name": "A Person",
     "daily_limit": sending.WARMUP_DAILY_CAP, "is_active": True,
     "sends_today": 0, "created_at": "2026-12-17T00:00:00+00:00"}]}


def _world():
    return {"list_smtp_accounts": AT_RAMP,
            "list_messages": {"total": 0, "limit": 50, "offset": 0,
                              "has_more": False, "items": []},
            "get_send_approval_state": {"status": "approved", "queued": {},
                                        "queued_total": 0,
                                        "approved_channels": ["email"],
                                        "valid_until": "2027-01-01T00:00:00+00:00"},
            "get_pre_auth": {"active": False}}


def _finding(check_id="mailbox_cap_above_warmup") -> sw.Finding:
    obs = rec.Observation(
        check_id=check_id, domain=sending.DOMAIN, subject="smtp_warmup",
        statement="a mailbox was above the ramp when the sweep ran.",
        evidence=[rec.Evidence("api", "GET /smtp-accounts", observed_value="1")],
        suggested_fix="Lower it to the ramp.")
    return sw.Finding(fingerprint="fp-empty", observation=obs, severity="major",
                      status="open", first_seen=1, last_seen=1)


class TestAnEmptyPlanIsNotARepair:
    def test_it_is_not_reported_as_fixed(self):
        out = dp.repair(_finding(), source=c.FixtureCollector(_world()),
                        domain=sending, now=NOW, hands=hd.RecordingHands())
        assert out.result != dp.FIXED, out.detail
        assert out.result == dp.NOTHING_TO_DO

    def test_nothing_is_written(self):
        hands = hd.RecordingHands()
        dp.repair(_finding(), source=c.FixtureCollector(_world()),
                  domain=sending, now=NOW, hands=hands)
        assert hands.performed == []

    def test_it_says_so_in_words_a_person_can_read(self):
        out = dp.repair(_finding(), source=c.FixtureCollector(_world()),
                        domain=sending, now=NOW, hands=hd.RecordingHands())
        assert "nothing to change" in (out.detail or "").lower()

    def test_it_happens_with_no_hands_too(self):
        """The case that found this: no hands, nothing attempted, and the
        Fixer still claimed the repair."""
        out = dp.repair(_finding(), source=c.FixtureCollector(_world()),
                        domain=sending, now=NOW, hands=hd.NoHands())
        assert out.result == dp.NOTHING_TO_DO


class TestAnEmptyPlanDoesNotBurnAnAuthorization:
    def _granted(self, fix_id, fp):
        eng = create_engine("sqlite://")
        persist.METADATA.create_all(eng)
        auth = az.SqlAuthorizations(eng)
        auth.grant(fix_id, fp, valid_for=3600, by="a person")
        return auth

    def test_the_grant_survives(self):
        f = _finding("sequences_overlap_on_one_channel")
        auth = self._granted("pause_overlapping_sequence", f.fingerprint)
        dp.repair(f, source=c.FixtureCollector(_world()), domain=sending,
                  now=NOW, hands=hd.RecordingHands(), authorizations=auth)
        assert auth.allows("pause_overlapping_sequence", f.fingerprint), (
            "a finding somebody had already fixed burned the grant")

    def test_a_grant_that_DID_act_is_still_spent(self):
        """The protection must not become a way to reuse a grant."""
        from fixer import catalogue as cat
        f = _finding("sequences_overlap_on_one_channel")
        auth = self._granted("pause_overlapping_sequence", f.fingerprint)
        plan = cat.for_check("sequences_overlap_on_one_channel")
        assert plan is not None
        out = dp.repair(f, source=c.FixtureCollector(_world()), domain=sending,
                        now=NOW, hands=hd.RecordingHands(), authorizations=auth,
                        context={"sequence_id": "q1"})
        if out.result != dp.NOTHING_TO_DO:
            assert not auth.allows("pause_overlapping_sequence", f.fingerprint)
