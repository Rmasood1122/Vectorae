"""Account settings API tests (GET/PATCH /account/settings).

Tests for user timezone and postal address management endpoints.
Migration 0121 adds these fields to the User model.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import models as m
from app.db.base import get_db
from app.main import app
from tests.conftest import auth_headers


@pytest.fixture
def client(db_session):
    """FastAPI test client with database override."""
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


def _make_user(db, email, **kwargs):
    """Helper to create a user with default email_verified=True."""
    defaults = {"email_verified": True}
    defaults.update(kwargs)
    user = m.User(email=email, **defaults)
    db.add(user)
    db.commit()
    return user


class TestGetAccountSettings:
    """GET /account/settings — read user's timezone and address fields."""

    def test_get_settings_authenticated(self, client: TestClient, db_session):
        """Authenticated user can read their own settings."""
        user = _make_user(
            db_session,
            email="alice@example.com",
            full_name="Alice Smith",
            timezone="America/New_York",
            address_line1="123 Main St",
            address_line2="Suite 200",
            address_city="New York",
            address_region="NY",
            address_postal_code="10001",
            address_country="US",
        )

        response = client.get(
            "/account/settings",
            headers=auth_headers(user),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "alice@example.com"
        assert data["full_name"] == "Alice Smith"
        assert data["timezone"] == "America/New_York"
        assert data["address_line1"] == "123 Main St"
        assert data["address_line2"] == "Suite 200"
        assert data["address_city"] == "New York"
        assert data["address_region"] == "NY"
        assert data["address_postal_code"] == "10001"
        assert data["address_country"] == "US"

    def test_get_settings_no_auth(self, client: TestClient):
        """Unauthenticated request returns 401."""
        response = client.get("/account/settings")
        assert response.status_code == 401

    def test_get_settings_with_null_fields(self, client: TestClient, db_session):
        """User with no timezone/address fields returns nulls."""
        user = _make_user(db_session, email="bob@example.com", full_name="Bob")

        response = client.get(
            "/account/settings",
            headers=auth_headers(user),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["email"] == "bob@example.com"
        assert data["full_name"] == "Bob"
        assert data["timezone"] is None
        assert data["address_line1"] is None
        assert data["address_line2"] is None
        assert data["address_city"] is None
        assert data["address_region"] is None
        assert data["address_postal_code"] is None
        assert data["address_country"] is None


class TestPatchAccountSettings:
    """PATCH /account/settings — update user's timezone and address fields."""

    def test_patch_timezone_only(self, client: TestClient, db_session):
        """Update only timezone field."""
        user = _make_user(db_session, email="alice@example.com")

        response = client.patch(
            "/account/settings",
            json={"timezone": "Europe/London"},
            headers=auth_headers(user),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["timezone"] == "Europe/London"

        # Verify persisted to DB
        db_session.refresh(user)
        assert user.timezone == "Europe/London"

    def test_patch_address_fields(self, client: TestClient, db_session):
        """Update address fields."""
        user = _make_user(db_session, email="alice@example.com")

        response = client.patch(
            "/account/settings",
            json={
                "address_line1": "456 Oak Ave",
                "address_city": "Portland",
                "address_region": "OR",
                "address_postal_code": "97201",
                "address_country": "US",
            },
            headers=auth_headers(user),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["address_line1"] == "456 Oak Ave"
        assert data["address_city"] == "Portland"
        assert data["address_region"] == "OR"
        assert data["address_postal_code"] == "97201"
        assert data["address_country"] == "US"

        # Verify persisted to DB
        db_session.refresh(user)
        assert user.address_line1 == "456 Oak Ave"
        assert user.address_city == "Portland"

    def test_patch_multiple_fields(self, client: TestClient, db_session):
        """Update multiple fields at once."""
        user = _make_user(db_session, email="alice@example.com")

        response = client.patch(
            "/account/settings",
            json={
                "full_name": "Alice Wonder",
                "timezone": "Asia/Tokyo",
                "address_line1": "789 Pine St",
                "address_city": "Tokyo",
                "address_country": "JP",
            },
            headers=auth_headers(user),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["full_name"] == "Alice Wonder"
        assert data["timezone"] == "Asia/Tokyo"
        assert data["address_line1"] == "789 Pine St"
        assert data["address_city"] == "Tokyo"
        assert data["address_country"] == "JP"

    def test_patch_null_values(self, client: TestClient, db_session):
        """Clear fields by passing null."""
        user = _make_user(
            db_session,
            email="alice@example.com",
            timezone="America/New_York",
            address_city="New York",
        )

        response = client.patch(
            "/account/settings",
            json={
                "timezone": None,
                "address_city": None,
            },
            headers=auth_headers(user),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["timezone"] is None
        assert data["address_city"] is None

        # Verify persisted
        db_session.refresh(user)
        assert user.timezone is None
        assert user.address_city is None

    def test_patch_empty_string_treated_as_none(self, client: TestClient, db_session):
        """Empty strings are converted to None."""
        user = _make_user(db_session, email="alice@example.com", timezone="America/New_York")

        response = client.patch(
            "/account/settings",
            json={"timezone": ""},
            headers=auth_headers(user),
        )

        assert response.status_code == 200
        data = response.json()
        assert data["timezone"] is None

    def test_patch_invalid_timezone(self, client: TestClient, db_session):
        """Invalid IANA timezone name returns 422."""
        user = _make_user(db_session, email="alice@example.com")

        response = client.patch(
            "/account/settings",
            json={"timezone": "InvalidTimezone/NotReal"},
            headers=auth_headers(user),
        )

        assert response.status_code == 422
        data = response.json()
        assert "detail" in data

    def test_patch_whitespace_only_timezone(self, client: TestClient, db_session):
        """Whitespace-only timezone returns 422."""
        user = _make_user(db_session, email="alice@example.com")

        response = client.patch(
            "/account/settings",
            json={"timezone": "   "},
            headers=auth_headers(user),
        )

        assert response.status_code == 422
        data = response.json()
        assert "detail" in data

    def test_patch_no_auth(self, client: TestClient):
        """Unauthenticated request returns 401."""
        response = client.patch(
            "/account/settings",
            json={"timezone": "America/New_York"},
        )
        assert response.status_code == 401

    def test_patch_cannot_modify_other_user(self, client: TestClient, db_session):
        """User cannot modify another user's settings (R-C4)."""
        alice = _make_user(db_session, email="alice@example.com")
        bob = _make_user(db_session, email="bob@example.com", timezone="America/Denver")

        # Alice signs in and updates her settings
        response = client.patch(
            "/account/settings",
            json={"timezone": "Europe/Paris"},
            headers=auth_headers(alice),
        )

        assert response.status_code == 200

        # Verify only Alice was updated
        db_session.refresh(alice)
        db_session.refresh(bob)
        assert alice.timezone == "Europe/Paris"
        assert bob.timezone == "America/Denver"  # Unchanged

    def test_patch_field_length_limits(self, client: TestClient, db_session):
        """Fields respect their max_length constraints."""
        user = _make_user(db_session, email="alice@example.com")

        # timezone is String(64), so 65 chars should fail
        long_tz = "A" * 65

        response = client.patch(
            "/account/settings",
            json={"timezone": long_tz},
            headers=auth_headers(user),
        )

        assert response.status_code == 422

    def test_patch_idempotent(self, client: TestClient, db_session):
        """Same patch called twice returns same result."""
        user = _make_user(db_session, email="alice@example.com")

        payload = {
            "timezone": "America/Chicago",
            "address_city": "Chicago",
        }

        response1 = client.patch(
            "/account/settings",
            json=payload,
            headers=auth_headers(user),
        )
        response2 = client.patch(
            "/account/settings",
            json=payload,
            headers=auth_headers(user),
        )

        assert response1.status_code == 200
        assert response2.status_code == 200
        assert response1.json() == response2.json()
