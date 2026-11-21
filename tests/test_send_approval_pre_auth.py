"""Tests for monthly send-approval pre-authorization (Option C).

Covers:
  * Service layer: create_or_replace, get_active, cancel, run_scheduled_approvals
  * Gate: feature disabled by default, refuses without system setting
  * LinkedIn never pre-authorized
  * Beat task integration path
  * API endpoints: POST, GET, DELETE /send-approval/pre-authorize
  * Expiry: expired pre-auth is not returned, not approved
 claude/compassionate-tesla-nytoi2
  * Migration head advances to 0114_send_approval_pre_auth (since moved on by 0115)

  * Migration 0114_send_approval_pre_auth joins the chain as a single head
    (it was the head until 0115_business_record_title landed)
 master
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.db import models as m
from app.services import send_approval_pre_auth as svc
from tests.conftest import auth_headers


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
            down = re.search(r'^down_revision\s*=\s*(.+)$', source, re.M)
            if rev:
                revisions.add(rev.group(1))
            if down:
                parents.update(re.findall(r'"([^"]+)"', down.group(1)))
    from scripts.activate_with_keys import TARGET_REVISION  # noqa: PLC0415

    # One head, and the activation script targets it. 0114 stopped being the
    # head when 0115 landed, so what is asserted is that 0114 is still IN
    # the chain and that nothing has branched -- not that it is last.
    head = revisions - parents
 claude/compassionate-tesla-nytoi2
    assert head == {"0115_autopilot_channel_mode"}, f"unexpected head: {head}"

    assert len(head) == 1, f"expected exactly one head, got {head}"
    assert head == {TARGET_REVISION}
    assert "0114_send_approval_pre_auth" in revisions
    assert "0114_send_approval_pre_auth" in parents or head == {
        "0114_send_approval_pre_auth"}
 master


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
