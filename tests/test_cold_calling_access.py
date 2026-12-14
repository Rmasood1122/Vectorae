"""Cold-calling access (docs/features/cold-calling-access.md).

The founder's rule of 2026-12-14: Scale accounts have the phone channel, and
an administrator may allow it for a NAMED Growth account; nobody else gets it.
This is an entitlement only: it never switches calling on and never touches
the consent rule, and both defaults are pinned here so a later edit says so.

Offline, synthetic accounts on example.com (R-S5, R-G6).
"""
from __future__ import annotations

import importlib.util
import os
import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import select

from app.core import plans
from app.db import models as m
from app.services import api_keys, system_settings
from tests.conftest import auth_headers

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION = "0136_user_cold_calling_allowed.py"
COLUMN = "cold_calling_allowed"
ALLOWED = "admin.cold_calling_allowed"
REVOKED = "admin.cold_calling_revoked"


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


def _columns(engine) -> dict:
    return {c["name"]: c for c in sa.inspect(engine).get_columns("users")}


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


def test_upgrade_adds_a_not_null_column_that_is_false_for_every_existing_account(scratch):
    _run(scratch, "upgrade")

    column = _columns(scratch)[COLUMN]
    assert column["nullable"] is False
    assert isinstance(column["type"], sa.Boolean)
    with scratch.connect() as connection:
        assert connection.execute(sa.text(
            f"SELECT {COLUMN} FROM users")).scalars().all() == [0]


def test_downgrade_removes_exactly_what_upgrade_added(scratch):
    before = set(_columns(scratch))
    _run(scratch, "upgrade")
    _run(scratch, "downgrade")
    assert set(_columns(scratch)) == before
    _run(scratch, "upgrade")
    assert COLUMN in _columns(scratch)


def test_the_model_declares_the_same_column():
    column = m.User.__table__.c[COLUMN]
    assert column.nullable is False
    assert isinstance(column.type, sa.Boolean)
    assert column.server_default is not None
    assert str(column.server_default.arg) == "false"


def test_a_new_account_is_not_allowed(db_session):
    user = m.User(email="new@example.com", plan=m.PlanTier.GROWTH)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    assert user.cold_calling_allowed is False


def test_one_linear_head_and_the_activation_script_names_it():
    """R-C5 / M-67 / M-68, through alembic's own script directory (M-25)."""
    from scripts import activate_with_keys as act

    module = _load()
    assert module.revision == "0136_user_cold_calling_allowed"
    assert module.down_revision == "0135_run_pipeline_v2_wiring"
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    script = ScriptDirectory.from_config(config)
    assert len(script.get_heads()) == 1
    assert script.get_heads() == [act.TARGET_REVISION]
    for revision in script.walk_revisions():
        parents = (revision.down_revision if isinstance(revision.down_revision, tuple)
                   else (revision.down_revision,))
        assert len(parents) == 1, f"{revision.revision} is a merge revision"
    children = [r.revision for r in script.walk_revisions()
                if r.down_revision == module.down_revision]
    assert children == [module.revision]


# --------------------------------------------------------------------------
# The rule: plans.check_channel
# --------------------------------------------------------------------------

def _account(plan: str, allowed):
    return SimpleNamespace(plan=plan, cold_calling_allowed=allowed)


def _phone_ok(user) -> bool:
    try:
        plans.check_channel(user, "phone")
    except plans.PlanLimitExceeded:
        return False
    return True


@pytest.mark.parametrize("plan, flag, expected", [
    # Scale has it by plan; the flag neither adds nor removes anything.
    ("scale", False, True),
    ("scale", True, True),
    # Growth has it only when an administrator allowed this account.
    ("growth", False, False),
    ("growth", True, True),
    # The flag gives NOTHING to any other plan.
    ("free", True, False),
    ("starter", True, False),
    ("leads_only", True, False),
    ("pay_per_meeting", True, False),
    ("free", False, False),
    ("starter", False, False),
    ("leads_only", False, False),
    ("pay_per_meeting", False, False),
])
def test_who_may_use_the_phone_channel(plan, flag, expected):
    assert _phone_ok(_account(plan, flag)) is expected


def test_a_stand_in_user_without_the_attribute_is_treated_as_not_allowed():
    assert _phone_ok(SimpleNamespace(plan="growth")) is False
    assert _phone_ok(SimpleNamespace(plan="scale")) is True


def test_only_a_real_true_allows_growth():
    """A truthy stand-in (a mock attribute, a string) is not a grant."""
    assert _phone_ok(_account("growth", "yes")) is False
    assert _phone_ok(_account("growth", 1)) is False
    assert _phone_ok(_account("growth", None)) is False


def test_the_flag_allows_the_phone_channel_and_no_other():
    """Growth's plan has no other missing channel today, so this is checked
    against a channel name no plan carries."""
    user = _account("growth", True)
    with pytest.raises(plans.PlanLimitExceeded):
        plans.check_channel(user, "sms")
    plans.check_channel(user, "gmail")
    plans.check_channel(user, "linkedin")


def test_a_refused_growth_account_is_told_an_administrator_can_allow_it():
    with pytest.raises(plans.PlanLimitExceeded) as refused:
        plans.check_channel(_account("growth", False), "phone")
    message = refused.value.message
    assert "administrator can allow calling for this account" in message
    assert refused.value.limit_key == "channels"
    assert refused.value.upgrade_to == "scale"


@pytest.mark.parametrize("plan", ["free", "starter", "leads_only", "pay_per_meeting"])
def test_a_refused_lower_plan_is_not_told_an_administrator_can_allow_it(plan):
    with pytest.raises(plans.PlanLimitExceeded) as refused:
        plans.check_channel(_account(plan, True), "phone")
    assert "administrator" not in refused.value.message


def test_a_growth_account_refused_another_channel_is_not_told_about_calling():
    with pytest.raises(plans.PlanLimitExceeded) as refused:
        plans.check_channel(_account("growth", False), "sms")
    assert "administrator" not in refused.value.message


def test_the_send_path_wrapper_follows_the_same_rule():
    plans.check_send_channel(_account("growth", True), m.ChannelType.PHONE)
    with pytest.raises(plans.PlanLimitExceeded):
        plans.check_send_channel(_account("growth", False), m.ChannelType.PHONE)
    with pytest.raises(plans.PlanLimitExceeded):
        plans.check_send_channel(_account("starter", True), m.ChannelType.PHONE)


def test_the_plan_table_itself_is_unchanged():
    """The grant is per account; Growth's own channel list does not gain phone."""
    assert "phone" not in plans.PLANS["growth"]["channels"]
    assert "phone" in plans.PLANS["scale"]["channels"]


# --------------------------------------------------------------------------
# Settings: the target, and the two defaults this change must not move
# --------------------------------------------------------------------------

def test_the_daily_call_limit_default_is_the_founders_target():
    assert system_settings.DEFAULTS["phone_daily_call_limit"][0] == 273


def test_calling_stays_off_and_consent_only_by_default():
    assert system_settings.DEFAULTS["phone_calling_enabled"][0] is False
    assert system_settings.DEFAULTS["phone_require_consent"][0] is True


# --------------------------------------------------------------------------
# The admin routes
# --------------------------------------------------------------------------

@pytest.fixture()
def admin(db_session):
    user = m.User(email="admin@example.com", is_admin=True, email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user


def _customer(db, plan=m.PlanTier.GROWTH, email="customer@example.com", **fields):
    user = m.User(email=email, password_hash="x", email_verified=True, plan=plan, **fields)
    db.add(user)
    db.commit()
    return user


def _audit(db, action):
    return db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == action)).scalars().all()


def _press(client, admin, user_id, kind):
    return client.post(f"/admin/users/{user_id}/cold-calling/{kind}",
                       headers=auth_headers(admin))


class TestAllow:
    def test_a_growth_account_is_allowed_and_one_audit_row_names_both_people(
            self, client, db_session, admin):
        customer = _customer(db_session)

        r = _press(client, admin, customer.id, "allow")

        assert r.status_code == 200, r.text
        assert r.json() == {"status": "allowed", "user_id": str(customer.id),
                            "cold_calling_allowed": True, "changed": True}
        db_session.refresh(customer)
        assert customer.cold_calling_allowed is True
        plans.check_channel(customer, "phone")
        [row] = _audit(db_session, ALLOWED)
        assert row.user_id == admin.id
        assert row.owner_user_id == customer.id
        assert (row.target_type, row.target_id) == ("user", str(customer.id))
        assert row.details_json == {"changed": True, "plan": "growth"}

    def test_a_second_press_changes_nothing_and_still_answers_200(
            self, client, db_session, admin):
        customer = _customer(db_session)
        _press(client, admin, customer.id, "allow")

        r = _press(client, admin, customer.id, "allow")

        assert r.status_code == 200, r.text
        assert r.json()["cold_calling_allowed"] is True
        assert r.json()["changed"] is False
        db_session.refresh(customer)
        assert customer.cold_calling_allowed is True
        # One row per press, and the row says whether anything changed.
        assert sorted(row.details_json["changed"]
                      for row in _audit(db_session, ALLOWED)) == [False, True]

    @pytest.mark.parametrize("plan", [
        m.PlanTier.SCALE, m.PlanTier.FREE, m.PlanTier.STARTER, m.PlanTier.LEADS_ONLY,
        m.PlanTier.PAY_PER_MEETING, m.PlanTier.PRO, m.PlanTier.ENTERPRISE])
    def test_an_account_that_is_not_on_growth_is_refused(
            self, client, db_session, admin, plan):
        customer = _customer(db_session, plan=plan)

        r = _press(client, admin, customer.id, "allow")

        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "cold_calling_plan_not_eligible"
        assert detail["plan"] == plan.value
        assert "Growth" in detail["message"]
        db_session.refresh(customer)
        assert customer.cold_calling_allowed is False
        assert _audit(db_session, ALLOWED) == []

    def test_the_refusal_says_scale_already_has_it(self, client, db_session, admin):
        customer = _customer(db_session, plan=m.PlanTier.SCALE)
        message = _press(client, admin, customer.id, "allow").json()["detail"]["message"]
        assert "already includes calling" in message

    def test_it_does_not_switch_calling_on_or_touch_the_consent_rule(
            self, client, db_session, admin):
        customer = _customer(db_session)

        assert _press(client, admin, customer.id, "allow").status_code == 200

        assert system_settings.get(db_session, "phone_calling_enabled") is False
        assert system_settings.get(db_session, "phone_require_consent") is True

    def test_no_email_address_in_the_audit_row(self, client, db_session, admin):
        customer = _customer(db_session)
        _press(client, admin, customer.id, "allow")
        [row] = _audit(db_session, ALLOWED)
        assert "example.com" not in repr(row.details_json)


class TestRevoke:
    def test_an_allowed_account_is_revoked_and_refused_again(
            self, client, db_session, admin):
        customer = _customer(db_session, cold_calling_allowed=True)

        r = _press(client, admin, customer.id, "revoke")

        assert r.status_code == 200, r.text
        assert r.json() == {"status": "revoked", "user_id": str(customer.id),
                            "cold_calling_allowed": False, "changed": True}
        db_session.refresh(customer)
        assert customer.cold_calling_allowed is False
        with pytest.raises(plans.PlanLimitExceeded):
            plans.check_channel(customer, "phone")
        [row] = _audit(db_session, REVOKED)
        assert row.user_id == admin.id
        assert row.owner_user_id == customer.id
        assert (row.target_type, row.target_id) == ("user", str(customer.id))

    def test_revoking_an_account_that_was_never_allowed_is_a_200_no_op(
            self, client, db_session, admin):
        customer = _customer(db_session)

        r = _press(client, admin, customer.id, "revoke")

        assert r.status_code == 200, r.text
        assert r.json()["changed"] is False
        assert r.json()["cold_calling_allowed"] is False

    def test_a_flag_left_on_an_account_that_moved_off_growth_can_be_cleared(
            self, client, db_session, admin):
        """Revoke is never refused by plan: it only ever takes access away."""
        customer = _customer(db_session, plan=m.PlanTier.STARTER, cold_calling_allowed=True)

        r = _press(client, admin, customer.id, "revoke")

        assert r.status_code == 200, r.text
        db_session.refresh(customer)
        assert customer.cold_calling_allowed is False

    def test_revoking_does_not_take_calling_from_a_scale_account(
            self, client, db_session, admin):
        customer = _customer(db_session, plan=m.PlanTier.SCALE)
        assert _press(client, admin, customer.id, "revoke").status_code == 200
        db_session.refresh(customer)
        plans.check_channel(customer, "phone")


@pytest.mark.parametrize("kind", ["allow", "revoke"])
class TestWhoMayCall:
    @pytest.mark.parametrize("user_id", [
        # A FIXED id: uuid4() here gives each xdist worker a different test id,
        # and the gate (PYTEST_ADDOPTS=-n 2) then fails the whole collection.
        "00000000-0000-4000-8000-000000000001", "not-a-uuid"])
    def test_an_unknown_account_is_404(self, client, admin, kind, user_id):
        assert _press(client, admin, user_id, kind).status_code == 404

    def test_a_signed_in_non_admin_is_refused(self, client, db_session, kind):
        customer = _customer(db_session, cold_calling_allowed=(kind == "revoke"))

        r = client.post(f"/admin/users/{customer.id}/cold-calling/{kind}")  # test_user's token

        assert r.status_code == 403, r.text
        db_session.refresh(customer)
        assert customer.cold_calling_allowed is (kind == "revoke")

    def test_an_account_cannot_allow_itself(self, client, db_session, kind):
        customer = _customer(db_session, cold_calling_allowed=(kind == "revoke"))

        r = client.post(f"/admin/users/{customer.id}/cold-calling/{kind}",
                        headers=auth_headers(customer))

        assert r.status_code == 403, r.text
        db_session.refresh(customer)
        assert customer.cold_calling_allowed is (kind == "revoke")

    def test_an_admins_api_key_is_refused(self, client, db_session, admin, kind):
        customer = _customer(db_session, cold_calling_allowed=(kind == "revoke"))
        _row, key = api_keys.create(db_session, admin.id, "zapier")
        db_session.commit()

        r = client.post(f"/admin/users/{customer.id}/cold-calling/{kind}",
                        headers={"Authorization": "", "X-API-Key": key})

        assert r.status_code == 403, r.text
        db_session.refresh(customer)
        assert customer.cold_calling_allowed is (kind == "revoke")

    def test_no_session_is_refused(self, anon_client, db_session, kind):
        customer = _customer(db_session)
        r = anon_client.post(f"/admin/users/{customer.id}/cold-calling/{kind}")
        assert r.status_code == 401


class TestTheAdminListShowsIt:
    def test_list_and_detail_carry_the_flag(self, client, db_session, admin):
        allowed = _customer(db_session, email="allowed@example.com", cold_calling_allowed=True)
        plain = _customer(db_session, email="plain@example.com")

        rows = {row["email"]: row
                for row in client.get("/admin/users", headers=auth_headers(admin)).json()}

        assert rows["allowed@example.com"]["cold_calling_allowed"] is True
        assert rows["plain@example.com"]["cold_calling_allowed"] is False
        assert rows["allowed@example.com"]["plan"] == "growth"
        assert client.get(f"/admin/users/{allowed.id}",
                          headers=auth_headers(admin)).json()["cold_calling_allowed"] is True
        assert client.get(f"/admin/users/{plain.id}",
                          headers=auth_headers(admin)).json()["cold_calling_allowed"] is False


def test_both_audit_actions_have_a_sentence():
    from app.services import security_audit

    assert security_audit.label_for(ALLOWED) == (
        "An administrator allowed calling for this account")
    assert "withdrew" in security_audit.label_for(REVOKED)
