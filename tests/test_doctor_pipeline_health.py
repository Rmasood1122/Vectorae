"""PR1 of 4 (docs/features/pipeline-health-checks.md): six new READ-ONLY
Doctor findings in app/services/doctor_pipeline_health.py, wired into
doctor.examine_account. No mutation, no MCP tool, no UI in this PR.

What these pin:
  * each new finding fires on the real stuck/stranded/diverged/exhausted
    state it is meant to catch, through the SAME report doctor.examine_account
    already returns;
  * a second account's matching rows never appear in the first account's
    report (R-C4);
  * GET /doctor's existing response shape is unchanged -- nothing renamed or
    removed, and every finding (new or old) still matches the DoctorFinding
    contract the frontend types against.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import fakeredis
import pytest

from app.core.crypto import encrypt
from app.db import models as m
from app.services import doctor

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)

#: The exact DoctorFinding shape (frontend/src/lib/api/doctor.ts). Any new
#: finding must use this same dict, or the frontend type silently drifts.
FINDING_KEYS = {"code", "category", "severity", "title", "detail", "fix", "link",
                "count", "strategy_id", "auto_fix"}


@pytest.fixture()
def no_redis(monkeypatch):
    from app.integrations import plumbing

    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(plumbing, "_redis", fake)
    return fake


def _user(db, email):
    user = m.User(email=email, email_verified=True)
    db.add(user)
    db.commit()
    return user


def _strategy(db, user):
    product = m.Product(user=user, name="Fire ITM audits", description="d",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=m.StrategyStatus.EXECUTING)
    db.add(strategy)
    db.commit()
    return strategy


def _lead(db, strategy, *, status, email=None, enrichment_json=None, batch_id=None,
          fpta_scored_at=None, source="apollo", external_id=None):
    lead = m.Lead(strategy_id=strategy.id, source=source, external_id=external_id,
                 full_name="Pat Owner", title="Owner", company="Co", status=status,
                 email=email, enrichment_json=enrichment_json, batch_id=batch_id,
                 fpta_scored_at=fpta_scored_at)
    db.add(lead)
    db.commit()
    return lead


def _batch(db, strategy, *, stage=m.BatchStage.FAILED):
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=25, stage=stage)
    db.add(batch)
    db.commit()
    return batch


def _codes(report):
    return [f["code"] for f in report["findings"]]


def _find(report, code):
    return next(f for f in report["findings"] if f["code"] == code)


def _report(db, user):
    return doctor.examine_account(db, user.id, now=NOW)


# --------------------------------------------------------------------------
# 1. Recoverable / stranded leads
# --------------------------------------------------------------------------


class TestRecovery:
    def test_recoverable_and_stranded_leads_are_reported_and_scoped_to_the_owner(
            self, db_session, test_user, no_redis):
        strategy = _strategy(db_session, test_user)
        for n in ("r1", "r2"):
            _lead(db_session, strategy, status=m.LeadStatus.DROPPED,
                 enrichment_json={"dropped_reason": "domain_lookup_error"}, external_id=n)
        # terminal -- must not count as recoverable
        _lead(db_session, strategy, status=m.LeadStatus.DROPPED,
             enrichment_json={"dropped_reason": "suppressed"}, external_id="r3")
        stuck_batch = _batch(db_session, strategy)
        _lead(db_session, strategy, status=m.LeadStatus.ENRICHED, batch_id=stuck_batch.id,
             external_id="r4")

        other = _user(db_session, "other-recovery@leadpilot.dev")
        other_strategy = _strategy(db_session, other)
        other_batch = _batch(db_session, other_strategy)
        _lead(db_session, other_strategy, status=m.LeadStatus.ENRICHED,
             batch_id=other_batch.id, external_id="o1")

        report = _report(db_session, test_user)
        recoverable = _find(report, "leads_recoverable")
        assert recoverable["count"] == 2 and recoverable["category"] == "leads"
        assert recoverable["strategy_id"] == str(strategy.id)
        stranded = _find(report, "leads_stranded")
        assert stranded["count"] == 1
        # the caller's report names only the caller's own strategy
        assert all(f["strategy_id"] == str(strategy.id) for f in report["findings"]
                  if f["code"] in ("leads_recoverable", "leads_stranded"))
        # and the other account still sees its own, under its own report
        theirs = _report(db_session, other)
        assert "leads_stranded" in _codes(theirs)


# --------------------------------------------------------------------------
# 2. Batches stuck with unverified EMAIL_FOUND leads
# --------------------------------------------------------------------------


class TestUnverifiedBatches:
    def test_unverified_batch_is_reported_running_batch_is_not_and_owner_is_scoped(
            self, db_session, test_user, no_redis):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        for n in ("e1", "e2"):
            _lead(db_session, strategy, status=m.LeadStatus.EMAIL_FOUND, batch_id=batch.id,
                 external_id=n)
        running = _batch(db_session, strategy, stage=m.BatchStage.VERIFYING)
        running.updated_at = NOW
        db_session.commit()
        _lead(db_session, strategy, status=m.LeadStatus.EMAIL_FOUND, batch_id=running.id,
             external_id="e3")

        other = _user(db_session, "other-batch@leadpilot.dev")
        other_strategy = _strategy(db_session, other)
        other_batch = _batch(db_session, other_strategy)
        _lead(db_session, other_strategy, status=m.LeadStatus.EMAIL_FOUND,
             batch_id=other_batch.id, external_id="o1")

        report = _report(db_session, test_user)
        f = _find(report, "batch_unverified_emails")
        assert f["count"] == 2 and f["strategy_id"] == str(strategy.id)   # not the running one
        theirs = _report(db_session, other)
        assert "batch_unverified_emails" in _codes(theirs)
        assert _find(theirs, "batch_unverified_emails")["strategy_id"] != str(strategy.id)


# --------------------------------------------------------------------------
# 3. Leads with no F-P-T-A score
# --------------------------------------------------------------------------


class TestUnscored:
    def test_unscored_leads_are_reported_and_scoped_to_the_owner(self, db_session, test_user,
                                                                  no_redis):
        strategy = _strategy(db_session, test_user)
        _lead(db_session, strategy, status=m.LeadStatus.VERIFIED, external_id="v1")
        # already scored, or an imported customer -- neither counts
        _lead(db_session, strategy, status=m.LeadStatus.VERIFIED, external_id="v2",
             fpta_scored_at=NOW)
        _lead(db_session, strategy, status=m.LeadStatus.VERIFIED, external_id="v3",
             source="customer_import")

        other = _user(db_session, "other-unscored@leadpilot.dev")
        _lead(db_session, _strategy(db_session, other), status=m.LeadStatus.VERIFIED,
             external_id="o1")

        report = _report(db_session, test_user)
        f = _find(report, "leads_unscored")
        assert f["count"] == 1 and f["strategy_id"] == str(strategy.id)
        theirs = _report(db_session, other)
        assert "leads_unscored" in _codes(theirs)


# --------------------------------------------------------------------------
# 4. Overlapping sequences (GAP-LV-06)
# --------------------------------------------------------------------------


class TestOverlappingSequences:
    def _two_sequences_one_lead(self, db, strategy, external_id):
        lead = _lead(db, strategy, status=m.LeadStatus.VERIFIED, external_id=external_id)
        for n in ("Outreach A", "Outreach B"):
            seq = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name=n,
                             status=m.SequenceStatus.ACTIVE)
            db.add(seq)
            db.flush()
            db.add(m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead.id))
        db.commit()
        return lead

    def test_overlap_is_reported_completed_does_not_count_and_owner_is_scoped(
            self, db_session, test_user, no_redis):
        strategy = _strategy(db_session, test_user)
        self._two_sequences_one_lead(db_session, strategy, "ov1")
        # a completed sequence is terminal -- must not count as overlap
        lead2 = _lead(db_session, strategy, status=m.LeadStatus.VERIFIED, external_id="ov2")
        active = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                            name="Active", status=m.SequenceStatus.ACTIVE)
        completed = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                               name="Completed", status=m.SequenceStatus.COMPLETED)
        db_session.add_all([active, completed])
        db_session.flush()
        db_session.add(m.SequenceEnrollment(sequence_id=active.id, lead_id=lead2.id))
        db_session.add(m.SequenceEnrollment(sequence_id=completed.id, lead_id=lead2.id))
        db_session.commit()

        other = _user(db_session, "other-overlap@leadpilot.dev")
        self._two_sequences_one_lead(db_session, _strategy(db_session, other), "oo1")

        report = _report(db_session, test_user)
        f = _find(report, "sequences_overlap")
        assert f["count"] == 1 and f["category"] == "sending"
        assert f["strategy_id"] == str(strategy.id)
        theirs = _report(db_session, other)
        assert "sequences_overlap" in _codes(theirs)


# --------------------------------------------------------------------------
# 5. Daily send-approval diverged from the standing pre-auth (GAP-LV-09)
# --------------------------------------------------------------------------


class TestSendApprovalDivergence:
    def _approval(self, db, user, *, valid_until):
        db.add(m.DailySendApproval(user_id=user.id, local_date=NOW.date(), timezone="UTC",
                                   status="approved", channels_json=["email"],
                                   decided_at=NOW - timedelta(days=5), valid_until=valid_until))
        db.commit()

    def test_long_dated_approval_with_no_pre_auth_diverges_same_day_does_not_owner_scoped(
            self, db_session, test_user, no_redis):
        self._approval(db_session, test_user, valid_until=NOW + timedelta(days=10))
        other_same_day = _user(db_session, "other-sameday@leadpilot.dev")
        self._approval(db_session, other_same_day, valid_until=NOW + timedelta(hours=6))
        other_diverged = _user(db_session, "other-divergence@leadpilot.dev")
        self._approval(db_session, other_diverged, valid_until=NOW + timedelta(days=10))

        report = _report(db_session, test_user)
        f = _find(report, "send_approval_diverged")
        assert f["category"] == "sending" and f["strategy_id"] is None
        assert "2026-12-09" in f["title"]
        assert "send_approval_diverged" not in _codes(_report(db_session, other_same_day))
        assert "send_approval_diverged" in _codes(_report(db_session, other_diverged))


# --------------------------------------------------------------------------
# 6. SMTP mailbox pool exhausted (M-70 / M-71 / M-72)
# --------------------------------------------------------------------------


def _smtp(db, user, *, is_active=True, name="one"):
    address = f"{name}@mail.example.com"
    account = m.CustomSmtpAccount(
        user_id=user.id, email_address=address, smtp_host="smtp.example.com", smtp_port=587,
        smtp_username=address, smtp_password_ciphertext=encrypt("not-a-real-password"),
        daily_limit=25, is_active=is_active)
    db.add(account)
    db.commit()
    return account


class TestSmtpPool:
    def test_all_deactivated_is_reported_active_and_none_configured_are_not_owner_scoped(
            self, db_session, test_user, no_redis):
        _smtp(db_session, test_user, is_active=False, name="one")
        _smtp(db_session, test_user, is_active=False, name="two")

        active_elsewhere = _user(db_session, "other-active@leadpilot.dev")
        _smtp(db_session, active_elsewhere, is_active=True, name="three")
        none_configured = _user(db_session, "other-none@leadpilot.dev")
        dead_elsewhere = _user(db_session, "other-smtp@leadpilot.dev")
        _smtp(db_session, dead_elsewhere, is_active=False, name="dead")

        report = _report(db_session, test_user)
        f = _find(report, "smtp_pool_exhausted")
        assert f["category"] == "sending" and "deactivated or paused" in f["detail"]
        assert "smtp_pool_exhausted" not in _codes(_report(db_session, active_elsewhere))
        assert "smtp_pool_exhausted" not in _codes(_report(db_session, none_configured))
        assert "smtp_pool_exhausted" in _codes(_report(db_session, dead_elsewhere))


    def test_a_removed_mailbox_is_not_a_connected_one(self, db_session, test_user,
                                                      no_redis):
        """An account that REMOVED its only SMTP mailbox and sends from Gmail
        was told "No connected mailbox can send right now"."""
        from app.services import custom_smtp_service

        gone = _smtp(db_session, test_user, name="gone")
        custom_smtp_service.remove_account(db_session, gone.id, test_user.id,
                                           now=NOW)
        db_session.add(m.GmailAccount(
            user_id=test_user.id, email_address="sender@leadpilot.dev",
            token_ciphertext=encrypt("{}"), token_expires_at=NOW + timedelta(hours=1),
            scopes="send read"))
        db_session.commit()

        assert "smtp_pool_exhausted" not in _codes(_report(db_session, test_user))

    def test_a_removed_mailbox_beside_a_switched_off_one_is_not_counted(
            self, db_session, test_user, no_redis):
        from app.services import custom_smtp_service

        gone = _smtp(db_session, test_user, name="gone")
        custom_smtp_service.remove_account(db_session, gone.id, test_user.id, now=NOW)
        _smtp(db_session, test_user, is_active=False, name="off")
        db_session.commit()

        f = _find(_report(db_session, test_user), "smtp_pool_exhausted")
        assert f["detail"].startswith("All 1 connected mailbox(es)")


# --------------------------------------------------------------------------
# Contract: GET /doctor's existing shape is unchanged
# --------------------------------------------------------------------------


class TestContract:
    def test_every_finding_matches_the_doctor_finding_contract(self, client, db_session,
                                                                test_user, no_redis):
        """frontend/src/lib/api/doctor.ts's DoctorFinding type. A new finding
        that adds or drops a key would silently break the frontend render."""
        strategy = _strategy(db_session, test_user)
        _lead(db_session, strategy, status=m.LeadStatus.DROPPED,
             enrichment_json={"dropped_reason": "domain_lookup_error"}, external_id="c1")
        _smtp(db_session, test_user, is_active=False, name="dead")

        r = client.get("/doctor")
        assert r.status_code == 200, r.text
        body = r.json()
        assert {"checked_at", "status", "summary", "findings", "autofix_enabled",
                "checks_failed", "actions", "can_fix"} <= set(body.keys())
        assert body["findings"], "fixture produced no findings to check the shape of"
        for f in body["findings"]:
            assert set(f.keys()) == FINDING_KEYS
        assert "leads_recoverable" in _codes(body)
        assert "smtp_pool_exhausted" in _codes(body)
