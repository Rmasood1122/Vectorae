"""Billing holds (docs/features/billing-hold.md).

An administrator stops charging ONE account while it keeps working. The two
guarantees this file exists to pin:

  1. A hold NEVER touches `users.is_suspended`. Suspension blocks sign-in
     (app/api/deps.py require_admin), so a hold that suspended would be the
     opposite of "keep the account working".
  2. A hold never silently claims the money stopped. Stripe is the source of
     truth for charging, so when `pause_collection` fails the row says the
     card is still live rather than reading as paused.

Offline, synthetic accounts on example.com (R-S5, R-G6).
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import os
import uuid

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from app.db import models as m
from app.integrations import stripe_billing
from app.services import billing, billing_hold

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION = "0142_billing_hold.py"
TABLE = "billing_holds"
PLACED = "admin.billing_hold_placed"
RELEASED = "admin.billing_hold_released"


# --------------------------------------------------------------------------
# The migration and the model
# --------------------------------------------------------------------------

def _load():
    spec = importlib.util.spec_from_file_location(
        MIGRATION[:-3], os.path.join(ROOT, "alembic", "versions", MIGRATION))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, direction: str) -> None:
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(_load(), direction)()


@pytest.fixture()
def scratch(tmp_path):
    """`users` as it stands before this migration, with one account in it."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    meta = sa.MetaData()
    users = sa.Table("users", meta, sa.Column("id", sa.Uuid(), primary_key=True),
                     sa.Column("email", sa.String(255)))
    meta.create_all(engine)
    with engine.begin() as connection:
        connection.execute(users.insert().values(id=uuid.uuid4(), email="old@example.com"))
    yield engine
    engine.dispose()


def test_upgrade_creates_the_table_and_downgrade_removes_exactly_it(scratch):
    before = set(sa.inspect(scratch).get_table_names())
    _run(scratch, "upgrade")
    assert TABLE in sa.inspect(scratch).get_table_names()

    _run(scratch, "downgrade")
    assert set(sa.inspect(scratch).get_table_names()) == before


def test_only_one_live_hold_per_account_is_allowed_by_the_database(scratch):
    """The partial index is the real guard -- the service's check is a race."""
    _run(scratch, "upgrade")
    with scratch.connect() as connection:
        account = connection.execute(sa.text("SELECT id FROM users")).scalar_one()
    rows = [
        {"id": str(uuid.uuid4()), "user_id": str(account), "reason": "one",
         "access_until": "2027-01-01 00:00:00", "released_at": None},
        {"id": str(uuid.uuid4()), "user_id": str(account), "reason": "two",
         "access_until": "2027-01-01 00:00:00", "released_at": None},
    ]
    insert = sa.text(
        "INSERT INTO billing_holds (id, user_id, reason, access_until, released_at, "
        "on_expiry, stripe_paused) VALUES (:id, :user_id, :reason, :access_until, "
        ":released_at, 'notify', 0)")
    with scratch.begin() as connection:
        connection.execute(insert, rows[0])
    with pytest.raises(sa.exc.IntegrityError):
        with scratch.begin() as connection:
            connection.execute(insert, rows[1])

    # A RELEASED hold does not occupy the slot, so an account can be held again.
    with scratch.begin() as connection:
        connection.execute(sa.text(
            "UPDATE billing_holds SET released_at = '2026-12-21 00:00:00'"))
        connection.execute(insert, rows[1])


def test_one_linear_head(self_check=None):
    """R-C5 / M-67 / M-68, through alembic's own script directory (M-25)."""
    module = _load()
    assert module.revision == "0142_billing_hold"
    assert module.down_revision == "0141_message_avoid_sender"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    assert len(script.get_heads()) == 1
    for revision in script.walk_revisions():
        parents = (revision.down_revision if isinstance(revision.down_revision, tuple)
                   else (revision.down_revision,))
        assert len(parents) == 1, f"{revision.revision} is a merge revision"


# --------------------------------------------------------------------------
# Placing a hold
# --------------------------------------------------------------------------

def _account(db, email="held@example.com", plan=m.PlanTier.GROWTH):
    user = m.User(email=email, plan=plan)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _admin(db):
    user = m.User(email="admin@example.com", is_admin=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_a_hold_does_not_suspend_the_account(db_session):
    """Guarantee 1. The customer keeps working; only the charging stops."""
    user, admin = _account(db_session), _admin(db_session)

    result = billing_hold.place(db_session, user.id, admin, reason="founder asked")

    db_session.refresh(user)
    assert user.is_suspended is False
    assert user.suspended_at is None
    assert result["status"] == "held"
    assert billing_hold.is_on_hold(db_session, user.id) is True


def test_the_default_window_is_thirty_days(db_session):
    user, admin = _account(db_session), _admin(db_session)
    now = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)

    billing_hold.place(db_session, user.id, admin, reason="r", now=now)

    hold = billing_hold.active_hold(db_session, user.id)
    # SQLite hands datetimes back naive; compare in UTC (M-69's shape).
    assert billing_hold._aware(hold.access_until) == (
        now + dt.timedelta(days=billing_hold.DEFAULT_HOLD_DAYS))
    assert billing_hold.DEFAULT_HOLD_DAYS == 30


def test_a_second_hold_on_the_same_account_is_refused(db_session):
    user, admin = _account(db_session), _admin(db_session)
    billing_hold.place(db_session, user.id, admin, reason="first")

    with pytest.raises(billing_hold.AlreadyHeld):
        billing_hold.place(db_session, user.id, admin, reason="second")


def test_an_unknown_account_is_refused_and_a_malformed_id_is_not_a_crash(db_session):
    admin = _admin(db_session)
    with pytest.raises(billing_hold.UnknownAccount):
        billing_hold.place(db_session, uuid.uuid4(), admin, reason="r")
    with pytest.raises(billing_hold.UnknownAccount):
        billing_hold.place(db_session, "not-a-uuid", admin, reason="r")


def test_on_expiry_only_accepts_the_two_actions_that_exist(db_session):
    user, admin = _account(db_session), _admin(db_session)
    with pytest.raises(billing_hold.InvalidExpiryAction):
        billing_hold.place(db_session, user.id, admin, reason="r", on_expiry="delete")


def test_a_reason_is_required(db_session):
    user, admin = _account(db_session), _admin(db_session)
    with pytest.raises(billing_hold.ReasonRequired):
        billing_hold.place(db_session, user.id, admin, reason="   ")


# --------------------------------------------------------------------------
# Stripe: the money actually stopping, or honestly reported as still running
# --------------------------------------------------------------------------

def _subscription(db, user, **kw):
    sub = m.BillingSubscription(
        user_id=user.id, billing_model="monthly", tier="growth", status="active",
        stripe_customer_id="cus_x", **kw)
    db.add(sub)
    db.commit()
    return sub


def test_placing_a_hold_pauses_collection_in_stripe(db_session, monkeypatch):
    user, admin = _account(db_session), _admin(db_session)
    _subscription(db_session, user, stripe_subscription_id="sub_x")
    calls = []
    monkeypatch.setattr(stripe_billing, "pause_collection",
                        lambda sid: calls.append(sid) or {"id": sid})

    billing_hold.place(db_session, user.id, admin, reason="r")

    assert calls == ["sub_x"]
    assert billing_hold.active_hold(db_session, user.id).stripe_paused is True


def test_a_failed_stripe_pause_is_recorded_and_never_reads_as_paused(db_session, monkeypatch):
    """Guarantee 2. The hold still exists -- access is already free -- but the
    row must say the card is live, or an operator thinks the money stopped."""
    user, admin = _account(db_session), _admin(db_session)
    _subscription(db_session, user, stripe_subscription_id="sub_x")

    def boom(_sid):
        raise stripe_billing.StripeError("card network down")

    monkeypatch.setattr(stripe_billing, "pause_collection", boom)

    result = billing_hold.place(db_session, user.id, admin, reason="r")

    hold = billing_hold.active_hold(db_session, user.id)
    assert hold.stripe_paused is False
    assert "card network down" in (hold.stripe_error or "")
    assert result["stripe_paused"] is False
    assert result["still_charging"] is True


def test_an_account_with_no_stripe_subscription_is_held_without_a_stripe_call(
        db_session, monkeypatch):
    user, admin = _account(db_session), _admin(db_session)
    monkeypatch.setattr(stripe_billing, "pause_collection",
                        lambda _sid: pytest.fail("Stripe must not be called"))

    result = billing_hold.place(db_session, user.id, admin, reason="r")

    assert result["stripe_paused"] is False
    # Nothing was being collected, so nothing is still being charged.
    assert result["still_charging"] is False


# --------------------------------------------------------------------------
# Pay-per-meeting: our own charging path
# --------------------------------------------------------------------------

def _meeting(db, user, now):
    meeting = m.BillableMeeting(
        user_id=user.id, dedupe_key=str(uuid.uuid4()), source="booking",
        amount_cents=10900, currency="usd", status="pending",
        occurred_at=now - dt.timedelta(days=3),
        charge_after=now - dt.timedelta(hours=1))
    db.add(meeting)
    db.commit()
    return meeting


def test_a_held_account_is_not_charged_for_a_due_meeting(db_session):
    user, admin = _account(db_session), _admin(db_session)
    now = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
    meeting = _meeting(db_session, user, now)
    billing_hold.place(db_session, user.id, admin, reason="r", now=now)

    counts = billing.charge_due_meetings(db_session, now=now)

    db_session.refresh(meeting)
    assert counts.get("held_by_admin") == 1
    # pending, NOT waived: the money is deferred, not forgiven. Waiving would
    # lose it for good, because `charge_due_meetings` never revisits a
    # terminal row.
    assert meeting.status == "pending"
    assert meeting.charged_at is None


def test_releasing_the_hold_lets_the_deferred_meeting_charge(db_session, monkeypatch):
    user, admin = _account(db_session), _admin(db_session)
    now = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
    meeting = _meeting(db_session, user, now)
    billing_hold.place(db_session, user.id, admin, reason="r", now=now)
    billing.charge_due_meetings(db_session, now=now)

    billing_hold.release(db_session, user.id, admin, reason="paid up")
    monkeypatch.setattr(billing, "_charge_one", lambda *_a, **_k: "charged")
    counts = billing.charge_due_meetings(db_session, now=now)

    db_session.refresh(meeting)
    assert counts.get("charged") == 1


# --------------------------------------------------------------------------
# Releasing
# --------------------------------------------------------------------------

def test_releasing_resumes_collection_and_clears_the_hold(db_session, monkeypatch):
    user, admin = _account(db_session), _admin(db_session)
    _subscription(db_session, user, stripe_subscription_id="sub_x")
    monkeypatch.setattr(stripe_billing, "pause_collection", lambda sid: {"id": sid})
    resumed = []
    monkeypatch.setattr(stripe_billing, "resume_collection",
                        lambda sid: resumed.append(sid) or {"id": sid})
    billing_hold.place(db_session, user.id, admin, reason="r")

    result = billing_hold.release(db_session, user.id, admin, reason="paid up")

    assert resumed == ["sub_x"]
    assert result["status"] == "released"
    assert billing_hold.active_hold(db_session, user.id) is None
    assert billing_hold.is_on_hold(db_session, user.id) is False


def test_releasing_an_account_that_is_not_held_is_refused(db_session):
    user, admin = _account(db_session), _admin(db_session)
    with pytest.raises(billing_hold.NoHold):
        billing_hold.release(db_session, user.id, admin, reason="r")


def test_the_released_hold_is_kept_as_a_money_record(db_session):
    user, admin = _account(db_session), _admin(db_session)
    billing_hold.place(db_session, user.id, admin, reason="founder asked")
    billing_hold.release(db_session, user.id, admin, reason="paid up")

    rows = db_session.execute(
        sa.select(m.BillingHold).where(m.BillingHold.user_id == user.id)).scalars().all()
    assert len(rows) == 1
    assert rows[0].reason == "founder asked"
    assert rows[0].release_reason == "paid up"
    assert rows[0].released_by_user_id == admin.id


def test_an_account_can_be_held_again_after_a_release(db_session):
    user, admin = _account(db_session), _admin(db_session)
    billing_hold.place(db_session, user.id, admin, reason="first")
    billing_hold.release(db_session, user.id, admin, reason="done")

    billing_hold.place(db_session, user.id, admin, reason="second")

    assert billing_hold.active_hold(db_session, user.id).reason == "second"


# --------------------------------------------------------------------------
# Expiry: the end of the month of free access
# --------------------------------------------------------------------------

def test_a_hold_stops_applying_once_its_window_has_passed(db_session):
    user, admin = _account(db_session), _admin(db_session)
    now = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
    billing_hold.place(db_session, user.id, admin, reason="r", now=now)

    later = now + dt.timedelta(days=31)
    assert billing_hold.is_on_hold(db_session, user.id, now=now) is True
    assert billing_hold.is_on_hold(db_session, user.id, now=later) is False


def test_expiry_notifies_by_default_and_leaves_the_account_alone(db_session):
    user, admin = _account(db_session), _admin(db_session)
    now = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
    billing_hold.place(db_session, user.id, admin, reason="r", now=now)

    counts = billing_hold.expire_due(db_session, now=now + dt.timedelta(days=31))

    db_session.refresh(user)
    assert counts["expired"] == 1
    assert counts["suspended"] == 0
    assert user.is_suspended is False
    assert billing_hold.active_hold(db_session, user.id).expired_at is not None


def test_expiry_suspends_only_when_the_administrator_chose_that(db_session):
    user, admin = _account(db_session), _admin(db_session)
    now = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
    billing_hold.place(db_session, user.id, admin, reason="r", now=now,
                       on_expiry="suspend")

    counts = billing_hold.expire_due(db_session, now=now + dt.timedelta(days=31))

    db_session.refresh(user)
    assert counts["suspended"] == 1
    assert user.is_suspended is True


def test_a_live_hold_is_not_expired_early(db_session):
    user, admin = _account(db_session), _admin(db_session)
    now = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
    billing_hold.place(db_session, user.id, admin, reason="r", now=now)

    counts = billing_hold.expire_due(db_session, now=now + dt.timedelta(days=29))

    assert counts["expired"] == 0
    assert billing_hold.active_hold(db_session, user.id).expired_at is None


def test_expiry_runs_once_per_hold(db_session):
    user, admin = _account(db_session), _admin(db_session)
    now = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
    billing_hold.place(db_session, user.id, admin, reason="r", now=now)
    later = now + dt.timedelta(days=31)

    assert billing_hold.expire_due(db_session, now=later)["expired"] == 1
    assert billing_hold.expire_due(db_session, now=later)["expired"] == 0


# --------------------------------------------------------------------------
# The admin routes (R-C7, M-80: a route shipped with no test of its own is
# incomplete whatever the code looks like)
# --------------------------------------------------------------------------

class TestRoutes:
    """Admin-only. Refusals are a plain sentence with the status carrying the
    distinction, because ERRORS.md is at its line budget -- see the spec."""

    @staticmethod
    def _admin_user(db):
        user = m.User(email="route-admin@example.com", is_admin=True,
                      email_verified=True)
        db.add(user)
        db.commit()
        return user

    @staticmethod
    def _customer(db, email="route-customer@example.com"):
        user = m.User(email=email, password_hash="x", plan=m.PlanTier.GROWTH)
        db.add(user)
        db.commit()
        return user

    def test_place_then_read_then_release(self, client, db_session):
        from tests.conftest import auth_headers

        admin, customer = self._admin_user(db_session), self._customer(db_session)
        head = auth_headers(admin)

        placed = client.post(f"/admin/users/{customer.id}/billing-hold",
                             json={"reason": "founder asked", "days": 30},
                             headers=head)
        assert placed.status_code == 200, placed.text
        assert placed.json()["status"] == "held"
        assert placed.json()["still_charging"] is False

        read = client.get(f"/admin/users/{customer.id}/billing-hold", headers=head)
        assert read.status_code == 200, read.text
        assert read.json()["on_hold"] is True
        assert read.json()["charging_stopped"] is True
        assert read.json()["reason"] == "founder asked"
        assert read.json()["on_expiry"] == "notify"

        # The account is still usable -- that is the whole point.
        db_session.refresh(customer)
        assert customer.is_suspended is False

        released = client.request("DELETE", f"/admin/users/{customer.id}/billing-hold",
                                  json={"reason": "paid up"}, headers=head)
        assert released.status_code == 200, released.text
        assert released.json()["status"] == "released"
        assert client.get(f"/admin/users/{customer.id}/billing-hold",
                          headers=head).json()["on_hold"] is False

    def test_a_second_hold_is_409_and_an_unheld_release_is_404(self, client, db_session):
        from tests.conftest import auth_headers

        admin, customer = self._admin_user(db_session), self._customer(db_session)
        head = auth_headers(admin)
        body = {"reason": "r"}

        assert client.request("DELETE", f"/admin/users/{customer.id}/billing-hold",
                              json=body, headers=head).status_code == 404
        assert client.post(f"/admin/users/{customer.id}/billing-hold",
                           json=body, headers=head).status_code == 200
        again = client.post(f"/admin/users/{customer.id}/billing-hold",
                            json=body, headers=head)
        assert again.status_code == 409, again.text

    def test_a_bad_body_is_refused_before_anything_is_written(self, client, db_session):
        from tests.conftest import auth_headers

        admin, customer = self._admin_user(db_session), self._customer(db_session)
        head = auth_headers(admin)

        for body in ({"reason": ""}, {"reason": "r", "days": 0},
                     {"reason": "r", "days": 9999},
                     {"reason": "r", "on_expiry": "delete"},
                     {"reason": "r", "nonsense": 1}):
            r = client.post(f"/admin/users/{customer.id}/billing-hold",
                            json=body, headers=head)
            assert r.status_code == 422, (body, r.status_code, r.text)
        assert billing_hold.active_hold(db_session, customer.id) is None

    def test_an_unknown_account_is_404_on_every_route(self, client, db_session):
        from tests.conftest import auth_headers

        head = auth_headers(self._admin_user(db_session))
        missing = uuid.uuid4()
        assert client.post(f"/admin/users/{missing}/billing-hold",
                           json={"reason": "r"}, headers=head).status_code == 404
        assert client.get(f"/admin/users/{missing}/billing-hold",
                          headers=head).status_code == 404

    def test_a_non_admin_cannot_reach_any_of_them(self, client, db_session, test_user):
        from tests.conftest import auth_headers

        customer = self._customer(db_session, "other@example.com")
        head = auth_headers(test_user)
        assert client.post(f"/admin/users/{customer.id}/billing-hold",
                           json={"reason": "r"}, headers=head).status_code == 403
        assert client.get(f"/admin/users/{customer.id}/billing-hold",
                          headers=head).status_code == 403
        assert client.request("DELETE", f"/admin/users/{customer.id}/billing-hold",
                              json={"reason": "r"},
                              headers=head).status_code == 403


# --------------------------------------------------------------------------
# Admin > Users carries the hold on the row (docs/features/billing-hold.md)
# --------------------------------------------------------------------------

class TestUsersListCarriesTheHold:
    """The Billing column reads `billing_hold` off each row, so the list must
    supply it -- and must not fan out a query per row (M-97's neighbourhood)."""

    def test_the_row_carries_the_live_hold_and_none_when_there_is_not_one(
            self, client, db_session):
        from tests.conftest import auth_headers

        admin = m.User(email="list-admin@example.com", is_admin=True,
                       email_verified=True)
        held = m.User(email="held-row@example.com", password_hash="x",
                      plan=m.PlanTier.GROWTH)
        free = m.User(email="free-row@example.com", password_hash="x",
                      plan=m.PlanTier.GROWTH)
        db_session.add_all([admin, held, free])
        db_session.commit()
        billing_hold.place(db_session, held.id, admin, reason="founder asked")

        rows = client.get("/admin/users", headers=auth_headers(admin)).json()
        by_email = {r["email"]: r for r in rows}

        hold = by_email["held-row@example.com"]["billing_hold"]
        assert hold is not None
        assert hold["reason"] == "founder asked"
        assert hold["charging_stopped"] is True
        assert hold["still_charging"] is False
        assert by_email["free-row@example.com"]["billing_hold"] is None

    def test_a_released_hold_leaves_the_row_clear(self, client, db_session):
        from tests.conftest import auth_headers

        admin = m.User(email="list-admin2@example.com", is_admin=True,
                       email_verified=True)
        user = m.User(email="was-held@example.com", password_hash="x")
        db_session.add_all([admin, user])
        db_session.commit()
        billing_hold.place(db_session, user.id, admin, reason="r")
        billing_hold.release(db_session, user.id, admin, reason="paid up")

        rows = client.get("/admin/users", headers=auth_headers(admin)).json()
        row = next(r for r in rows if r["email"] == "was-held@example.com")
        assert row["billing_hold"] is None

    def test_live_for_is_one_query_for_the_whole_page(self, db_session):
        """Not a query per row: the column would be an N+1 on every page load."""
        admin = m.User(email="list-admin3@example.com", is_admin=True)
        db_session.add(admin)
        db_session.commit()
        users = []
        for i in range(5):
            u = m.User(email=f"page{i}@example.com", password_hash="x")
            db_session.add(u)
            db_session.commit()
            billing_hold.place(db_session, u.id, admin, reason=f"r{i}")
            users.append(u)

        seen: list[str] = []
        from sqlalchemy import event
        engine = db_session.get_bind()

        def record(_conn, _cur, statement, *_a):
            if "billing_holds" in statement.lower() and statement.strip().lower().startswith(
                    "select"):
                seen.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            out = billing_hold.live_for(db_session, [u.id for u in users])
        finally:
            event.remove(engine, "before_cursor_execute", record)

        assert len(out) == 5
        assert len(seen) == 1, f"expected one SELECT on billing_holds, got {len(seen)}"
