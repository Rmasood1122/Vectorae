"""TDD tests for Gmail fallback when SMTP pool is empty or unavailable.

Covers M-70 behavior per MEMORY.md:
- Custom SMTP mailboxes come FIRST
- Gmail is used only when the user has NO active custom SMTP mailbox
- When SMTP pool exists but cannot send (all at cap or not in client's domain pool),
  defer with SenderPoolUnavailable, never fall back to Gmail
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from app.db import models as m
from app.services import custom_smtp_service
from app.workers.outreach_tasks import (
    SenderPoolUnavailable,
    _account_for_strategy,
)
from app.services.send_holds import NoSenderAccount


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_smtp_account(db_session, user, **kwargs) -> m.CustomSmtpAccount:
    """Create a test SMTP account."""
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


def _make_product(db_session, user, **kwargs) -> m.Product:
    """Create a test Product."""
    defaults = dict(
        user_id=user.id,
        name="Test Product",
        description="Test",
        type=m.ProductType.PRODUCT,
    )
    defaults.update(kwargs)
    prod = m.Product(**defaults)
    db_session.add(prod)
    db_session.commit()
    return prod


def _make_strategy(db_session, product, **kwargs) -> m.Strategy:
    """Create a test Strategy."""
    defaults = dict(
        product_id=product.id,
        flow_type=m.FlowType.NO_CLIENTS,
        campaign_state="active",
    )
    defaults.update(kwargs)
    strat = m.Strategy(**defaults)
    db_session.add(strat)
    db_session.commit()
    return strat


def _make_gmail_account(db_session, user, **kwargs) -> m.GmailAccount:
    """Create a test Gmail account."""
    from app.core.crypto import encrypt
    defaults = dict(
        user_id=user.id,
        email_address="user@gmail.com",
        token_ciphertext=encrypt('{"access_token": "test", "refresh_token": "test"}'),
        token_expires_at=datetime.now(timezone.utc),
        scopes="mail.send",
    )
    defaults.update(kwargs)
    gmail = m.GmailAccount(**defaults)
    db_session.add(gmail)
    db_session.commit()
    return gmail


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGmailFallbackWhenSmtpPoolEmpty:
    """When NO custom SMTP mailboxes exist, should return Gmail account."""

    def test_no_smtp_but_gmail_exists(self, db_session, test_user):
        """No SMTP mailboxes → return Gmail account."""
        # Setup: no SMTP accounts, one Gmail account
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)
        gmail = _make_gmail_account(db_session, test_user)

        # Act
        result = _account_for_strategy(db_session, strategy)

        # Assert: returns the Gmail account
        assert result is gmail
        assert isinstance(result, m.GmailAccount)

    def test_no_smtp_and_no_gmail_raises_no_sender(self, db_session, test_user):
        """No SMTP and no Gmail → raise NoSenderAccount."""
        # Setup: no SMTP, no Gmail
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)

        # Act & Assert
        with pytest.raises(NoSenderAccount) as exc_info:
            _account_for_strategy(db_session, strategy)

        assert "no sending account" in str(exc_info.value)

    def test_smtp_pool_empty_returns_gmail(self, db_session, test_user):
        """Empty SMTP pool (explicitly None) → fall back to Gmail."""
        # Setup
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)
        gmail = _make_gmail_account(db_session, test_user)

        # No SMTP accounts exist
        result = _account_for_strategy(db_session, strategy)

        assert result is gmail


class TestSmtpPoolUnavailableDoesNotFallbackToGmail:
    """When SMTP pool exists but cannot send, defer (don't fall back to Gmail)."""

    def test_all_smtp_at_cap_raises_sender_pool_unavailable(
        self, db_session, test_user
    ):
        """All SMTP accounts at daily cap → raise SenderPoolUnavailable."""
        # Setup
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)
        gmail = _make_gmail_account(db_session, test_user)

        # Create SMTP account at cap
        smtp_acct = _make_smtp_account(
            db_session, test_user, daily_limit=1, email_address="smtp1@example.com"
        )

        # Mock pick_account to return None (all at cap)
        with patch(
            "app.services.custom_smtp_service.pick_account",
            return_value=None,
        ):
            # Act & Assert: should raise SenderPoolUnavailable, not return Gmail
            with pytest.raises(SenderPoolUnavailable):
                _account_for_strategy(db_session, strategy)

    def test_smtp_not_in_client_domain_pool_raises_sender_pool_unavailable(
        self, db_session, test_user
    ):
        """SMTP exists but not in client's domain pool → raise SenderPoolUnavailable."""
        # Setup
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)
        gmail = _make_gmail_account(db_session, test_user)

        # Create SMTP account not in client's domain pool
        smtp_acct = _make_smtp_account(
            db_session, test_user, email_address="smtp1@wrongdomain.com"
        )

        # Mock pick_account to return None (not in domain pool)
        with patch(
            "app.services.custom_smtp_service.pick_account",
            return_value=None,
        ):
            # Act & Assert: should raise SenderPoolUnavailable, not return Gmail
            with pytest.raises(SenderPoolUnavailable):
                _account_for_strategy(db_session, strategy)

    def test_smtp_pool_unavailable_message_includes_reason(
        self, db_session, test_user
    ):
        """SenderPoolUnavailable message explains why pool is unavailable."""
        # Setup
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)

        # Create SMTP account but make pick_account return None
        _make_smtp_account(db_session, test_user)

        with patch(
            "app.services.custom_smtp_service.pick_account",
            return_value=None,
        ):
            with pytest.raises(SenderPoolUnavailable) as exc_info:
                _account_for_strategy(db_session, strategy)

            # Message should explain the reason
            msg = str(exc_info.value)
            assert (
                "every custom SMTP mailbox is at its daily cap" in msg
                or "no custom SMTP mailbox is in the client's sending-domain pool" in msg
            )


class TestSmtpAccountSelectedWhenAvailable:
    """When SMTP account is available, it is selected (not Gmail)."""

    def test_available_smtp_returned_over_gmail(self, db_session, test_user):
        """When SMTP is available and Gmail exists, return SMTP."""
        # Setup
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)
        gmail = _make_gmail_account(db_session, test_user)
        smtp = _make_smtp_account(db_session, test_user)

        # Mock pick_account to return the SMTP account
        with patch(
            "app.services.custom_smtp_service.pick_account",
            return_value=smtp,
        ):
            result = _account_for_strategy(db_session, strategy)

        assert result is smtp
        assert isinstance(result, m.CustomSmtpAccount)

    def test_smtp_is_selected_when_multiple_available(self, db_session, test_user):
        """When multiple SMTP accounts exist, the available one is selected."""
        # Setup
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)
        gmail = _make_gmail_account(db_session, test_user)

        # Create multiple SMTP accounts
        smtp1 = _make_smtp_account(
            db_session, test_user, email_address="smtp1@example.com"
        )
        smtp2 = _make_smtp_account(
            db_session, test_user, email_address="smtp2@example.com"
        )

        # Mock pick_account to return smtp2 (the best ranked one)
        with patch(
            "app.services.custom_smtp_service.pick_account",
            return_value=smtp2,
        ):
            result = _account_for_strategy(db_session, strategy)

        assert result is smtp2


class TestTenantIsolation:
    """Verify R-C4 tenant isolation is maintained."""

    def test_does_not_return_another_users_gmail_account(
        self, db_session, test_user
    ):
        """Should not return Gmail account from a different user."""
        # Setup: create another user with Gmail
        other_user = m.User(email="other@example.com", password_hash="hash")
        db_session.add(other_user)
        db_session.commit()

        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)

        # Create Gmail for OTHER user
        _make_gmail_account(db_session, other_user, email_address="other@gmail.com")

        # Act & Assert: should raise NoSenderAccount (not return other's Gmail)
        with pytest.raises(NoSenderAccount):
            _account_for_strategy(db_session, strategy)

    def test_does_not_return_another_users_smtp_account(
        self, db_session, test_user
    ):
        """Should not use SMTP account from a different user."""
        # Setup: create another user with SMTP
        other_user = m.User(email="other@example.com", password_hash="hash")
        db_session.add(other_user)
        db_session.commit()

        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)

        # Create SMTP for OTHER user
        _make_smtp_account(db_session, other_user, email_address="other@smtp.com")

        # Act & Assert: should raise NoSenderAccount (not use other's SMTP)
        with pytest.raises(NoSenderAccount):
            _account_for_strategy(db_session, strategy)


class TestAccountSelectionWithClientWorkspaceFilter:
    """Test that client workspace domain filtering is applied."""

    def test_domain_allowed_check_called_on_smtp_accounts(
        self, db_session, test_user
    ):
        """Verify domain_allowed filter is applied to SMTP accounts."""
        # Setup
        product = _make_product(db_session, test_user)
        strategy = _make_strategy(db_session, product)

        smtp = _make_smtp_account(db_session, test_user)

        # Mock domain_allowed to return None (allowed) for this account
        with patch(
            "app.services.client_workspaces.domain_allowed",
            return_value=None,
        ) as mock_domain_check:
            with patch(
                "app.services.custom_smtp_service.pick_account",
                return_value=smtp,
            ):
                result = _account_for_strategy(db_session, strategy)

            # Verify domain_allowed was called
            assert mock_domain_check.called

        assert result is smtp
