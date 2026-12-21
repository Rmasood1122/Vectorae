"""Tests for custom SMTP account management and selection.

Covers:
  * add_account / list_accounts / remove_account / pick_account service layer
  * API endpoints: POST, GET, DELETE, PATCH /smtp-accounts
  * SmtpChannel: send, health_check (mocked SMTP sockets)
  * outreach_tasks._account_for_strategy falls back to SMTP when no Gmail
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app.db import models as m
from app.integrations.outreach_base import OutboundMessage
from app.services.smtp_channel import SmtpChannel
from app.services import custom_smtp_service as svc
from tests.conftest import auth_headers


# ---------------------------------------------------------------------------
# Migration head check
# ---------------------------------------------------------------------------


def test_it_is_the_only_head_and_the_activation_script_targets_it():
    from scripts.activate_with_keys import TARGET_REVISION  # noqa: PLC0415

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
    # Exactly one head, and the activation script targets it. The head
    # itself is NOT spelled out: it moves with every new migration (0115
    # made the literal "0114_send_approval_pre_auth" false), and what this
    # test exists to catch is a SECOND head or an activation script left
    # behind -- the same correction tests/test_business_dataset_migration.py
    # made when 0109 stopped being the head.
    head = revisions - parents
    assert len(head) == 1, f"expected exactly one head, got {head}"
    assert head == {TARGET_REVISION}
    assert "0113_custom_smtp_accounts" in parents


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_smtp_account(db_session, user, **kwargs) -> m.CustomSmtpAccount:
    from app.core.crypto import encrypt
    defaults = dict(
        user_id=user.id,
        email_address="sender@example.com",
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username="sender@example.com",
        smtp_password_ciphertext=encrypt("test-password"),
        use_tls=True,
        daily_limit=25,
        is_active=True,
    )
    defaults.update(kwargs)
    acct = m.CustomSmtpAccount(**defaults)
    db_session.add(acct)
    db_session.commit()
    return acct


# ---------------------------------------------------------------------------
# Service layer tests
# ---------------------------------------------------------------------------


class TestAddAccount:
    def test_adds_account_with_encrypted_password(self, db_session, test_user):
        acct = svc.add_account(
            db_session, test_user.id,
            email_address="a@test.com",
            smtp_host="smtp.test.com",
            smtp_port=587,
            smtp_username="a@test.com",
            smtp_password="secret123",
        )
        db_session.commit()
        assert acct.id is not None
        assert acct.smtp_password_ciphertext != "secret123"

    def test_rejects_over_max_accounts(self, db_session, test_user):
        from app.services.smtp_channel import MAX_ACCOUNTS_PER_USER
        for i in range(MAX_ACCOUNTS_PER_USER):
            _make_smtp_account(db_session, test_user,
                               email_address=f"a{i}@test.com",
                               smtp_username=f"a{i}@test.com")
        with pytest.raises(svc.SmtpServiceError, match="maximum"):
            svc.add_account(
                db_session, test_user.id,
                email_address="overflow@test.com",
                smtp_host="smtp.test.com",
                smtp_port=587,
                smtp_username="overflow@test.com",
                smtp_password="pass",
            )


class TestListAccounts:
    def test_returns_only_active_accounts_for_user(self, db_session, test_user):
        a1 = _make_smtp_account(db_session, test_user, email_address="a1@t.com",
                                smtp_username="a1@t.com")
        a2 = _make_smtp_account(db_session, test_user, email_address="a2@t.com",
                                smtp_username="a2@t.com", is_active=False)
        result = svc.list_accounts(db_session, test_user.id)
        ids = [r.id for r in result]
        assert a1.id in ids
        assert a2.id not in ids

    def test_does_not_return_other_users_accounts(self, db_session, test_user):
        other = m.User(email="other@x.com", password_hash="x")
        db_session.add(other)
        db_session.commit()
        _make_smtp_account(db_session, other, email_address="other@x.com",
                           smtp_username="other@x.com")
        result = svc.list_accounts(db_session, test_user.id)
        assert all(r.user_id == test_user.id for r in result)


class TestRemoveAccount:
    def test_soft_deletes(self, db_session, test_user):
        acct = _make_smtp_account(db_session, test_user)
        svc.remove_account(db_session, acct.id, test_user.id)
        db_session.commit()
        db_session.refresh(acct)
        assert acct.is_active is False

    def test_raises_for_wrong_user(self, db_session, test_user):
        other = m.User(email="other2@x.com", password_hash="x")
        db_session.add(other)
        db_session.commit()
        acct = _make_smtp_account(db_session, other, email_address="o@x.com",
                                  smtp_username="o@x.com")
        with pytest.raises(svc.SmtpServiceError):
            svc.remove_account(db_session, acct.id, test_user.id)


class TestPickAccount:
    def test_returns_none_with_no_accounts(self, db_session, test_user):
        assert svc.pick_account(db_session, test_user.id) is None

    def test_returns_account_under_limit(self, db_session, test_user):
        acct = _make_smtp_account(db_session, test_user)
        picked = svc.pick_account(db_session, test_user.id)
        assert picked is not None
        assert picked.id == acct.id

    def test_skips_account_at_daily_limit(self, db_session, test_user):
        acct = _make_smtp_account(db_session, test_user, daily_limit=1)
        with patch("app.services.custom_smtp_service.sends_today") as mock_sends:
            mock_sends.return_value = 1  # at the limit
            result = svc.pick_account(db_session, test_user.id)
        assert result is None

    def test_picks_account_with_fewer_sends(self, db_session, test_user):
        a1 = _make_smtp_account(db_session, test_user,
                                email_address="a1@t.com", smtp_username="a1@t.com")
        a2 = _make_smtp_account(db_session, test_user,
                                email_address="a2@t.com", smtp_username="a2@t.com")
        # a1 has 2 sends, a2 has 0 — pick_account should return a2
        with patch("app.services.custom_smtp_service.sends_today") as mock_sends:
            def _side_effect(session, account_id):
                if account_id == a1.id:
                    return 2
                return 0
            mock_sends.side_effect = _side_effect
            picked = svc.pick_account(db_session, test_user.id)
        assert picked is not None
        assert picked.id == a2.id


class TestWarmupLimit:
    """warmup_limit() caps sends based on account age, never below 1."""

    def _account_aged(self, db_session, test_user, days_old: int) -> m.CustomSmtpAccount:
        from datetime import timedelta, timezone
        acct = _make_smtp_account(db_session, test_user,
                                  email_address=f"w{days_old}@t.com",
                                  smtp_username=f"w{days_old}@t.com",
                                  daily_limit=50)
        # backdate created_at
        acct.created_at = datetime.now(timezone.utc) - timedelta(days=days_old)
        db_session.flush()
        return acct

    # REQUIREMENT CHANGED 2026-12-15 (founder instruction, GAP-OUT-28): the
    # four-week 5 / 10 / 15 / 20 ramp is replaced by a FLAT
    # WARMUP_DAILY_CAP for every day of warmup. These expectations are
    # inverted with that requirement named, not loosened to pass (R-G2, M-62):
    # the old ones asserted a ramp the product no longer has.

    def test_day_1_is_already_at_the_flat_cap(self, db_session, test_user):
        """There is no ramp: a mailbox added today sends the full cap today."""
        acct = self._account_aged(db_session, test_user, 0)
        assert svc.warmup_limit(acct) == svc.WARMUP_DAILY_CAP

    def test_every_day_of_warmup_is_the_same_cap(self, db_session, test_user):
        for days_old in (0, 6, 7, 14, 21, 27):
            acct = self._account_aged(db_session, test_user, days_old)
            assert svc.warmup_limit(acct) == svc.WARMUP_DAILY_CAP, days_old

    # REQUIREMENT CHANGED 2026-12-21 (founder instruction): 50 per mailbox from
    # day one. The 2026-12-15 flat 20 is replaced; inverted with the change named.
    def test_the_flat_cap_is_fifty(self, db_session, test_user):
        """The founder asked for 50 per mailbox from day one; pinned so a later
        edit to the constant is a deliberate decision and not a drive-by."""
        assert svc.WARMUP_DAILY_CAP == 50

    def test_day_29_fully_warmed_uses_daily_limit(self, db_session, test_user):
        acct = self._account_aged(db_session, test_user, 28)
        assert svc.warmup_limit(acct) == 50

    def test_the_last_warmup_day_is_still_capped(self, db_session, test_user):
        """Day 28 is warmup, day 29 is not -- the boundary the ramp used."""
        acct = self._account_aged(db_session, test_user, svc.WARMUP_DAYS - 1)
        assert svc.warmup_limit(acct) == svc.WARMUP_DAILY_CAP

    def test_cap_never_exceeds_daily_limit(self, db_session, test_user):
        acct = self._account_aged(db_session, test_user, 0)
        acct.daily_limit = 3  # lower than the flat warmup cap
        assert svc.warmup_limit(acct) == 3

    def test_pick_account_respects_warmup(self, db_session, test_user):
        from datetime import timedelta, timezone
        acct = _make_smtp_account(db_session, test_user, daily_limit=50)
        acct.created_at = datetime.now(timezone.utc) - timedelta(days=0)
        db_session.flush()
        # One under the flat warmup cap — still pickable
        with patch("app.services.custom_smtp_service.sends_today") as mock_sends:
            mock_sends.return_value = svc.WARMUP_DAILY_CAP - 1
            assert svc.pick_account(db_session, test_user.id) is not None
        # At the cap — skipped, even though daily_limit is 50
        with patch("app.services.custom_smtp_service.sends_today") as mock_sends:
            mock_sends.return_value = svc.WARMUP_DAILY_CAP
            assert svc.pick_account(db_session, test_user.id) is None


# ---------------------------------------------------------------------------
# SmtpChannel unit tests (mocked SMTP)
# ---------------------------------------------------------------------------


class TestSmtpChannelSend:
    def _channel(self, db_session, test_user) -> SmtpChannel:
        acct = _make_smtp_account(db_session, test_user)
        return SmtpChannel(acct)

    def test_send_success_starttls(self, db_session, test_user):
        ch = self._channel(db_session, test_user)
        lead_id = str(uuid.uuid4())
        msg = OutboundMessage(
            lead_id=lead_id,
            to_address="prospect@test.com",
            subject="Hello",
            body="Hi there",
            message_id=str(uuid.uuid4()),
        )
        with patch("smtplib.SMTP") as MockSMTP:
            conn = MagicMock()
            MockSMTP.return_value.__enter__ = lambda s: conn
            MockSMTP.return_value.__exit__ = MagicMock(return_value=False)
            result = ch.send(msg)
        assert result.ok is True

    def test_send_auth_error_is_a_mailbox_fault_not_a_message_failure(self, db_session,
                                                                      test_user):
        # Requirement changed (review of b45a96a, R1, 2026-11-24): bad mailbox
        # credentials used to FAIL the lead's message; now the message stays
        # retryable and the send path deactivates the mailbox instead.
        import smtplib
        ch = self._channel(db_session, test_user)
        lead_id = str(uuid.uuid4())
        msg = OutboundMessage(
            lead_id=lead_id,
            to_address="prospect@test.com",
            subject="Hi",
            body="Body",
            message_id=str(uuid.uuid4()),
        )
        with patch("smtplib.SMTP") as MockSMTP:
            MockSMTP.return_value.__enter__ = MagicMock(
                side_effect=smtplib.SMTPAuthenticationError(535, b"auth failed")
            )
            MockSMTP.return_value.__exit__ = MagicMock(return_value=False)
            result = ch.send(msg)
        assert result.ok is False
        assert result.permanent_failure is False
        assert result.raw == {"mailbox_unusable": True}

    def test_health_check_failure_is_logged_at_warning_not_debug(self, db_session,
                                                                  test_user, caplog):
        # Production runs above debug level, so a debug-only log line about a
        # health_check failure never reaches the log stream: every failure
        # looked identical with nothing to tell a bad host/password from a
        # blocked outbound port (health_check's own response is a fixed
        # string by design). Raised to warning so the real cause is visible.
        import logging
        import smtplib

        ch = self._channel(db_session, test_user)
        with patch("smtplib.SMTP") as MockSMTP, \
                caplog.at_level(logging.WARNING, logger="app.services.smtp_channel"):
            MockSMTP.return_value.__enter__ = MagicMock(
                side_effect=smtplib.SMTPAuthenticationError(535, b"auth failed")
            )
            MockSMTP.return_value.__exit__ = MagicMock(return_value=False)
            assert ch.health_check() is False
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any("health_check failed" in r.message for r in warnings)

    def test_health_check_log_never_carries_the_exception_text(self, db_session,
                                                                test_user, caplog):
        # _log_reason (R-S5): a server's reply can name the mailbox or quote
        # the message, so the log line must carry the exception's TYPE and
        # SMTP code only, never its raw text.
        import logging
        import smtplib

        ch = self._channel(db_session, test_user)
        with patch("smtplib.SMTP") as MockSMTP, \
                caplog.at_level(logging.WARNING, logger="app.services.smtp_channel"):
            MockSMTP.return_value.__enter__ = MagicMock(
                side_effect=smtplib.SMTPAuthenticationError(
                    535, b"secret-server-reply-text")
            )
            MockSMTP.return_value.__exit__ = MagicMock(return_value=False)
            assert ch.health_check() is False
        logged = "\n".join(r.message for r in caplog.records)
        assert "secret-server-reply-text" not in logged
        assert "SMTPAuthenticationError" in logged
        assert "535" in logged

    def test_health_check_calls_starttls_with_context_as_a_keyword(self, db_session,
                                                                    test_user):
        # smtplib.SMTP.starttls's real signature is
        # starttls(self, keyfile=None, certfile=None, context=None) -- context
        # is its THIRD parameter, not its first. health_check() used to call
        # conn.starttls(ctx) positionally, which silently bound ctx to
        # keyfile instead of context and made every Test click fail with a
        # ValueError from deep inside ssl._create_stdlib_context (see the
        # premise test below), for every provider, every time, after the
        # server had already agreed to STARTTLS. send() (above) already uses
        # the keyword form and was never affected. Fixed call must name the
        # keyword explicitly so this can never regress silently again.
        ch = self._channel(db_session, test_user)
        with patch("smtplib.SMTP") as MockSMTP:
            conn = MagicMock()
            MockSMTP.return_value.__enter__ = lambda s: conn
            MockSMTP.return_value.__exit__ = MagicMock(return_value=False)
            assert ch.health_check() is True
        assert conn.starttls.call_args.args == (), (
            "starttls() must not receive the ssl context positionally")
        assert "context" in conn.starttls.call_args.kwargs, (
            "starttls() must receive the ssl context as the context= keyword")

    def test_premise_a_positional_starttls_context_raises_valueerror(self):
        # Pins the exact stdlib mechanism the bug above went through, so a
        # future stdlib change that makes this premise false is caught here
        # rather than only as a mysterious live ValueError again. Calling
        # smtplib.SMTP.starttls(ctx) positionally binds ctx to its `keyfile`
        # parameter; starttls() then falls through to
        # ssl._create_stdlib_context(certfile=None, keyfile=<the ctx>), whose
        # own first check is `if keyfile and not certfile: raise ValueError(
        # "certfile must be specified")` -- an SSLContext instance is truthy,
        # so this always fires. No real connection is needed to show it.
        import ssl
        ctx = ssl.create_default_context()
        with pytest.raises(ValueError, match="certfile must be specified"):
            ssl._create_stdlib_context(certfile=None, keyfile=ctx)


# ---------------------------------------------------------------------------
# API endpoint tests
# ---------------------------------------------------------------------------


class TestSmtpAccountsAPI:
    def test_create_and_list(self, client):
        resp = client.post("/smtp-accounts", json={
            "email_address": "out@test.com",
            "smtp_host": "smtp.test.com",
            "smtp_port": 587,
            "smtp_username": "out@test.com",
            "smtp_password": "password123",
            "use_tls": True,
            "daily_limit": 25,
        })
        assert resp.status_code == 201
        data = resp.json()
        assert data["email_address"] == "out@test.com"
        assert "smtp_password" not in data

        resp2 = client.get("/smtp-accounts")
        assert resp2.status_code == 200
        accounts = resp2.json()
        assert any(a["email_address"] == "out@test.com" for a in accounts)

    def test_delete_account(self, client, db_session, test_user):
        acct = _make_smtp_account(db_session, test_user)
        resp = client.delete(f"/smtp-accounts/{acct.id}")
        assert resp.status_code == 204

    def test_delete_missing_returns_404(self, client):
        resp = client.delete(f"/smtp-accounts/{uuid.uuid4()}")
        assert resp.status_code == 404

    def test_patch_daily_limit(self, client, db_session, test_user):
        acct = _make_smtp_account(db_session, test_user)
        resp = client.patch(f"/smtp-accounts/{acct.id}", json={"daily_limit": 10})
        assert resp.status_code == 200
        assert resp.json()["daily_limit"] == 10

    def test_test_endpoint_calls_health_check(self, client, db_session, test_user):
        acct = _make_smtp_account(db_session, test_user)
        with patch(
            "app.api.smtp_accounts.SmtpChannel.health_check", return_value=True
        ):
            resp = client.post(f"/smtp-accounts/{acct.id}/test")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_test_endpoint_returns_422_on_failure(self, client, db_session, test_user):
        acct = _make_smtp_account(db_session, test_user)
        with patch(
            "app.api.smtp_accounts.SmtpChannel.health_check", return_value=False
        ):
            resp = client.post(f"/smtp-accounts/{acct.id}/test")
        assert resp.status_code == 422


class TestDailyLimitBound:
    """A mailbox's sends per day are bounded at 50 at the API (2026-12-21)."""

    def test_fifty_is_accepted(self):
        from app.api.smtp_accounts import SmtpAccountIn

        body = SmtpAccountIn(email_address="a@example.com", smtp_host="h", smtp_username="u",
                             smtp_password="p", daily_limit=50)
        assert body.daily_limit == 50

    def test_fifty_one_is_refused(self):
        from pydantic import ValidationError
        from app.api.smtp_accounts import SmtpAccountIn

        with pytest.raises(ValidationError):
            SmtpAccountIn(email_address="a@example.com", smtp_host="h", smtp_username="u",
                          smtp_password="p", daily_limit=51)
