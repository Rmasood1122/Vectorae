"""POST /doctor/fix/{finding_code} (docs/features/pipeline-health-checks.md):
fixes for all four of PR1's fixable findings -- PR2 wired three (mutating,
strategy-scoped); PR2b wired the fourth, `smtp_pool_exhausted` (a pointer
report, account-scoped, never a write, R-C2).

Pins: dry_run=true always previews (writes/spends nothing); an applied fix
really calls the underlying primitive and its own guarantees (suppression,
only-unscored) still hold, since this dispatches to that SAME function;
report-only and unknown codes refuse with DIFFERENT errors; another
account's strategy_id is 404 regardless of finding_code (R-C4);
`smtp_pool_exhausted` never writes regardless of `dry_run` and never
leaks another tenant's mailboxes.

Offline and deterministic (R-G6): SQLite, FakeClaude, injected chains.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.core.crypto import encrypt
from app.db import models as m
from app.services import doctor_fixes

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _user(db, email):
    user = m.User(email=email, email_verified=True)
    db.add(user)
    db.commit()
    return user


def _strategy(db, user, *, status=m.StrategyStatus.VERIFIED):
    product = m.Product(user=user, name="Fire ITM audits", description="d",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          status=status)
    db.add(strategy)
    db.commit()
    return strategy


def _dropped(db, strategy, batch, *, reason, ext):
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="dataset",
                  external_id=ext, full_name="John A Smith", company="Cool Air LLC",
                  status=m.LeadStatus.DROPPED, enrichment_json={"dropped_reason": reason})
    db.add(lead)
    db.commit()
    return lead


def _batch(db, strategy, *, stage=m.BatchStage.FINALIZED):
    batch = m.LeadBatch(strategy_id=strategy.id, requested_leads=10, stage=stage,
                        source_provider="dataset", verifier_provider="fakeverifier")
    db.add(batch)
    db.commit()
    return batch


def _email_found(db, strategy, batch, *, ext):
    lead = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="apollo",
                  external_id=ext, full_name=f"Parked {ext}", title="Owner", company="Acme",
                  email=f"{ext}@acme.example", status=m.LeadStatus.EMAIL_FOUND)
    db.add(lead)
    db.commit()
    return lead


def _unscored(db, strategy, *, ext):
    lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id=ext,
                  full_name=f"Prospect {ext}", title="Owner", company="Acme",
                  email=f"{ext}@acme.example", status=m.LeadStatus.VERIFIED)
    db.add(lead)
    db.commit()
    return lead


def _fix(client, finding_code, **body):
    return client.post(f"/doctor/fix/{finding_code}", json=body)


def _smtp_account(db, user, *, is_active=True, name="one", daily_limit=25):
    address = f"{name}@mail.example.com"
    account = m.CustomSmtpAccount(
        user_id=user.id, email_address=address, smtp_host="smtp.example.com", smtp_port=587,
        smtp_username=address, smtp_password_ciphertext=encrypt("not-a-real-password"),
        daily_limit=daily_limit, is_active=is_active)
    db.add(account)
    db.commit()
    return account


def _sent_today(db, user, account, *, now=None):
    """One Message counted by custom_smtp_service.sends_today against `account`
    -- enough to push a daily_limit=1 mailbox to its cap without the full
    sequence-engine send path (M-72's ranking logic is not under test here).

    `now` defaults to the REAL current time, matching sends_today's own
    `now = now or datetime.now(timezone.utc)` default -- not the fixed NOW
    constant, which would make this message's `sent_at` fall on a different
    calendar day than whatever "today" sends_today computes once NOW's
    date is in the past (M-69's pattern: a test pinned to a fixed clock
    while the code under test reads the real one)."""
    now = now or datetime.now(timezone.utc)
    strategy = _strategy(db, user)
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name="Outreach")
    db.add(sequence)
    db.flush()
    lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id=f"cap-{account.id}",
                  full_name="Capped Lead", title="Owner", company="Acme",
                  email="capped@acme.example", status=m.LeadStatus.VERIFIED)
    db.add(lead)
    db.flush()
    message = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                        template="t", status=m.MessageStatus.SENT, sent_at=now,
                        sender_ref=f"smtp:{account.id}")
    db.add(message)
    db.commit()
    return message


# --------------------------------------------------------------------------
# 1. leads_recoverable / leads_stranded -> lead_recovery.recover
# --------------------------------------------------------------------------


class TestLeadsRecoverable:
    @pytest.fixture(autouse=True)
    def _no_chain(self, monkeypatch):
        from app.workers import lead_tasks

        started: list[str] = []
        monkeypatch.setattr(lead_tasks, "start_recovery_chain", started.append)
        return started

    def test_dry_run_is_the_default_and_writes_nothing(
            self, client, db_session, test_user, _no_chain):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        lead = _dropped(db_session, strategy, batch, reason="domain_lookup_error", ext="R1")

        r = _fix(client, "leads_recoverable", strategy_id=str(strategy.id))

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["dry_run"] is True and body["applied"] is False
        assert body["recovered"] == 1
        db_session.refresh(lead)
        assert lead.status is m.LeadStatus.DROPPED, "a dry run moved the lead"
        assert _no_chain == [], "a dry run started a recovery chain"

    def test_applying_it_recovers_respects_suppression_and_leads_stranded_shares_the_fix(
            self, client, db_session, test_user, _no_chain):
        # A decision-dropped lead stays untouched (proves this calls the REAL
        # lead_recovery.recover, not a copy); leads_stranded is a different
        # finding code but the same fix, so a stranded lead rides along.
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy)
        recoverable = _dropped(db_session, strategy, batch,
                               reason="domain_lookup_error", ext="R2")
        suppressed = _dropped(db_session, strategy, batch, reason="suppressed", ext="R3")
        batch.updated_at = NOW - timedelta(days=1)
        stranded = m.Lead(strategy_id=strategy.id, batch_id=batch.id, source="dataset",
                          external_id="R4", full_name="Pat Stranded", company="Co",
                          status=m.LeadStatus.ENRICHED, email=None)
        db_session.add(stranded)
        db_session.commit()

        r = _fix(client, "leads_stranded", strategy_id=str(strategy.id), dry_run=False)

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["applied"] is True and body["recovered"] == 1 and body["stranded"] == 1
        db_session.refresh(recoverable)
        db_session.refresh(suppressed)
        assert recoverable.status is m.LeadStatus.ENRICHED
        assert suppressed.status is m.LeadStatus.DROPPED, "a decision-dropped lead was touched"
        assert _no_chain == [str(batch.id)]


# --------------------------------------------------------------------------
# 2. batch_unverified_emails -> lead_batch_resume.resume_strategy
# --------------------------------------------------------------------------


class TestBatchUnverifiedEmails:
    @pytest.fixture(autouse=True)
    def _no_chain(self, monkeypatch):
        from app.workers import lead_tasks

        started: list[str] = []
        monkeypatch.setattr(lead_tasks, "start_resume_chain", started.append)
        return started

    def test_dry_run_is_the_default_and_writes_nothing(
            self, client, db_session, test_user, _no_chain):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy, stage=m.BatchStage.FAILED)
        _email_found(db_session, strategy, batch, ext="E1")

        r = _fix(client, "batch_unverified_emails", strategy_id=str(strategy.id))

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["dry_run"] is True and body["applied"] is False
        assert body["resumed"] == [str(batch.id)]
        db_session.refresh(batch)
        assert batch.stage is m.BatchStage.FAILED, "a dry run moved the batch's stage"
        assert _no_chain == []

    def test_applying_it_resumes_and_starts_the_chain(
            self, client, db_session, test_user, _no_chain):
        strategy = _strategy(db_session, test_user)
        batch = _batch(db_session, strategy, stage=m.BatchStage.FAILED)
        _email_found(db_session, strategy, batch, ext="E2")

        r = _fix(client, "batch_unverified_emails", strategy_id=str(strategy.id),
                dry_run=False)

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["applied"] is True
        assert body["resumed"] == [str(batch.id)]
        db_session.refresh(batch)
        assert batch.stage is m.BatchStage.VERIFYING
        assert _no_chain == [str(batch.id)]


# --------------------------------------------------------------------------
# 3. leads_unscored -> fpta_scoring.rescore_strategy
# --------------------------------------------------------------------------


class TestLeadsUnscored:
    def test_dry_run_counts_without_calling_the_scorer(
            self, client, db_session, test_user, monkeypatch):
        import app.services.fpta_scoring as fpta_mod

        strategy = _strategy(db_session, test_user)
        lead = _unscored(db_session, strategy, ext="U1")

        def _boom(*a, **kw):
            raise AssertionError("dry run must never call score_leads")

        monkeypatch.setattr(fpta_mod, "score_leads", _boom)

        r = _fix(client, "leads_unscored", strategy_id=str(strategy.id))

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["dry_run"] is True and body["applied"] is False
        assert body["would_score"] == 1
        db_session.refresh(lead)
        assert lead.fpta_scored_at is None

    def test_applying_it_scores_through_the_shared_service(
            self, client, db_session, test_user, fake_claude):
        # Goes through fpta_scoring.rescore_strategy -- the one place the
        # REST route and rescore_leads_fpta also call (CONN-SERVICES).
        strategy = _strategy(db_session, test_user)
        lead = _unscored(db_session, strategy, ext="U2")

        r = _fix(client, "leads_unscored", strategy_id=str(strategy.id), dry_run=False)

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["applied"] is True and body["scored"] == 1
        db_session.refresh(lead)
        assert lead.fpta_scored_at is not None


# --------------------------------------------------------------------------
# 4. smtp_pool_exhausted -> pointer report only (PR2b; no safe automatic fix
#    exists -- app/services/mailbox_health.py's resume() never enumerates
#    CustomSmtpAccount)
# --------------------------------------------------------------------------


class TestSmtpPoolExhausted:
    def test_lists_deactivated_and_active_but_capped_with_the_reactivation_route(
            self, client, db_session, test_user):
        dead = _smtp_account(db_session, test_user, is_active=False, name="dead")
        capped = _smtp_account(db_session, test_user, is_active=True, name="capped",
                               daily_limit=1)
        _sent_today(db_session, test_user, capped)
        healthy = _smtp_account(db_session, test_user, is_active=True, name="healthy",
                                daily_limit=25)

        r = _fix(client, "smtp_pool_exhausted")

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["applied"] is False
        assert body["reactivate_route"] == "PATCH /smtp-accounts/{id}"
        assert body["reactivate_body"] == {"is_active": True}
        assert [a["id"] for a in body["deactivated"]] == [str(dead.id)]
        assert [a["id"] for a in body["active_but_capped"]] == [str(capped.id)]
        assert body["active_but_capped"][0]["sends_today"] == 1
        assert body["active_but_capped"][0]["daily_cap"] == 1
        assert all(a["id"] != str(healthy.id)
                  for a in body["deactivated"] + body["active_but_capped"])

    def test_dry_run_true_and_false_return_the_identical_report_only_shape(
            self, client, db_session, test_user):
        _smtp_account(db_session, test_user, is_active=False, name="dead")

        r_default = _fix(client, "smtp_pool_exhausted")
        r_true = _fix(client, "smtp_pool_exhausted", dry_run=True)
        r_false = _fix(client, "smtp_pool_exhausted", dry_run=False)

        for r in (r_default, r_true, r_false):
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["applied"] is False
            assert "note" in body

    def test_makes_no_database_writes(self, client, db_session, test_user):
        dead = _smtp_account(db_session, test_user, is_active=False, name="dead")
        before = (dead.is_active, dead.email_address, dead.daily_limit)

        r = _fix(client, "smtp_pool_exhausted", dry_run=False)

        assert r.status_code == 200, r.text
        db_session.expire_all()
        refreshed = db_session.get(m.CustomSmtpAccount, dead.id)
        after = (refreshed.is_active, refreshed.email_address, refreshed.daily_limit)
        assert before == after


# --------------------------------------------------------------------------
# Refusals: report-only, unknown, and missing strategy_id
# --------------------------------------------------------------------------


class TestReportOnlyFindings:
    @pytest.mark.parametrize("code", sorted(doctor_fixes.REPORT_ONLY))
    def test_a_report_only_finding_is_refused_with_its_own_code(self, client, code):
        r = _fix(client, code)

        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "finding_has_no_fix"


class TestUnknownFindingCode:
    def test_a_code_that_is_not_fixable_at_all_is_refused_differently(self, client):
        r = _fix(client, "totally_bogus_code")

        assert r.status_code == 404, r.text
        assert r.json()["detail"]["error"] == "unknown_finding_code"


class TestStrategyRequired:
    @pytest.mark.parametrize("code", sorted(doctor_fixes.NEEDS_STRATEGY))
    def test_a_strategy_scoped_fix_without_a_strategy_id_is_refused(self, client, code):
        r = _fix(client, code)

        assert r.status_code == 422, r.text
        assert r.json()["detail"]["error"] == "strategy_id_required"


# --------------------------------------------------------------------------
# Tenant isolation (R-C4)
# --------------------------------------------------------------------------


class TestTenantIsolation:
    @pytest.fixture()
    def theirs(self, db_session):
        other = _user(db_session, "other-doctor-fix@leadpilot.dev")
        return _strategy(db_session, other)

    def test_another_tenants_strategy_is_404_for_a_fixable_code(self, client, theirs):
        r = _fix(client, "leads_recoverable", strategy_id=str(theirs.id))

        assert r.status_code == 404

    def test_another_tenants_strategy_is_404_for_a_report_only_or_unknown_code_too(
            self, client, theirs):
        # A probe pairing another tenant's strategy with a report-only or an
        # unknown code must learn nothing about it -- both 404 exactly as the
        # fixable one does, with the ownership check's plain "not found"
        # detail, never a coded "finding_has_no_fix"/"unknown_finding_code".
        for code in ("sequences_overlap", "totally_bogus_code"):
            r = _fix(client, code, strategy_id=str(theirs.id))
            assert r.status_code == 404
            detail = r.json()["detail"]
            assert not (isinstance(detail, dict)
                       and detail.get("error") in ("finding_has_no_fix", "unknown_finding_code"))

    def test_smtp_pool_report_never_lists_another_tenants_mailboxes(
            self, client, db_session, test_user):
        other = _user(db_session, "other-smtp-fix@leadpilot.dev")
        _smtp_account(db_session, other, is_active=False, name="theirs")
        _smtp_account(db_session, test_user, is_active=False, name="mine")

        r = _fix(client, "smtp_pool_exhausted")

        assert r.status_code == 200, r.text
        addresses = [a["email_address"] for a in r.json()["deactivated"]]
        assert addresses == ["mine@mail.example.com"]


def test_only_a_manager_or_owner_may_run_a_fix(db_session):
    """Same gate as POST /doctor/fix (tests/test_doctor.py)."""
    from fastapi import HTTPException
    from starlette.requests import Request

    from app.api.doctor import DoctorFixRequest, run_doctor_fix

    req = Request({"type": "http", "headers": [], "method": "POST",
                   "path": "/doctor/fix/leads_recoverable"})
    req.state.workspace_role = "viewer"
    with pytest.raises(HTTPException) as exc:
        run_doctor_fix("leads_recoverable", DoctorFixRequest(), req, db_session, None)
    assert exc.value.status_code == 403
