"""Tests for monthly send-approval pre-authorization (Option C).

Covers:
  * Service layer: create_or_replace, get_active, cancel, run_scheduled_approvals
  * Gate: feature disabled by default, refuses without system setting
  * LinkedIn never pre-authorized
  * Beat task integration path
  * API endpoints: POST, GET, DELETE /send-approval/pre-authorize
  * Expiry: expired pre-auth is not returned, not approved
  * Migration 0114_send_approval_pre_auth joins the chain as a single head
    (three 0115 revisions and the 0116 merge have since moved it on)

    (it was the head until the three 0115 revisions landed)
  * GAP-LV-09: cancelling a pre-auth REVOKES the daily approvals the beat
    minted from it, and a decline is not undone by the next morning's beat
    run -- the stop survives the day boundary
    (docs/features/send-stop-revocation.md)
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.db import models as m
from app.services import daily_send_approval as dsa
from app.services import send_approval_pre_auth as svc
from tests.conftest import auth_headers

#: Captured at import, before conftest's autouse `daily_send_approval_off`
#: replaces it for the test run (the same trick the sealed suite uses).
_REAL_ENABLED = dsa.enabled


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _enable_feature(monkeypatch):
    """Patch system_settings.get to return True for SETTING_KEY, False otherwise."""
    orig_get = None

    def _patched_get(db, key):
        if key == svc.SETTING_KEY:
            return True
        if orig_get:
            return orig_get(db, key)
        return None

    import app.services.system_settings as ss
    monkeypatch.setattr(ss, "get", _patched_get)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _settings_on(monkeypatch, keys: set[str]) -> None:
    """Turn the named system settings ON, leaving every other setting at its
    real value (so no other send gate changes behaviour under these tests)."""
    import app.services.system_settings as ss

    orig_get = ss.get

    def _patched_get(db, key):
        if key in keys:
            return True
        return orig_get(db, key)

    monkeypatch.setattr(ss, "get", _patched_get)


# GAP-LV-09 clocks. Every instant a test compares against is pinned here and
# passed in explicitly -- nothing is read from the real clock and nothing is
# left to a DB default (MEMORY.md M-69).
DAY1_SET = datetime(2026, 8, 11, 7, 0, tzinfo=timezone.utc)     # owner pre-authorizes
DAY1_BEAT = datetime(2026, 8, 11, 7, 30, tzinfo=timezone.utc)   # the 07:30 UTC beat
DAY1_NOON = datetime(2026, 8, 11, 12, 0, tzinfo=timezone.utc)   # owner revokes
DAY1_EVENING = datetime(2026, 8, 11, 18, 0, tzinfo=timezone.utc)
DAY2_BEAT = datetime(2026, 8, 12, 7, 30, tzinfo=timezone.utc)   # the NEXT morning
DAY2_NOON = datetime(2026, 8, 12, 12, 0, tzinfo=timezone.utc)   # inside the send window
DAY3_BEAT = datetime(2026, 8, 13, 7, 30, tzinfo=timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Migration head: must be 0114
# ---------------------------------------------------------------------------

def test_migration_head_is_0114():
    import os, re
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    versions = os.path.join(root, "alembic", "versions")
    revisions, parents = set(), set()
    for name in os.listdir(versions):
        if name.endswith(".py"):
            source = open(os.path.join(versions, name), encoding="utf-8").read()
            rev = re.search(r'^revision\s*=\s*"([^"]+)"', source, re.M)
            down = re.search(r'^down_revision\s*=\s*(\([^)]*\)|[^\n]+)', source, re.M)
            if rev:
                revisions.add(rev.group(1))
            if down:
                parents.update(re.findall(r'"([^"]+)"', down.group(1)))
    from scripts.activate_with_keys import TARGET_REVISION  # noqa: PLC0415

    # One head, and the activation script targets it. 0114 stopped being the
    # head when 0115 landed, so what is asserted is that 0114 is still IN
    # the chain and that nothing has branched -- not that it is last.
    head = revisions - parents
    assert len(head) == 1, f"expected exactly one head, got {head}"
    assert head == {TARGET_REVISION}
    assert "0114_send_approval_pre_auth" in revisions
    assert "0114_send_approval_pre_auth" in parents or head == {
        "0114_send_approval_pre_auth"}


# ---------------------------------------------------------------------------
# Service layer: feature gate
# ---------------------------------------------------------------------------

class TestFeatureGate:
    def test_disabled_by_default(self, db_session, test_user):
        with pytest.raises(svc.PreAuthError, match="not enabled"):
            svc.create_or_replace(db_session, test_user.id,
                                  actor_id=test_user.id, days=7)

    def test_enabled_allows_create(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        row = svc.create_or_replace(db_session, test_user.id,
                                    actor_id=test_user.id, days=7)
        db_session.commit()
        assert row.id is not None
        assert row.user_id == test_user.id

    def test_days_zero_raises(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        with pytest.raises(svc.PreAuthError, match="days must be"):
            svc.create_or_replace(db_session, test_user.id,
                                  actor_id=test_user.id, days=0)

    def test_days_above_max_raises(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        with pytest.raises(svc.PreAuthError, match="days must be"):
            svc.create_or_replace(db_session, test_user.id,
                                  actor_id=test_user.id, days=svc.MAX_DAYS + 1)


# ---------------------------------------------------------------------------
# Service layer: create / get / cancel
# ---------------------------------------------------------------------------

class TestCreateGetCancel:
    def test_create_stores_email_channel_only(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        row = svc.create_or_replace(db_session, test_user.id,
                                    actor_id=test_user.id, days=30)
        db_session.commit()
        assert list(row.channels_json) == ["email"]
        assert "linkedin" not in row.channels_json

    def test_authorized_until_is_days_from_now(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        now = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        row = svc.create_or_replace(db_session, test_user.id,
                                    actor_id=test_user.id, days=7, now=now)
        db_session.commit()
        expected = now + timedelta(days=7)
        assert row.authorized_until == expected

    def test_replace_overwrites_existing(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        svc.create_or_replace(db_session, test_user.id,
                              actor_id=test_user.id, days=5)
        db_session.commit()
        row2 = svc.create_or_replace(db_session, test_user.id,
                                     actor_id=test_user.id, days=15)
        db_session.commit()
        # Only one row for this user
        from sqlalchemy import select
        rows = db_session.execute(
            select(m.SendApprovalPreAuth).where(
                m.SendApprovalPreAuth.user_id == test_user.id
            )
        ).scalars().all()
        assert len(rows) == 1
        assert rows[0].id == row2.id

    def test_get_active_returns_row(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        now = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        svc.create_or_replace(db_session, test_user.id,
                              actor_id=test_user.id, days=7, now=now)
        db_session.commit()
        row = svc.get_active(db_session, test_user.id, now=now)
        assert row is not None
        assert row.user_id == test_user.id

    def test_get_active_returns_none_when_expired(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        now = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        svc.create_or_replace(db_session, test_user.id,
                              actor_id=test_user.id, days=1, now=now)
        db_session.commit()
        # Check 2 days later: expired
        future = now + timedelta(days=2)
        row = svc.get_active(db_session, test_user.id, now=future)
        assert row is None

    def test_cancel_removes_row(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        svc.create_or_replace(db_session, test_user.id,
                              actor_id=test_user.id, days=7)
        db_session.commit()
        result = svc.cancel(db_session, test_user.id)
        db_session.commit()
        assert result is True
        assert svc.get_active(db_session, test_user.id) is None

    def test_cancel_returns_false_when_nothing(self, db_session, test_user):
        result = svc.cancel(db_session, test_user.id)
        assert result is False

    def test_does_not_return_another_users_pre_auth(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        other = m.User(email="other_preauth@x.com", password_hash="x")
        db_session.add(other)
        db_session.commit()
        svc.create_or_replace(db_session, other.id,
                              actor_id=other.id, days=7)
        db_session.commit()
        # test_user should see nothing
        assert svc.get_active(db_session, test_user.id) is None


# ---------------------------------------------------------------------------
# Beat task: run_scheduled_approvals
# ---------------------------------------------------------------------------

class TestRunScheduledApprovals:
    def test_calls_approve_for_active_pre_auth(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        now = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        svc.create_or_replace(db_session, test_user.id,
                              actor_id=test_user.id, days=7, now=now)
        db_session.commit()

        approve_calls = []

        def _fake_approve(db, user_id, *, actor_id, channels, **kwargs):
            approve_calls.append({"user_id": user_id, "channels": channels,
                                  "actor_id": actor_id})
            return {"released": 0}

        import app.services.daily_send_approval as dsa
        monkeypatch.setattr(dsa, "approve", _fake_approve)

        result = svc.run_scheduled_approvals(db_session, now=now)
        assert result["approved"] == 1
        assert result["skipped"] == 0
        assert result["errors"] == []
        assert len(approve_calls) == 1
        assert approve_calls[0]["channels"] == ["email"]

    def test_never_approves_linkedin(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        now = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        # Manually inject a row with linkedin (should never happen via create_or_replace,
        # but we guard it here too)
        row = m.SendApprovalPreAuth(
            user_id=test_user.id,
            channels_json=["email", "linkedin"],  # malicious/corrupt row
            authorized_until=now + timedelta(days=1),
            authorized_by_actor_id=test_user.id,
        )
        db_session.add(row)
        db_session.commit()

        approve_calls = []

        def _fake_approve(db, user_id, *, actor_id, channels, linkedin_risk_acknowledged, **kwargs):
            approve_calls.append({"channels": channels,
                                  "linkedin_risk_acknowledged": linkedin_risk_acknowledged})
            if "linkedin" in channels and not linkedin_risk_acknowledged:
                from app.services.daily_send_approval import ApprovalError
                raise ApprovalError("approving LinkedIn needs linkedin_risk_acknowledged: true")
            return {"released": 0}

        import app.services.daily_send_approval as dsa
        monkeypatch.setattr(dsa, "approve", _fake_approve)

        result = svc.run_scheduled_approvals(db_session, now=now)
        # The beat task passes linkedin_risk_acknowledged=False so approve() rejects it
        # → recorded as error, not approved
        assert result["approved"] == 0
        assert len(result["errors"]) == 1

    def test_skips_expired_rows(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        now = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        past = now - timedelta(days=1)
        row = m.SendApprovalPreAuth(
            user_id=test_user.id,
            channels_json=["email"],
            authorized_until=past,
            authorized_by_actor_id=test_user.id,
        )
        db_session.add(row)
        db_session.commit()

        approve_calls = []
        import app.services.daily_send_approval as dsa
        monkeypatch.setattr(dsa, "approve", lambda *a, **k: approve_calls.append(1) or {"released": 0})

        result = svc.run_scheduled_approvals(db_session, now=now)
        assert result["approved"] == 0
        assert approve_calls == []

    def test_handles_approve_error_gracefully(self, db_session, test_user, monkeypatch):
        _enable_feature(monkeypatch)
        now = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        svc.create_or_replace(db_session, test_user.id,
                              actor_id=test_user.id, days=7, now=now)
        db_session.commit()

        import app.services.daily_send_approval as dsa
        monkeypatch.setattr(dsa, "approve",
                            lambda *a, **k: (_ for _ in ()).throw(dsa.ApprovalError("some error")))

        result = svc.run_scheduled_approvals(db_session, now=now)
        assert result["approved"] == 0
        assert len(result["errors"]) == 1


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------

class TestPreAuthorizeAPI:
    def test_post_creates_pre_auth_when_enabled(self, client, monkeypatch):
        from app.services import send_approval_pre_auth as s
        monkeypatch.setattr(s, "_feature_enabled", lambda db: True)
        resp = client.post("/send-approval/pre-authorize", json={"days": 7})
        assert resp.status_code == 201
        data = resp.json()
        assert data["channels"] == ["email"]
        assert "authorized_until" in data

    def test_post_rejected_when_feature_disabled(self, client):
        resp = client.post("/send-approval/pre-authorize", json={"days": 7})
        assert resp.status_code == 422
        assert "not enabled" in resp.json()["detail"]

    def test_post_rejects_days_above_max(self, client, monkeypatch):
        from app.services import send_approval_pre_auth as s
        monkeypatch.setattr(s, "_feature_enabled", lambda db: True)
        resp = client.post("/send-approval/pre-authorize", json={"days": 999})
        assert resp.status_code == 422

    def test_get_returns_null_when_no_pre_auth(self, client):
        resp = client.get("/send-approval/pre-authorize")
        assert resp.status_code == 200
        data = resp.json()
        assert data["active"] is False
        assert data["channels"] == []

    def test_get_returns_active_pre_auth(self, client, db_session, test_user, monkeypatch):
        from app.services import send_approval_pre_auth as s
        monkeypatch.setattr(s, "_feature_enabled", lambda db: True)
        s.create_or_replace(db_session, test_user.id,
                            actor_id=test_user.id, days=14)
        db_session.commit()
        resp = client.get("/send-approval/pre-authorize")
        assert resp.status_code == 200
        data = resp.json()
        assert data["active"] is True
        assert "email" in data["channels"]

    def test_delete_cancels_pre_auth(self, client, db_session, test_user, monkeypatch):
        from app.services import send_approval_pre_auth as s
        monkeypatch.setattr(s, "_feature_enabled", lambda db: True)
        s.create_or_replace(db_session, test_user.id,
                            actor_id=test_user.id, days=14)
        db_session.commit()
        resp = client.delete("/send-approval/pre-authorize")
        assert resp.status_code == 204
        # Confirm gone
        resp2 = client.get("/send-approval/pre-authorize")
        assert resp2.json()["active"] is False

    def test_api_key_cannot_create_pre_auth(self, client, db_session, test_user, monkeypatch):
        from app.services import api_keys, send_approval_pre_auth as s
        monkeypatch.setattr(s, "_feature_enabled", lambda db: True)
        _row, key = api_keys.create(db_session, test_user.id, "zapier-preauth-test")
        db_session.commit()
        resp = client.post(
            "/send-approval/pre-authorize",
            json={"days": 7},
            headers={"Authorization": f"Bearer {key}"},
        )
        # API key hits _require_person → 403
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# GAP-LV-09: the stop must survive the day boundary
# ---------------------------------------------------------------------------


def _pre_authorized_and_approved(db_session, user, monkeypatch):
    """Production shape of GAP-LV-09: monthly approval mode is ON, the owner
    pre-authorizes 30 days, and the 07:30 beat has minted a DailySendApproval
    row valid for 30 days."""
    _settings_on(monkeypatch, {svc.SETTING_KEY, dsa.MONTHLY_APPROVAL_FLAG})
    svc.create_or_replace(db_session, user.id, actor_id=user.id, days=30, now=DAY1_SET)
    db_session.commit()
    out = svc.run_scheduled_approvals(db_session, now=DAY1_BEAT)
    assert out["approved"] == 1, out
    row = db_session.query(m.DailySendApproval).one()
    assert row.status == dsa.APPROVED
    # The long-dated instant that outlived the revocation in production.
    assert _aware(row.valid_until) == DAY1_BEAT + timedelta(days=30)
    return row


class TestCancelRevokesTheApprovalsItMinted:
    def test_the_following_day_is_not_approved_after_a_cancel(
            self, db_session, test_user, monkeypatch):
        """THE decisive test. Pre-auth active, the beat has minted a long-dated
        approval, the owner cancels -- and the NEXT DAY nothing is approved."""
        minted = _pre_authorized_and_approved(db_session, test_user, monkeypatch)

        assert svc.cancel(db_session, test_user.id, now=DAY1_NOON) is True
        db_session.commit()
        assert svc.get_active(db_session, test_user.id, now=DAY1_NOON) is None

        # Same day: the decision the owner revoked is no longer in force.
        assert dsa.effective_decision(db_session, test_user.id, DAY1_NOON) is None
        assert dsa.state(db_session, test_user.id, DAY1_NOON)["status"] == dsa.PENDING

        # ACROSS THE DAY BOUNDARY -- the exact failure mode (GAP-LV-09 step 5).
        assert dsa.effective_decision(db_session, test_user.id, DAY2_NOON) is None
        tomorrow = dsa.state(db_session, test_user.id, DAY2_NOON)
        assert tomorrow["status"] == dsa.PENDING
        assert tomorrow["approved_channels"] == []
        # ... and the day after that.
        assert dsa.effective_decision(db_session, test_user.id, DAY3_BEAT) is None

        # The decision itself is kept as a record; only its validity is cut
        # back to the revocation instant.
        db_session.refresh(minted)
        assert minted.status == dsa.APPROVED
        assert _aware(minted.valid_until) == DAY1_NOON

    def test_the_revocation_is_audited(self, db_session, test_user, monkeypatch):
        _pre_authorized_and_approved(db_session, test_user, monkeypatch)
        svc.cancel(db_session, test_user.id, now=DAY1_NOON)
        db_session.commit()
        rows = (db_session.query(m.ComplianceAuditLog)
                .filter_by(decision=svc.AUDIT_REVOKED).all())
        assert len(rows) == 1
        assert rows[0].user_id == test_user.id
        assert rows[0].checks_json["approvals_revoked"] == 1
        assert rows[0].checks_json["reason"] == svc.REASON_CANCELLED
        assert rows[0].checks_json["revoked_at"] == DAY1_NOON.isoformat()

    def test_cancel_is_idempotent_and_still_reports_whether_one_existed(
            self, db_session, test_user, monkeypatch):
        _pre_authorized_and_approved(db_session, test_user, monkeypatch)
        assert svc.cancel(db_session, test_user.id, now=DAY1_NOON) is True
        db_session.commit()
        assert svc.cancel(db_session, test_user.id, now=DAY1_NOON + timedelta(minutes=1)) is False
        db_session.commit()
        assert dsa.effective_decision(db_session, test_user.id, DAY2_NOON) is None

    def test_cancel_revokes_even_when_the_pre_auth_has_already_expired(
            self, db_session, test_user, monkeypatch):
        """The pre-auth row can expire on its own while a 30-day approval it
        minted is still in force; `cancel` returns False and still stops it."""
        _settings_on(monkeypatch, {svc.SETTING_KEY, dsa.MONTHLY_APPROVAL_FLAG})
        svc.create_or_replace(db_session, test_user.id, actor_id=test_user.id,
                              days=1, now=DAY1_SET)
        db_session.commit()
        svc.run_scheduled_approvals(db_session, now=DAY1_BEAT)
        svc.cancel(db_session, test_user.id)            # row gone, no `now` passed
        db_session.commit()
        later = DAY1_BEAT + timedelta(days=3)
        assert svc.cancel(db_session, test_user.id, now=later) is False
        db_session.commit()
        assert dsa.effective_decision(db_session, test_user.id, later) is None

    def test_another_accounts_approval_is_untouched(self, db_session, test_user, monkeypatch):
        other = m.User(email="other-preauth-revoke@leadpilot.dev", password_hash="x")
        db_session.add(other)
        db_session.commit()
        _settings_on(monkeypatch, {svc.SETTING_KEY, dsa.MONTHLY_APPROVAL_FLAG})
        for user in (test_user, other):
            svc.create_or_replace(db_session, user.id, actor_id=user.id, days=30, now=DAY1_SET)
            db_session.commit()
        assert svc.run_scheduled_approvals(db_session, now=DAY1_BEAT)["approved"] == 2

        svc.cancel(db_session, test_user.id, now=DAY1_NOON)
        db_session.commit()
        assert dsa.effective_decision(db_session, test_user.id, DAY2_NOON) is None
        kept = dsa.effective_decision(db_session, other.id, DAY2_NOON)
        assert kept is not None and kept.status == dsa.APPROVED

    def test_the_send_path_defers_the_next_day_after_a_cancel(
            self, db_session, test_user, monkeypatch, enrolled, verified_leads, fake_channel):
        """End to end through the real gate: after the cancel, the next day's
        automatic message is DEFERRED (still SCHEDULED, never sent)."""
        from app.workers import outreach_tasks

        monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)
        monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, a: fake_channel)
        _pre_authorized_and_approved(db_session, test_user, monkeypatch)
        svc.cancel(db_session, test_user.id, now=DAY1_NOON)
        db_session.commit()

        message = (db_session.query(m.Message)
                   .filter_by(status=m.MessageStatus.SCHEDULED)
                   .order_by(m.Message.created_at, m.Message.id).first())
        result = outreach_tasks.send_message_impl(db_session, message.id, now=DAY2_NOON)
        db_session.refresh(message)
        assert result == dsa.SEND_RESULT_AWAITING
        assert message.status is m.MessageStatus.SCHEDULED
        assert fake_channel.sent == []


class TestADeclineSurvivesTheNextBeatRun:
    def test_the_beat_does_not_re_approve_after_a_decline(
            self, db_session, test_user, monkeypatch):
        _pre_authorized_and_approved(db_session, test_user, monkeypatch)
        dsa.decline(db_session, test_user.id, actor_id=test_user.id,
                    note="stop", now=DAY1_EVENING)

        out = svc.run_scheduled_approvals(db_session, now=DAY2_BEAT)
        assert out["approved"] == 0
        assert out["declined"] == 1
        assert out["errors"] == []

        assert dsa.effective_decision(db_session, test_user.id, DAY2_NOON) is None
        assert dsa.state(db_session, test_user.id, DAY2_NOON)["status"] == dsa.PENDING
        # And the next morning too: nothing resumes on its own.
        assert svc.run_scheduled_approvals(db_session, now=DAY3_BEAT)["approved"] == 0
        assert dsa.effective_decision(
            db_session, test_user.id, DAY3_BEAT + timedelta(hours=4)) is None

    def test_a_decline_on_a_later_day_revokes_the_long_dated_approval_too(
            self, db_session, test_user, monkeypatch):
        """The production sequence: the approval was decided on one day with a
        far-off `valid_until`, and the owner declines on a LATER day -- a
        different row. The decline covers that day only, so unless the old
        approval is revoked it is back in force the morning after."""
        minted = _pre_authorized_and_approved(db_session, test_user, monkeypatch)
        dsa.decline(db_session, test_user.id, actor_id=test_user.id, now=DAY2_NOON)

        db_session.refresh(minted)
        assert _aware(minted.valid_until) == DAY2_NOON
        in_force = dsa.effective_decision(db_session, test_user.id,
                                          DAY2_NOON + timedelta(hours=1))
        assert in_force is not None and in_force.status == dsa.DECLINED
        # The day after, once the decline itself has expired.
        assert dsa.effective_decision(db_session, test_user.id, DAY3_BEAT) is None
        assert dsa.state(db_session, test_user.id, DAY3_BEAT)["status"] == dsa.PENDING

    def test_a_decline_before_the_pre_auth_does_not_block_it(
            self, db_session, test_user, monkeypatch):
        """Precision: the owner declined, then DELIBERATELY pre-authorized
        afterwards. The later authorization is the owner's current word."""
        _settings_on(monkeypatch, {svc.SETTING_KEY, dsa.MONTHLY_APPROVAL_FLAG})
        dsa.decline(db_session, test_user.id, actor_id=test_user.id, now=DAY1_SET)
        svc.create_or_replace(db_session, test_user.id, actor_id=test_user.id,
                              days=30, now=DAY1_NOON)
        db_session.commit()
        out = svc.run_scheduled_approvals(db_session, now=DAY2_BEAT)
        assert out["approved"] == 1
        assert out["declined"] == 0

    def test_a_later_approval_lets_the_beat_resume(self, db_session, test_user, monkeypatch):
        _pre_authorized_and_approved(db_session, test_user, monkeypatch)
        dsa.decline(db_session, test_user.id, actor_id=test_user.id, now=DAY1_EVENING)
        assert svc.run_scheduled_approvals(db_session, now=DAY2_BEAT)["approved"] == 0
        # The owner approves by hand: that is a newer decision than the decline.
        dsa.approve(db_session, test_user.id, actor_id=test_user.id,
                    channels=["email"], now=DAY2_NOON)
        assert svc.run_scheduled_approvals(db_session, now=DAY3_BEAT)["approved"] == 1
