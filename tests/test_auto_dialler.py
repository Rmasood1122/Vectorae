"""The automatic dialler (docs/features/auto-dialler.md).

What must hold:
  * it is OFF by default and one settings read is all it costs while off;
  * a dial needs three switches (calling on, dialler on, the account's plan)
    AND a monthly budget; a budget of 0 dials nothing;
  * every gate the sequence phone path and "Call now" apply refuses a dial
    here too -- one test per gate, each naming the refusal it expects, so
    removing a gate turns exactly its test red;
  * one lead is dialled at most once: a claim is committed before the dial,
    released only on a definite failure, and never after an unknown outcome;
  * an account only ever dials its own leads and only its own spend counts.

Every test pins `now` (MEMORY M-69, M-102). No network, no model: FakeClaude
and a fake voice provider.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.integrations.voice_providers import VoiceProviderError
from app.services import auto_dialler, call_gate, phone_calls, system_settings

from .conftest import NOW

UTC = timezone.utc
RATE = 0.15            # the default voice_cost_per_minute
#: What one call with no stored duration is counted at: the provider's limit.
WORST = auto_dialler.MAX_CALL_MINUTES * RATE
#: Where a test lead is, on its own record. NOW is Tuesday 10:00 UTC, 11:00 in
#: London and inside the 9-17 window; the dialler refuses a lead whose zone
#: is not its own (`timezone_unknown`), so every lead a test dials carries one.
ZONE = "Europe/London"
#: Far above anything a test spends: a call in flight is reserved at WORST, so
#: the day's share must hold a full day of them for the 273 to be the bound.
BUDGET = 100_000.0


class FakeVoice:
    def __init__(self, provider="vapi", fail=None, can_call=True, voice_id="v1"):
        self.provider, self.fail, self.can_call, self.voice_id = provider, fail, can_call, voice_id
        self.calls = []

    def create_call(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise self.fail
        return {"id": f"{self.provider}-call-{len(self.calls)}", "status": "queued"}

    def tts(self, text):
        return b"ID3fake-mp3"


@pytest.fixture()
def voice(monkeypatch, tmp_path):
    from app.config import settings

    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    vapi, eleven = FakeVoice("vapi"), FakeVoice("elevenlabs", can_call=False)
    monkeypatch.setattr("app.integrations.voice_providers.get_clients",
                        lambda db, user_id=None: (vapi, eleven))
    return vapi


@pytest.fixture()
def owner(db_session, test_user):
    test_user.plan = m.PlanTier.SCALE
    db_session.commit()
    return test_user


@pytest.fixture()
def ready(db_session, owner, voice, fake_claude):
    """All three switches on and a budget far above anything a test spends."""
    system_settings.set(db_session, "phone_calling_enabled", True)
    system_settings.set(db_session, auto_dialler.FLAG, True)
    system_settings.set(db_session, auto_dialler.BUDGET_SETTING, BUDGET)
    return owner


def make_lead(db, strategy, n=1, zone=ZONE, **kw):
    enrichment = {**({"timezone": zone} if zone else {}), **(kw.pop("enrichment_json", None) or {})}
    values = dict(enrichment_json=enrichment or None,
                  strategy_id=strategy.id, source="apollo", external_id=f"AD{n}",
                  full_name=f"Test Person {n}", company=f"Example Co {n}",
                  phone=f"+1 512 555 01{n:02d}", email=f"person{n}@example.com",
                  status=m.LeadStatus.VERIFIED, phone_consent_at=NOW - timedelta(days=1),
                  phone_consent_source="web form", created_at=NOW - timedelta(days=2, minutes=n))
    values.update(kw)
    lead = m.Lead(**values)
    db.add(lead)
    db.commit()
    return lead


def other_account(db, email="other-dialler@example.com", plan=m.PlanTier.SCALE):
    user = m.User(email=email, email_verified=True, plan=plan)
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name="Other Product", description="other",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=m.StrategyStatus.VERIFIED)
    db.add(strategy)
    db.commit()
    return user, strategy


def run(db, now=NOW):
    return auto_dialler.sweep(db, now=now)


def of(result, user):
    return result["results"][str(user.id)]


def refused(result, user):
    return of(result, user)["refused"]


def blocked_by(db, result, user):
    """The account-level reason a sweep dialled nothing for `user` -- and
    proof it was refused BEFORE any lead was claimed. `call_gate.place` would
    refuse several of these again at the dial; without the no-claim check a
    dialler that had lost its own gate would still pass."""
    row = of(result, user)
    assert row["dialled"] == 0 and row["quota"] == 0 and row["refused"] == {}, row
    assert db.query(m.AutoDialClaim).filter_by(owner_id=user.id).count() == 0
    return row["blocked"]


# ---------------------------------------------------------------------------
# The switches
# ---------------------------------------------------------------------------


class TestSwitches:
    def test_defaults_keep_everything_off(self):
        assert system_settings.DEFAULTS[auto_dialler.FLAG][0] is False
        assert system_settings.DEFAULTS[auto_dialler.BUDGET_SETTING][0] == 0.0
        assert system_settings.DEFAULTS["phone_calling_enabled"][0] is False
        assert system_settings.DEFAULTS["phone_require_consent"][0] is True
        assert "auto_dialler_daily_budget_usd" not in system_settings.DEFAULTS

    def test_off_by_default_costs_one_settings_read(self, db_session, owner, voice, fake_claude,
                                                    verified_strategy, monkeypatch):
        make_lead(db_session, verified_strategy)
        system_settings.set(db_session, "phone_calling_enabled", True)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 1000.0)
        reads = []
        real = system_settings.get
        monkeypatch.setattr(system_settings, "get",
                            lambda db, key: (reads.append(key), real(db, key))[1])
        assert run(db_session) == {"skipped": "disabled"}
        assert reads == [auto_dialler.FLAG]
        assert voice.calls == []

    def test_calling_switch_off_dials_nothing(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy)
        system_settings.set(db_session, "phone_calling_enabled", False)
        assert blocked_by(db_session, run(db_session), ready) == "calling_off"
        assert voice.calls == []

    def test_all_three_on_with_a_budget_dials(self, db_session, ready, voice, verified_strategy):
        lead = make_lead(db_session, verified_strategy)
        result = run(db_session)
        assert of(result, ready)["dialled"] == 1 and result["dialled"] == 1
        assert [c["to_number"] for c in voice.calls] == ["+15125550101"]
        call = db_session.query(m.Call).one()
        assert call.lead_id == lead.id and call.user_id == ready.id
        assert call.status == "ringing"
        # The AI disclosure opens the call (R-L1), as on every other call.
        assert "AI assistant" in voice.calls[0]["first_message"]

    @pytest.mark.parametrize("plan", [m.PlanTier.FREE, m.PlanTier.STARTER, m.PlanTier.GROWTH])
    def test_a_plan_without_calling_dials_nothing(self, db_session, ready, voice,
                                                  verified_strategy, plan):
        make_lead(db_session, verified_strategy)
        ready.plan = plan
        db_session.commit()
        assert blocked_by(db_session, run(db_session), ready) == "plan_not_entitled"
        assert voice.calls == []

    def test_a_growth_account_an_admin_allowed_dials(self, db_session, ready, voice,
                                                     verified_strategy):
        make_lead(db_session, verified_strategy)
        ready.plan = m.PlanTier.GROWTH
        ready.cold_calling_allowed = True
        db_session.commit()
        assert of(run(db_session), ready)["dialled"] == 1

    def test_a_suspended_account_dials_nothing(self, db_session, ready, voice,
                                               verified_strategy):
        make_lead(db_session, verified_strategy)
        ready.is_suspended = True
        db_session.commit()
        assert blocked_by(db_session, run(db_session), ready) == "account_suspended"
        assert voice.calls == []


# ---------------------------------------------------------------------------
# Account gates
# ---------------------------------------------------------------------------


class TestAccountGates:
    def test_calls_paused_after_a_disclosure_incident(self, db_session, ready, voice,
                                                      verified_strategy, monkeypatch):
        make_lead(db_session, verified_strategy)
        monkeypatch.setattr("app.services.voice_twin.calls_paused", lambda db, uid: True)
        assert blocked_by(db_session, run(db_session), ready) == "calls_paused"
        assert voice.calls == []

    def test_no_provider_configured(self, db_session, ready, voice, verified_strategy,
                                    monkeypatch):
        make_lead(db_session, verified_strategy)
        monkeypatch.setattr("app.integrations.voice_providers.get_clients",
                            lambda db, user_id=None: (None, None))
        assert blocked_by(db_session, run(db_session), ready) == "no_provider"

    def test_daily_limit_reached(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy)
        system_settings.set(db_session, "phone_daily_call_limit", 2)
        assert phone_calls.reserve_call_slot(db_session, ready.id, now=NOW)
        assert phone_calls.reserve_call_slot(db_session, ready.id, now=NOW)
        assert blocked_by(db_session, run(db_session), ready) == "daily_limit_reached"
        assert voice.calls == []

    def test_the_273_is_shared_with_call_now_and_sequence_calls(self, db_session, ready, voice,
                                                                verified_strategy):
        """One counter: a slot another path took is a slot the dialler lacks,
        and a dial takes a slot the other paths then lack."""
        for n in range(1, 4):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 2)
        assert phone_calls.reserve_call_slot(db_session, ready.id, now=NOW)   # "Call now"
        assert of(run(db_session), ready)["dialled"] == 1
        assert not phone_calls.reserve_call_slot(db_session, ready.id, now=NOW)

    def test_daily_send_approval_holds_the_phone_channel(self, db_session, ready, voice,
                                                         verified_strategy, monkeypatch):
        from app.services import daily_send_approval

        make_lead(db_session, verified_strategy)
        monkeypatch.setattr(daily_send_approval, "enabled", lambda db: True)
        assert blocked_by(db_session, run(db_session), ready) == "awaiting_send_approval"
        assert voice.calls == []
        # Approving email only does not approve calls.
        daily_send_approval.approve(db_session, ready.id, actor_id=ready.id,
                                    channels=["email"], now=NOW)
        assert blocked_by(db_session, run(db_session), ready) == "channel_not_approved"
        daily_send_approval.approve(db_session, ready.id, actor_id=ready.id,
                                    channels=["phone"], now=NOW)
        assert of(run(db_session), ready)["dialled"] == 1

    def test_an_approval_lookup_error_fails_closed(self, db_session, ready, voice,
                                                   verified_strategy, monkeypatch):
        from app.services import daily_send_approval

        make_lead(db_session, verified_strategy)

        def boom(*a, **k):
            raise RuntimeError("db down")

        monkeypatch.setattr(daily_send_approval, "channel_hold", boom)
        assert blocked_by(db_session, run(db_session), ready) == "send_approval_unavailable"
        assert voice.calls == []


# ---------------------------------------------------------------------------
# Lead gates -- one test per gate
# ---------------------------------------------------------------------------


class TestLeadGates:
    def _one(self, db, ready, voice, expected, calls=0):
        """The gate names its reason for the one lead on file, and a sweep
        dials nothing. A lead the sweep's pre-filter already left out
        (status, campaign, a final claim) is not counted by the sweep, so the
        reason is asked of the gate itself -- which is what a removed gate
        turns red."""
        lead = db.query(m.Lead).one()
        assert auto_dialler.lead_refusal(db, ready, lead, NOW) == expected
        result = run(db)
        assert refused(result, ready) in ({expected: 1}, {}), result
        assert of(result, ready)["dialled"] == 0
        assert voice.calls == []
        assert db.query(m.Call).count() == calls

    def test_no_consent(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy, phone_consent_at=None)
        self._one(db_session, ready, voice, "no_consent")

    def test_consent_is_asked_of_phone_calls_consent_ok(self, db_session, ready, voice,
                                                        verified_strategy, monkeypatch):
        """The dialler has no consent rule of its own."""
        make_lead(db_session, verified_strategy)
        monkeypatch.setattr(phone_calls, "consent_ok", lambda db, lead: False)
        self._one(db_session, ready, voice, "no_consent")

    def test_no_dialable_number(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy, phone="12")
        self._one(db_session, ready, voice, "no_number")

    def test_do_not_call(self, db_session, ready, voice, verified_strategy):
        from app.services import do_not_call

        make_lead(db_session, verified_strategy, status=m.LeadStatus.CONTACTED)
        db_session.add(m.SuppressionEntry(phone="+15125550101", reason=do_not_call.REASON))
        db_session.commit()
        self._one(db_session, ready, voice, "do_not_call")

    def test_suppressed(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy)
        db_session.add(m.SuppressionEntry(email="person1@example.com", reason="unsubscribed"))
        db_session.commit()
        self._one(db_session, ready, voice, "suppressed")

    def test_dropped_lead(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy, status=m.LeadStatus.DROPPED)
        self._one(db_session, ready, voice, "lead_dropped")

    @pytest.mark.parametrize("status", [m.LeadStatus.CLOSED_WON, m.LeadStatus.CLOSED_LOST,
                                        m.LeadStatus.DISQUALIFIED])
    def test_closed_or_disqualified_lead(self, db_session, ready, voice, verified_strategy,
                                         status):
        make_lead(db_session, verified_strategy, status=status)
        self._one(db_session, ready, voice, "lead_closed")

    @pytest.mark.parametrize("status", [m.LeadStatus.SOURCED, m.LeadStatus.REPLIED,
                                        m.LeadStatus.MEETING_BOOKED])
    def test_a_status_the_dialler_does_not_call(self, db_session, ready, voice,
                                                verified_strategy, status):
        make_lead(db_session, verified_strategy, status=status)
        self._one(db_session, ready, voice, "lead_status_not_diallable")

    def test_paused_campaign(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy)
        verified_strategy.campaign_state = "paused_manual"
        db_session.commit()
        self._one(db_session, ready, voice, "campaign_paused")

    def test_outside_the_leads_send_window(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy)
        saturday = NOW + timedelta(days=4)
        assert saturday.weekday() == 5
        result = run(db_session, now=saturday)
        assert refused(result, ready) == {"outside_window": 1} and voice.calls == []
        night = NOW.replace(hour=3)
        assert refused(run(db_session, now=night), ready) == {"outside_window": 1}
        assert voice.calls == []

    def test_no_permitted_window_under_the_compliance_rules(self, db_session, ready, voice,
                                                            verified_strategy, monkeypatch):
        from app.services import compliance_rules

        make_lead(db_session, verified_strategy)
        closed = compliance_rules.Effective(12, 12, True, None, False, 0.05)
        monkeypatch.setattr(compliance_rules, "resolve", lambda *a, **k: closed)
        self._one(db_session, ready, voice, "no_send_window")

    def test_already_called(self, db_session, ready, voice, verified_strategy):
        lead = make_lead(db_session, verified_strategy)
        db_session.add(m.Call(lead_id=lead.id, strategy_id=verified_strategy.id,
                              user_id=ready.id, provider="vapi", to_number="+15125550101",
                              status="ended", created_at=NOW - timedelta(days=40)))
        db_session.commit()
        self._one(db_session, ready, voice, "already_called", calls=1)

    def test_a_lead_with_a_phone_step_in_a_sequence_is_left_to_it(self, db_session, ready, voice,
                                                                  verified_strategy):
        lead = make_lead(db_session, verified_strategy)
        seq = m.Sequence(strategy_id=verified_strategy.id, channel=m.ChannelType.PHONE,
                         name="Calls", status=m.SequenceStatus.ACTIVE)
        db_session.add(seq)
        db_session.flush()
        db_session.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead.id))
        db_session.add(m.Message(sequence_id=seq.id, lead_id=lead.id, step_no=1,
                                 channel=m.ChannelType.PHONE, scheduled_at=NOW,
                                 template="intro call", status=m.MessageStatus.SCHEDULED))
        db_session.commit()
        self._one(db_session, ready, voice, "in_phone_sequence")

    def _enrolled(self, db, strategy, lead, *, seq_status=m.SequenceStatus.ACTIVE,
                  status=m.EnrollmentStatus.ACTIVE):
        seq = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name="Mail",
                         status=seq_status)
        db.add(seq)
        db.flush()
        db.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead.id, status=status))
        db.commit()

    def test_a_stopped_enrollment(self, db_session, ready, voice, verified_strategy):
        lead = make_lead(db_session, verified_strategy, status=m.LeadStatus.CONTACTED)
        self._enrolled(db_session, verified_strategy, lead, status=m.EnrollmentStatus.STOPPED)
        self._one(db_session, ready, voice, "enrollment_stopped")

    def test_a_paused_enrollment(self, db_session, ready, voice, verified_strategy):
        lead = make_lead(db_session, verified_strategy, status=m.LeadStatus.CONTACTED)
        self._enrolled(db_session, verified_strategy, lead, status=m.EnrollmentStatus.PAUSED)
        self._one(db_session, ready, voice, "enrollment_paused")

    @pytest.mark.parametrize("seq_status", [m.SequenceStatus.PAUSED, m.SequenceStatus.COMPLETED])
    def test_a_stopped_sequence(self, db_session, ready, voice, verified_strategy, seq_status):
        lead = make_lead(db_session, verified_strategy, status=m.LeadStatus.CONTACTED)
        self._enrolled(db_session, verified_strategy, lead, seq_status=seq_status)
        self._one(db_session, ready, voice, "sequence_stopped")

    def test_an_active_enrollment_does_not_stop_a_call(self, db_session, ready, voice,
                                                       verified_strategy):
        lead = make_lead(db_session, verified_strategy, status=m.LeadStatus.CONTACTED)
        self._enrolled(db_session, verified_strategy, lead)
        assert of(run(db_session), ready)["dialled"] == 1

    def test_an_imported_customer_is_never_called(self, db_session, ready, voice,
                                                  verified_strategy, monkeypatch):
        make_lead(db_session, verified_strategy)
        monkeypatch.setattr("app.services.local_business.channel_refusal",
                            lambda lead, channel: "customers are not called")
        self._one(db_session, ready, voice, "customer_no_calls")

    def test_the_accounts_exclusion_list(self, db_session, ready, voice, verified_strategy,
                                         monkeypatch):
        make_lead(db_session, verified_strategy)
        monkeypatch.setattr("app.services.guardrails.send_block", lambda db, lead, s: object())
        self._one(db_session, ready, voice, "excluded")

    def test_a_person_who_left_the_company(self, db_session, ready, voice, verified_strategy,
                                           monkeypatch):
        make_lead(db_session, verified_strategy)
        monkeypatch.setattr("app.services.champion_tracker.departure_block",
                            lambda db, lead, s: object())
        self._one(db_session, ready, voice, "left_company")

    def test_an_opt_out_on_an_earlier_record(self, db_session, ready, voice, verified_strategy,
                                             monkeypatch):
        make_lead(db_session, verified_strategy)
        monkeypatch.setattr("app.services.champion_tracker.derived_opt_out",
                            lambda db, lead, owner: "earlier record")
        self._one(db_session, ready, voice, "opted_out_earlier")

    def test_a_gate_that_cannot_be_read_fails_closed(self, db_session, ready, voice,
                                                     verified_strategy, monkeypatch):
        make_lead(db_session, verified_strategy)

        def boom(*a, **k):
            raise RuntimeError("lookup failed")

        monkeypatch.setattr("app.services.guardrails.send_block", boom)
        self._one(db_session, ready, voice, "gate_error")

    def test_a_call_only_lead_with_consent_is_dialled(self, db_session, ready, voice,
                                                      verified_strategy):
        """The reason the dialler cannot go through a sequence: this lead can
        never be enrolled (docs/features/call-only-leads.md)."""
        from app.services import lead_status

        lead = make_lead(db_session, verified_strategy, email=None,
                         status=m.LeadStatus.FLAGGED,
                         enrichment_json={lead_status.STATUS_HOLD: lead_status.CALL_ONLY})
        assert lead_status.is_call_only(lead)
        assert of(run(db_session), ready)["dialled"] == 1
        db_session.refresh(lead)
        assert lead.status is m.LeadStatus.FLAGGED       # still never enrollable

    def test_a_flagged_lead_held_for_another_reason_is_not_dialled(self, db_session, ready,
                                                                   voice, verified_strategy):
        make_lead(db_session, verified_strategy, status=m.LeadStatus.FLAGGED)
        self._one(db_session, ready, voice, "lead_status_not_diallable")


# ---------------------------------------------------------------------------
# What the script may say
# ---------------------------------------------------------------------------


class TestScriptChecks:
    def test_the_script_is_claim_verified_before_the_dial(self, db_session, ready, voice,
                                                          verified_strategy, monkeypatch):
        from app.services import claim_verification

        make_lead(db_session, verified_strategy)
        seen = []

        def enforce(session, *, strategy, lead, message, channel, fields, decisions_out=None):
            seen.append((channel, sorted(fields), len(voice.calls)))
            out = dict(fields)
            for key in out:
                if key.startswith("item:"):
                    out[key] = ""                     # an unsupported talking point is dropped
            return out

        monkeypatch.setattr(claim_verification, "enforce", enforce)
        assert of(run(db_session), ready)["dialled"] == 1
        assert seen and seen[0][0] == "phone" and seen[0][2] == 0   # before the provider
        assert "first_message" in seen[0][1] and "voicemail" in seen[0][1]
        assert db_session.query(m.Call).one().script_json["talking_points"] == []
        assert "AI assistant" in voice.calls[0]["first_message"]

    def test_a_forbidden_phrase_is_never_spoken(self, db_session, ready, voice,
                                                verified_strategy, monkeypatch):
        lead = make_lead(db_session, verified_strategy)
        monkeypatch.setattr("app.services.guardrails.send_copy_block",
                            lambda db, strategy, subject, body: ["guaranteed results"])
        result = of(run(db_session), ready)
        assert result["dialled"] == 0 and result["failed"] == 1
        assert voice.calls == []
        claim = db_session.query(m.AutoDialClaim).one()
        assert claim.lead_id == lead.id and claim.status == auto_dialler.RELEASED
        # The slot the dial reserved came back.
        assert phone_calls.calls_used_today(ready.id, NOW) == 0

    def test_the_suppression_check_at_the_adapter_still_runs(self, db_session, ready, voice,
                                                             verified_strategy, monkeypatch):
        """R-L1: the dial goes through PhoneChannel.send, whose own last-moment
        suppression guard is the adapter's check."""
        from app.integrations.phone_channel import PhoneChannel

        make_lead(db_session, verified_strategy)
        guarded = []
        real = PhoneChannel._guard
        monkeypatch.setattr(PhoneChannel, "_guard",
                            lambda self, message: (guarded.append(1), real(self, message))[1])
        assert of(run(db_session), ready)["dialled"] == 1
        assert guarded == [1]


# ---------------------------------------------------------------------------
# One lead, one dial
# ---------------------------------------------------------------------------


class TestNeverTwice:
    def test_two_sweeps_dial_a_lead_once(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy)
        assert of(run(db_session), ready)["dialled"] == 1
        later = NOW + timedelta(minutes=30)
        second = run(db_session, now=later)
        assert of(second, ready)["dialled"] == 0
        assert len(voice.calls) == 1
        claim = db_session.query(m.AutoDialClaim).one()
        assert claim.status == auto_dialler.DIALLED
        assert claim.call_id == db_session.query(m.Call).one().id

    def test_the_claim_is_committed_before_the_provider_is_asked(self, db_session, ready, voice,
                                                                 verified_strategy, monkeypatch):
        """Observed on entry to the one dialling function, before it commits
        anything of its own: a rollback there is what a kill leaves behind."""
        lead = make_lead(db_session, verified_strategy)
        lead_id = lead.id
        seen, open_transaction = [], []
        real = call_gate.place

        def place(db, owner, lead, brief, **kwargs):
            # The session must hold NO open transaction here: pysqlite commits
            # when the outermost SAVEPOINT is released, so on SQLite a rollback
            # alone cannot tell a committed claim from a flushed one.
            open_transaction.append(db.in_transaction())
            db.rollback()                # anything uncommitted is gone, as after a kill
            rows = db.query(m.AutoDialClaim).all()
            seen.append([(r.lead_id, r.status) for r in rows])
            return real(db, owner, lead, brief, **kwargs)

        monkeypatch.setattr(call_gate, "place", place)
        run(db_session)
        assert open_transaction == [False]
        assert seen == [[(lead_id, auto_dialler.CLAIMED)]]
        assert len(voice.calls) == 1

    def test_a_worker_killed_mid_dial_does_not_redial(self, db_session, ready, voice,
                                                      verified_strategy):
        """A claim left at `claimed` is what a killed worker leaves behind."""
        lead = make_lead(db_session, verified_strategy)
        db_session.add(m.AutoDialClaim(owner_id=ready.id, lead_id=lead.id,
                                       status=auto_dialler.CLAIMED, attempts=1,
                                       claimed_at=NOW - timedelta(hours=1)))
        db_session.commit()
        assert auto_dialler.lead_refusal(db_session, ready, lead, NOW) == "already_claimed"
        assert lead.id not in [row.id for row in db_session.execute(
            auto_dialler.candidates(ready.id)).scalars()]
        assert of(run(db_session), ready)["dialled"] == 0
        assert voice.calls == []

    def test_a_refusal_the_provider_answered_is_final_and_frees_the_slot(self, db_session, ready,
                                                                         voice, verified_strategy):
        """The request left and the provider said no (HTTP 400): nobody was
        rung, so the slot comes back, and the lead is never dialled again --
        only a failure from before any request left may release a claim."""
        lead = make_lead(db_session, verified_strategy)
        voice.fail = VoiceProviderError("invalid number", status=400)
        result = of(run(db_session), ready)
        assert result["dialled"] == 0 and result["failed"] == 1
        claim = db_session.query(m.AutoDialClaim).one()
        assert (claim.lead_id, claim.status, claim.attempts) == (lead.id, auto_dialler.REFUSED, 1)
        assert db_session.query(m.Call).one().status == "failed"
        assert phone_calls.calls_used_today(ready.id, NOW) == 0
        voice.fail = None
        later = NOW + timedelta(hours=3)
        assert auto_dialler.lead_refusal(db_session, ready, lead, later) == "already_claimed"
        assert of(run(db_session, now=later), ready)["dialled"] == 0 and len(voice.calls) == 1

    def test_a_script_refused_for_this_lead_counts_against_the_lead(self, db_session, ready,
                                                                    voice, verified_strategy,
                                                                    monkeypatch):
        """Refused before any request left, for a reason about THIS lead's
        script: released, and tried `MAX_ATTEMPTS` times in all."""
        lead = make_lead(db_session, verified_strategy)
        monkeypatch.setattr("app.services.guardrails.send_copy_block",
                            lambda db, strategy, subject, body: ["guaranteed results"])
        for attempt in range(auto_dialler.MAX_ATTEMPTS):
            run(db_session, now=NOW + timedelta(minutes=30 * attempt))
        claim = db_session.query(m.AutoDialClaim).one()
        assert (claim.status, claim.attempts) == (auto_dialler.RELEASED, auto_dialler.MAX_ATTEMPTS)
        later = NOW + timedelta(hours=3)
        assert auto_dialler.lead_refusal(db_session, ready, lead, later) == "already_claimed"
        assert of(run(db_session, now=later), ready)["dialled"] == 0 and voice.calls == []

    def test_a_released_lead_that_then_connects_is_dialled_once(self, db_session, ready, voice,
                                                                verified_strategy):
        import httpx

        make_lead(db_session, verified_strategy)
        voice.fail = httpx.ConnectError("refused")       # nothing left this process
        run(db_session)
        claim = db_session.query(m.AutoDialClaim).one()
        assert (claim.status, claim.attempts) == (auto_dialler.RELEASED, 0)
        voice.fail = None
        assert of(run(db_session, now=NOW + timedelta(minutes=30)), ready)["dialled"] == 1
        assert of(run(db_session, now=NOW + timedelta(minutes=60)), ready)["dialled"] == 0
        db_session.expire_all()
        assert db_session.query(m.AutoDialClaim).one().status == auto_dialler.DIALLED

    def test_an_unknown_outcome_is_never_redialled_and_keeps_its_slot(self, db_session, ready,
                                                                      voice, verified_strategy):
        """The request went out and no answer came back: the call may be
        ringing. Never dialled again (MEMORY M-71's rule), slot not given back."""
        import httpx

        make_lead(db_session, verified_strategy)
        error = VoiceProviderError("network error (ReadTimeout)")
        error.__cause__ = httpx.ReadTimeout("timed out")
        voice.fail = error
        result = of(run(db_session), ready)
        assert result["dialled"] == 0 and result["unknown"] == 1
        assert db_session.query(m.AutoDialClaim).one().status == auto_dialler.UNKNOWN
        assert phone_calls.calls_used_today(ready.id, NOW) == 1
        voice.fail = None
        later = run(db_session, now=NOW + timedelta(minutes=30))
        assert of(later, ready)["dialled"] == 0 and len(voice.calls) == 1

    def test_a_connection_that_never_opened_is_a_definite_failure(self, db_session, ready, voice,
                                                                  verified_strategy):
        import httpx

        make_lead(db_session, verified_strategy)
        error = VoiceProviderError("network error (ConnectError)")
        error.__cause__ = httpx.ConnectError("refused")
        voice.fail = error
        assert of(run(db_session), ready)["failed"] == 1
        assert db_session.query(m.AutoDialClaim).one().status == auto_dialler.RELEASED

    def test_the_database_refuses_a_second_claim_on_one_lead(self, db_session, ready,
                                                             verified_strategy):
        from sqlalchemy.exc import IntegrityError

        lead = make_lead(db_session, verified_strategy)
        db_session.add(m.AutoDialClaim(owner_id=ready.id, lead_id=lead.id,
                                       status=auto_dialler.CLAIMED, claimed_at=NOW))
        db_session.commit()
        db_session.add(m.AutoDialClaim(owner_id=ready.id, lead_id=lead.id,
                                       status=auto_dialler.CLAIMED, claimed_at=NOW))
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()


# ---------------------------------------------------------------------------
# Tenancy (R-C4)
# ---------------------------------------------------------------------------


class TestTenancy:
    def test_an_account_dials_only_its_own_leads(self, db_session, ready, voice,
                                                 verified_strategy):
        mine = make_lead(db_session, verified_strategy, 1)
        other, other_strategy = other_account(db_session, plan=m.PlanTier.STARTER)
        theirs = make_lead(db_session, other_strategy, 2)
        result = run(db_session)
        assert of(result, ready)["dialled"] == 1
        assert blocked_by(db_session, result, other) == "plan_not_entitled"
        calls = db_session.query(m.Call).all()
        assert [(c.lead_id, c.user_id) for c in calls] == [(mine.id, ready.id)]
        assert db_session.query(m.AutoDialClaim).filter_by(lead_id=theirs.id).count() == 0

    def test_each_entitled_account_is_dialled_as_itself(self, db_session, ready, voice,
                                                        verified_strategy):
        mine = make_lead(db_session, verified_strategy, 1)
        other, other_strategy = other_account(db_session)
        theirs = make_lead(db_session, other_strategy, 2)
        result = run(db_session)
        assert of(result, ready)["dialled"] == 1 and of(result, other)["dialled"] == 1
        by_lead = {c.lead_id: c.user_id for c in db_session.query(m.Call).all()}
        assert by_lead == {mine.id: ready.id, theirs.id: other.id}
        claims = {c.lead_id: c.owner_id for c in db_session.query(m.AutoDialClaim).all()}
        assert claims == {mine.id: ready.id, theirs.id: other.id}

    def test_candidates_never_include_another_accounts_lead(self, db_session, ready,
                                                            verified_strategy):
        mine = make_lead(db_session, verified_strategy, 1)
        other, other_strategy = other_account(db_session)
        theirs = make_lead(db_session, other_strategy, 2)
        assert [lead.id for lead in db_session.execute(
            auto_dialler.candidates(ready.id)).scalars()] == [mine.id]
        assert [lead.id for lead in db_session.execute(
            auto_dialler.candidates(other.id)).scalars()] == [theirs.id]

    def test_another_accounts_spend_does_not_count(self, db_session, ready, voice,
                                                   verified_strategy):
        make_lead(db_session, verified_strategy, 1)
        other, other_strategy = other_account(db_session)
        their_lead = make_lead(db_session, other_strategy, 2)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 6.3)   # 2 calls a day
        # The other account has already used far more than the budget.
        db_session.add(m.Call(lead_id=their_lead.id, strategy_id=other_strategy.id,
                              user_id=other.id, provider="vapi", to_number="+15125550102",
                              status="ended", duration_seconds=6000,
                              created_at=NOW - timedelta(days=2)))
        db_session.commit()
        assert auto_dialler.budget_state(db_session, ready.id, NOW).month_spent == 0.0
        theirs = auto_dialler.budget_state(db_session, other.id, NOW)
        assert theirs.month_spent == pytest.approx(15.0)
        result = run(db_session)
        assert of(result, ready)["dialled"] == 1
        assert blocked_by(db_session, result, other) == "budget_spent"


# ---------------------------------------------------------------------------
# The monthly budget
# ---------------------------------------------------------------------------


def spent_call(db, strategy, user, *, when, seconds=None, status="ended", lead=None):
    call = m.Call(lead_id=lead.id if lead else None, strategy_id=strategy.id, user_id=user.id,
                  provider="vapi", to_number="+15125550199", status=status,
                  duration_seconds=seconds, created_at=when)
    db.add(call)
    db.commit()
    return call


class TestMonthlyBudget:
    def test_no_budget_dials_nothing_and_says_so(self, db_session, ready, voice,
                                                 verified_strategy):
        make_lead(db_session, verified_strategy)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 0.0)
        assert blocked_by(db_session, run(db_session), ready) == "no_budget"
        assert voice.calls == []

    def test_a_negative_budget_is_no_budget(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, -5.0)
        assert blocked_by(db_session, run(db_session), ready) == "no_budget"

    def test_a_zero_rate_fails_closed(self, db_session, ready, voice, verified_strategy):
        make_lead(db_session, verified_strategy)
        system_settings.set(db_session, "voice_cost_per_minute", 0.0)
        assert blocked_by(db_session, run(db_session), ready) == "no_call_rate"
        assert voice.calls == []

    def test_spend_is_durations_times_the_rate_with_an_assumed_minimum(self, db_session, owner,
                                                                       verified_strategy):
        start = datetime(2026, 8, 1, tzinfo=UTC)
        spent_call(db_session, verified_strategy, owner, when=start, seconds=600)       # 10 min
        spent_call(db_session, verified_strategy, owner, when=NOW, seconds=20)          # floor
        spent_call(db_session, verified_strategy, owner, when=NOW, status="ringing")  # in flight
        spent_call(db_session, verified_strategy, owner, when=NOW, status="failed")   # not placed
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 50.0)
        state = auto_dialler.budget_state(db_session, owner.id, NOW)
        floor = auto_dialler.ASSUMED_CALL_MINUTES
        # A call with no stored duration is held at the provider's limit.
        assert state.month_spent == pytest.approx((10 + floor) * RATE + WORST)
        assert state.today_spent == pytest.approx(floor * RATE + WORST)
        assert state.held == pytest.approx(WORST) and state.calls_in_flight == 1
        assert state.calls_this_month == 3 and state.calls_today == 2

    def test_the_month_boundary_is_utc(self, db_session, owner, verified_strategy):
        """July's last second does not count in August; August's first does."""
        spent_call(db_session, verified_strategy, owner, seconds=6000,
                   when=datetime(2026, 7, 31, 23, 59, 59, tzinfo=UTC))
        spent_call(db_session, verified_strategy, owner, seconds=120,
                   when=datetime(2026, 8, 1, 0, 0, 0, tzinfo=UTC))
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 50.0)
        august = auto_dialler.budget_state(db_session, owner.id, NOW)
        assert august.month_spent == pytest.approx(2 * RATE)
        july = auto_dialler.budget_state(db_session, owner.id,
                                         datetime(2026, 7, 31, 12, 0, tzinfo=UTC))
        assert july.month_spent == pytest.approx(100 * RATE)
        # A new month starts with the whole budget again.
        september = auto_dialler.budget_state(db_session, owner.id,
                                              datetime(2026, 9, 1, 0, 0, tzinfo=UTC))
        assert september.month_spent == 0.0 and september.days_left == 30

    def test_the_budget_is_spread_over_the_days_left(self, db_session, owner,
                                                     verified_strategy):
        """$50 at $0.15 a minute on the first of a 30-day month: a day's
        share of $1.67, which is under one call held at the provider's limit
        ($2.25), so ONE call at a time; and 22 such calls in the month."""
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 50.0)
        first = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)
        state = auto_dialler.budget_state(db_session, owner.id, first)
        assert state.days_left == 30
        assert state.day_share == pytest.approx(50.0 / 30)
        assert state.calls_today_allowed == 1
        assert state.calls_month_allowed == 22
        # NOW is 11 August: 21 days left including today.
        assert auto_dialler.budget_state(db_session, owner.id, NOW).days_left == 21

    def test_unspent_days_roll_forward_and_overspent_days_shrink_the_rest(self, db_session,
                                                                          owner,
                                                                          verified_strategy):
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 30.0)
        last_day = datetime(2026, 9, 30, 14, 0, tzinfo=UTC)
        assert auto_dialler.budget_state(db_session, owner.id, last_day).calls_today_allowed == 13
        spent_call(db_session, verified_strategy, owner, seconds=60 * 100,
                   when=datetime(2026, 9, 10, 14, 0, tzinfo=UTC))
        state = auto_dialler.budget_state(db_session, owner.id, last_day)
        assert state.calls_today_allowed == 6 and state.calls_month_allowed == 6

    def test_a_budget_that_buys_n_calls_dials_at_most_n(self, db_session, ready, voice,
                                                        verified_strategy):
        for n in range(1, 7):
            make_lead(db_session, verified_strategy, n)
        last_day = datetime(2026, 9, 30, 14, 0, tzinfo=UTC)          # a Wednesday
        assert last_day.weekday() == 2
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 3 * WORST)
        # Paced: each sweep takes its share, and the day ends at exactly N.
        for i in range(8):
            run(db_session, now=last_day + timedelta(minutes=30 * i))
        assert len(voice.calls) == 3
        assert db_session.query(m.Call).count() == 3
        # The calls just placed have no duration yet and are held at the
        # provider's limit, so nothing is left for the rest of the month.
        after = of(run(db_session, now=last_day + timedelta(hours=5)), ready)
        assert after["blocked"] == "budget_spent" and len(voice.calls) == 3

    def test_it_cannot_overshoot_by_a_call(self, db_session, ready, voice, verified_strategy):
        """Requirement changed 2026-12-14 (review M3): a call is no longer
        assumed to last one minute. The next call is refused unless the month
        has room for one that runs to the provider's limit, and a placed call
        with no duration is held at that limit -- so the month stays inside
        the budget however long the calls in flight turn out to be."""
        from app.integrations import voice_providers

        make_lead(db_session, verified_strategy, 1)
        make_lead(db_session, verified_strategy, 2)
        last_day = datetime(2026, 9, 30, 14, 0, tzinfo=UTC)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, round(WORST - 0.01, 4))
        assert blocked_by(db_session, run(db_session, now=last_day), ready) == "budget_spent"
        assert voice.calls == []
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, WORST)
        assert of(run(db_session, now=last_day), ready)["dialled"] == 1
        after = of(run(db_session, now=last_day + timedelta(minutes=30)), ready)
        assert after["blocked"] == "budget_spent" and len(voice.calls) == 1
        call = db_session.query(m.Call).one()
        call.status, call.duration_seconds = "ended", voice_providers.MAX_CALL_SECONDS
        db_session.commit()
        state = auto_dialler.budget_state(db_session, ready.id, last_day)
        assert state.month_spent == pytest.approx(state.budget)

    def test_a_second_call_that_would_cross_the_budget_is_refused(self, db_session, ready, voice,
                                                                  verified_strategy):
        """Room for one call at the limit and a cent short of a second: the
        second is not dialled while the first is in flight, and the month is
        inside the budget even when the first runs to the limit."""
        from app.integrations import voice_providers

        make_lead(db_session, verified_strategy, 1)
        make_lead(db_session, verified_strategy, 2)
        last_day = datetime(2026, 9, 30, 14, 0, tzinfo=UTC)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, round(2 * WORST - 0.01, 4))
        assert of(run(db_session, now=last_day), ready)["dialled"] == 1
        second = of(run(db_session, now=last_day + timedelta(minutes=30)), ready)
        assert second["blocked"] == "budget_spent" and len(voice.calls) == 1
        call = db_session.query(m.Call).one()
        call.status, call.duration_seconds = "ended", voice_providers.MAX_CALL_SECONDS
        db_session.commit()
        state = auto_dialler.budget_state(db_session, ready.id, last_day)
        assert state.month_spent == pytest.approx(WORST) and state.month_spent < state.budget
        assert state.calls_month_allowed == 0

    def test_a_small_budget_dials_one_call_at_a_time(self, db_session, ready, voice,
                                                     verified_strategy):
        """$50 a month: the day's share is under one call at the provider's
        limit, so the next call waits for the last one's real duration."""
        for n in range(1, 4):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 50.0)
        assert of(run(db_session), ready)["dialled"] == 1
        waiting = of(run(db_session, now=NOW + timedelta(minutes=30)), ready)
        assert waiting["blocked"] == "budget_share_spent" and len(voice.calls) == 1
        call = db_session.query(m.Call).one()
        call.status, call.duration_seconds = "ended", 60
        db_session.commit()
        assert of(run(db_session, now=NOW + timedelta(minutes=60)), ready)["dialled"] == 1

    def test_a_call_never_ended_and_never_timed_stays_at_the_limit(self, db_session, owner,
                                                                   verified_strategy):
        """Not in a state the provider reported as ended, and no duration,
        however old: held at the maximum (an outcome nobody knows). A call
        the provider ENDED without a duration is in
        tests/test_auto_dialler_outcomes.py (second review, N-M1)."""
        old = NOW - timedelta(days=5)
        spent_call(db_session, verified_strategy, owner, when=old, status="queued")
        spent_call(db_session, verified_strategy, owner, when=old, status="ringing")
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 50.0)
        state = auto_dialler.budget_state(db_session, owner.id, NOW)
        assert state.month_spent == pytest.approx(2 * WORST)
        # Past `UNSETTLED_AFTER` they are no longer "in flight", still held.
        assert state.calls_in_flight == 0 and state.calls_unsettled == 2
        assert state.held == pytest.approx(2 * WORST)

    @pytest.mark.parametrize("value", [float("inf"), float("nan")])
    def test_a_budget_that_is_not_a_number_is_no_budget(self, db_session, ready, voice,
                                                        verified_strategy, value):
        make_lead(db_session, verified_strategy)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, value)
        assert blocked_by(db_session, run(db_session), ready) == "no_budget"
        assert voice.calls == []

    def test_call_now_and_sequence_calls_draw_on_the_same_money(self, db_session, ready, voice,
                                                                verified_strategy):
        """Spend is every AI call of the account, not only the dialler's."""
        lead = make_lead(db_session, verified_strategy)
        last_day = datetime(2026, 9, 30, 14, 0, tzinfo=UTC)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 1.5)
        other_lead = make_lead(db_session, verified_strategy, 2, phone_consent_at=None)
        spent_call(db_session, verified_strategy, ready, seconds=600, lead=other_lead,
                   when=last_day - timedelta(days=3))
        assert blocked_by(db_session, run(db_session, now=last_day), ready) == "budget_spent"
        assert voice.calls == [] and lead.id is not None

    def test_todays_share_spent_stops_the_day_not_the_month(self, db_session, ready, voice,
                                                            verified_strategy):
        make_lead(db_session, verified_strategy)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 21 * 2 * RATE)   # 2 a day
        other_lead = make_lead(db_session, verified_strategy, 2, phone_consent_at=None)
        spent_call(db_session, verified_strategy, ready, seconds=120, lead=other_lead, when=NOW)
        assert blocked_by(db_session, run(db_session), ready) == "budget_share_spent"
        tomorrow = NOW + timedelta(days=1)
        assert of(run(db_session, now=tomorrow), ready)["dialled"] == 1


# ---------------------------------------------------------------------------
# Pacing and ranking
# ---------------------------------------------------------------------------


class TestPacing:
    def test_the_days_allowance_is_spread_over_the_sweeps_left(self):
        midnight = datetime(2026, 8, 11, 0, 0, tzinfo=UTC)
        assert auto_dialler.sweeps_left(midnight) == 48
        assert auto_dialler.per_sweep_quota(273, midnight) == 6
        afternoon = datetime(2026, 8, 11, 14, 0, tzinfo=UTC)
        assert auto_dialler.sweeps_left(afternoon) == 20
        assert auto_dialler.per_sweep_quota(273, afternoon) == 14
        last = datetime(2026, 8, 11, 23, 45, tzinfo=UTC)
        assert auto_dialler.sweeps_left(last) == 1
        assert auto_dialler.per_sweep_quota(0, last) == 0

    def test_a_sweep_never_bursts_past_the_ceiling(self):
        last = datetime(2026, 8, 11, 23, 45, tzinfo=UTC)
        assert auto_dialler.per_sweep_quota(273, last) == auto_dialler.MAX_DIALS_PER_SWEEP
        assert auto_dialler.MAX_DIALS_PER_SWEEP <= 20

    def test_one_sweep_dials_its_share_only(self, db_session, ready, voice, verified_strategy):
        for n in range(1, 9):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, "phone_daily_call_limit", 56)
        # NOW is 10:00 UTC: 28 sweeps left, so 56 a day is 2 a sweep.
        result = of(run(db_session), ready)
        assert result["quota"] == 2 and result["dialled"] == 2 and len(voice.calls) == 2
        again = of(run(db_session, now=NOW + timedelta(minutes=30)), ready)
        assert again["dialled"] == 2 and len(voice.calls) == 4

    def test_money_bounds_the_day_below_the_273(self, db_session, ready, voice,
                                                verified_strategy):
        for n in range(1, 9):
            make_lead(db_session, verified_strategy, n)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 21 * 3 * RATE)   # 3 a day
        day = NOW.replace(hour=23, minute=45)        # one sweep left: all of today's share
        assert of(run(db_session, now=day.replace(hour=16)), ready)["dialled"] <= 3
        total = len(voice.calls)
        run(db_session, now=day.replace(hour=16, minute=30))
        run(db_session, now=day.replace(hour=16, minute=59))
        assert len(voice.calls) <= 3 and len(voice.calls) >= total

    def test_best_call_score_first_then_the_oldest_lead(self, db_session, ready, voice,
                                                        verified_strategy, monkeypatch):
        from app.services import call_sheet

        low = make_lead(db_session, verified_strategy, 1)
        high_new = make_lead(db_session, verified_strategy, 2, created_at=NOW - timedelta(days=1))
        high_old = make_lead(db_session, verified_strategy, 3, created_at=NOW - timedelta(days=9))
        scores = {low.id: 40, high_new.id: 90, high_old.id: 90}

        class Score:
            def __init__(self, total):
                self.total = total

        monkeypatch.setattr(call_sheet, "score_of", lambda lead, icp: Score(scores[lead.id]))
        system_settings.set(db_session, "phone_daily_call_limit", 28)      # 1 a sweep
        for i in range(3):
            run(db_session, now=NOW + timedelta(minutes=30 * i))
        order = [c.lead_id for c in db_session.query(m.Call).order_by(m.Call.created_at)]
        assert order == [high_old.id, high_new.id, low.id]

    def test_a_sweep_stops_when_its_time_is_up(self, db_session, ready, voice,
                                               verified_strategy):
        for n in range(1, 5):
            make_lead(db_session, verified_strategy, n)
        ticks = iter([0.0, 0.0, 1.0, auto_dialler.SWEEP_SECONDS + 1.0] + [9999.0] * 50)
        result = auto_dialler.sweep(db_session, now=NOW, clock=lambda: next(ticks))
        assert of(result, ready)["stopped_early"] is True
        assert of(result, ready)["dialled"] < 4


# ---------------------------------------------------------------------------
# The beat task
# ---------------------------------------------------------------------------


class TestTask:
    def test_the_beat_entry_is_always_present_and_routed_with_the_calls(self):
        from app.workers.celery_app import celery_app

        entry = celery_app.conf.beat_schedule["auto-dialler-sweep"]
        assert entry["task"] == "app.workers.call_tasks.auto_dialler_sweep"
        assert entry["task"] in celery_app.tasks
        route = celery_app.conf.task_routes["app.workers.call_tasks.*"]
        assert route == {"queue": "outreach"}

    def test_the_task_reports_disabled_while_off(self, db_session, monkeypatch):
        from app.workers import call_tasks

        monkeypatch.setattr(call_tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None)
        assert call_tasks.auto_dialler_sweep.run() == {"skipped": "disabled"}

    def test_the_task_runs_the_same_sweep(self, db_session, ready, voice, verified_strategy,
                                          monkeypatch):
        from app.workers import call_tasks

        make_lead(db_session, verified_strategy)
        monkeypatch.setattr(call_tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None)
        monkeypatch.setattr(call_tasks, "_now", lambda: NOW)
        result = call_tasks.auto_dialler_sweep.run()
        assert result["dialled"] == 1 and len(voice.calls) == 1


# ---------------------------------------------------------------------------
# One gate list for the route and the dialler (MEMORY M-93)
# ---------------------------------------------------------------------------


class TestOneGateList:
    def test_call_now_has_no_gate_list_of_its_own(self):
        import inspect

        from app.api import calls

        source = inspect.getsource(calls.call_now)
        assert "call_gate.place(" in source
        for own_check in ("consent_ok", "is_suppressed", "reserve_call_slot",
                          "phone_calling_enabled", "check_send_channel", "PhoneChannel"):
            assert own_check not in source, own_check

    def test_the_dialler_dials_only_through_the_shared_function(self):
        """Read as CODE (identifiers), not text: the module's own docstring
        has to name what it must not call."""
        import ast
        import inspect

        tree = ast.parse(inspect.getsource(auto_dialler))
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
            n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {
            alias.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
            for alias in n.names}
        assert "place" in used
        for own_dial in ("PhoneChannel", "phone_channel", "create_call", "prepare_call",
                         "voice_providers.VapiClient", "VapiClient", "ElevenLabsClient"):
            assert own_dial not in used, own_dial

    def test_the_sequence_path_and_the_dialler_share_the_script_check(self):
        import inspect

        from app.workers import outreach_tasks

        assert "call_gate.verify_script(" in inspect.getsource(
            outreach_tasks._render_phone_outbound)

    @pytest.mark.parametrize("code", ["customer_no_calls", "calling_off", "calls_paused",
                                      "plan_not_entitled", "no_number", "suppressed",
                                      "excluded", "left_company", "opted_out_earlier",
                                      "no_consent", "no_provider", "ai_concealment"])
    def test_every_shared_gate_is_in_the_one_list(self, code):
        assert code in [check.code for check in call_gate.CHECKS]

    def test_the_shared_gate_keeps_call_nows_answers(self, db_session, ready, voice,
                                                     verified_strategy):
        lead = make_lead(db_session, verified_strategy, phone_consent_at=None)
        refusal = call_gate.refusal(db_session, ready, lead, "brief")
        assert (refusal.code, refusal.status_code) == ("no_consent", 409)
        assert refusal.detail == "no phone consent recorded for this lead -- record it first"
        system_settings.set(db_session, "phone_calling_enabled", False)
        refusal = call_gate.refusal(db_session, ready, lead, "brief")
        assert (refusal.code, refusal.status_code) == ("calling_off", 409)
        assert refusal.detail == "AI calling is disabled by the administrator"

    def test_call_now_does_not_claim_verify_or_keep_a_slot(self, db_session, ready, voice,
                                                           verified_strategy, monkeypatch):
        """Unchanged behaviour of the button: this change adds nothing to it."""
        from app.services import claim_verification

        lead = make_lead(db_session, verified_strategy)
        monkeypatch.setattr(claim_verification, "enforce",
                            lambda *a, **k: pytest.fail("Call now was claim-verified"))
        call = call_gate.place(db_session, ready, lead, "brief")
        assert call.status == "ringing" and len(voice.calls) == 1


# ---------------------------------------------------------------------------
# The dry-run report
# ---------------------------------------------------------------------------


class TestReport:
    def test_it_dials_nothing_and_counts_every_reason(self, db_session, ready, voice,
                                                      verified_strategy):
        make_lead(db_session, verified_strategy, 1)
        make_lead(db_session, verified_strategy, 2, phone_consent_at=None)
        make_lead(db_session, verified_strategy, 3, phone=None)
        make_lead(db_session, verified_strategy, 4, status=m.LeadStatus.DROPPED)
        report = auto_dialler.report(db_session, now=NOW)
        assert voice.calls == [] and db_session.query(m.Call).count() == 0
        assert db_session.query(m.AutoDialClaim).count() == 0
        account = next(a for a in report["accounts"] if a["owner_id"] == str(ready.id))
        assert account["blocked"] is None
        strategy = account["strategies"][0]
        assert strategy["strategy_id"] == str(verified_strategy.id)
        assert strategy["leads"] == 4 and strategy["with_number"] == 3
        assert strategy["eligible_now"] == 1
        assert strategy["refused"] == {"no_consent": 1, "no_number": 1, "lead_dropped": 1}
        assert account["budget_usd"] == BUDGET and account["month_spent_usd"] == 0.0
        assert account["calls_today"] == 0
        assert account["calls_todays_share_allows"] > 0

    def test_it_says_what_blocks_the_account_and_still_counts_leads(self, db_session, ready,
                                                                    voice, verified_strategy):
        make_lead(db_session, verified_strategy, 1)
        system_settings.set(db_session, auto_dialler.FLAG, False)
        system_settings.set(db_session, auto_dialler.BUDGET_SETTING, 0.0)
        report = auto_dialler.report(db_session, now=NOW)
        assert report["switches"] == {"phone_calling_enabled": True,
                                      "auto_dialler_enabled": False,
                                      "phone_require_consent": True}
        account = next(a for a in report["accounts"] if a["owner_id"] == str(ready.id))
        assert account["blocked"] == "dialler_off"
        assert account["blockers"] == ["dialler_off", "no_budget"]
        assert account["strategies"][0]["eligible_now"] == 0
        assert account["strategies"][0]["passing_lead_gates"] == 1

    def test_it_carries_no_name_address_or_number(self, db_session, ready, voice,
                                                  verified_strategy):
        make_lead(db_session, verified_strategy, 1)
        text = repr(auto_dialler.report(db_session, now=NOW))
        for secret in ("Test Person", "person1@example.com", "5125550101", "512 555",
                       "Example Co", ready.email):
            assert secret not in text


# ---------------------------------------------------------------------------
# Logs carry ids and counts only (R-S5, MEMORY M-108)
# ---------------------------------------------------------------------------


def test_no_lead_data_reaches_a_log_line(db_session, ready, voice, verified_strategy, caplog):
    import logging

    from structlog.testing import capture_logs

    make_lead(db_session, verified_strategy, 1)
    make_lead(db_session, verified_strategy, 2, phone_consent_at=None)
    with caplog.at_level(logging.DEBUG), capture_logs() as events:
        run(db_session)
    text = caplog.text + repr(events)
    assert any(e.get("event") == "auto_dialler_sweep_complete" for e in events)
    for secret in ("Test Person", "person1@example.com", "person2@example.com",
                   "5125550101", "512 555", "Example Co"):
        assert secret not in text
