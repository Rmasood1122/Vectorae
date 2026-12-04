"""Add the five tables behind 2-step verification.

WHY (founder requirement 2026-12-04, docs/features/two-step-verification.md):
"Add 2-step verification" with every option -- an authenticator app, a code
by email, a code by SMS. Nothing in the schema could hold a second factor.

* `two_step_settings` -- one row per account that has started or finished
  enrolling: the Fernet-encrypted authenticator secret (and one still waiting
  for its first code), when each method was switched on, the preferred method,
  the last accepted time step (replay), and the per-account lockout counters
  -- one set for the sign-in second step and a separate set for step-ups made
  while signed in, so guessing codes with a stolen session cannot lock the
  owner out of signing in. The lockout lives in the database because the
  Redis limiter fails open.
* `two_step_recovery_codes` -- single-use recovery codes, SHA-256 only.
* `two_step_codes` -- 6-digit codes sent by email or SMS, HMAC only, with a
  purpose and a binding. `phone_verification_codes` is NOT reused: it has no
  purpose column and its service treats the newest row per account as the
  code, so a sign-in code there would displace a phone-verification code.
* `two_step_challenges` -- a verified password waiting for the second step
  (not a session; holds the wrong-code count for one sign-in attempt).
* `two_step_session_grants` -- which sign-ins may renew themselves while
  2-step is on.

NEW TABLES ONLY: no existing table or row is touched, so the code running
before this migration (the worker until it is redeployed) is unaffected, and
an account with no `two_step_settings` row signs in exactly as before.

DOWNGRADE drops the five tables. That switches 2-step verification OFF for
every account that had it on and destroys their recovery codes; it cannot be
undone by upgrading again.

Revision ID: 0123_two_step_verification
Revises: 0122_smtp_account_removal
"""

import sqlalchemy as sa

from alembic import op

revision = "0123_two_step_verification"
down_revision = "0122_smtp_account_removal"
branch_labels = None
depends_on = None


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def _user() -> sa.Column:
    return sa.Column("user_id", sa.Uuid(),
                     sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)


def _when(name: str, nullable: bool = True, default: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable,
                     server_default=sa.func.now() if default else None)


def _count(name: str) -> sa.Column:
    return sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text("0"))


def upgrade() -> None:
    op.create_table(
        "two_step_settings",
        _id(), _user(),
        sa.Column("secret_encrypted", sa.Text(), nullable=True),
        sa.Column("pending_secret_encrypted", sa.Text(), nullable=True),
        _when("pending_secret_at"),
        sa.Column("totp_last_step", sa.BigInteger(), nullable=True),
        _when("totp_enabled_at"), _when("email_enabled_at"), _when("sms_enabled_at"),
        sa.Column("preferred_method", sa.String(10), nullable=True),
        _count("failed_attempts"),
        _when("failed_window_started_at"), _when("locked_until"),
        _count("step_up_failed_attempts"),
        _when("step_up_window_started_at"), _when("step_up_locked_until"),
        _when("failure_notice_sent_at"),
        _when("created_at", nullable=False, default=True),
        _when("updated_at", nullable=False, default=True),
        sa.UniqueConstraint("user_id", name="uq_two_step_settings_user_id"),
    )
    op.create_index("ix_two_step_settings_user_id", "two_step_settings", ["user_id"])

    op.create_table(
        "two_step_recovery_codes",
        _id(), _user(),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        _when("used_at"),
        _when("created_at", nullable=False, default=True),
    )
    op.create_index("ix_two_step_recovery_codes_user_id", "two_step_recovery_codes",
                    ["user_id"])

    op.create_table(
        "two_step_codes",
        _id(), _user(),
        sa.Column("purpose", sa.String(10), nullable=False),
        sa.Column("method", sa.String(10), nullable=False),
        sa.Column("binding", sa.String(64), nullable=False, server_default=""),
        sa.Column("code_hash", sa.String(64), nullable=False),
        _when("expires_at", nullable=False),
        _count("attempts"),
        _when("consumed_at"),
        _when("created_at", nullable=False),
        sa.Column("ip", sa.String(64), nullable=True),
    )
    op.create_index("ix_two_step_codes_user_created", "two_step_codes",
                    ["user_id", "created_at"])

    op.create_table(
        "two_step_challenges",
        _id(), _user(),
        sa.Column("persistent", sa.Boolean(), nullable=False, server_default=sa.true()),
        _count("attempts"), _count("sends"),
        _when("consumed_at"),
        _when("expires_at", nullable=False),
        _when("created_at", nullable=False),
    )
    op.create_index("ix_two_step_challenges_user_id", "two_step_challenges", ["user_id"])

    op.create_table(
        "two_step_session_grants",
        _id(), _user(),
        sa.Column("family_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(20), nullable=False),
        _when("created_at", nullable=False, default=True),
        sa.UniqueConstraint("family_id", name="uq_two_step_session_grants_family_id"),
    )
    op.create_index("ix_two_step_session_grants_user_id", "two_step_session_grants",
                    ["user_id"])


def downgrade() -> None:
    for table, index in (
        ("two_step_session_grants", "ix_two_step_session_grants_user_id"),
        ("two_step_challenges", "ix_two_step_challenges_user_id"),
        ("two_step_codes", "ix_two_step_codes_user_created"),
        ("two_step_recovery_codes", "ix_two_step_recovery_codes_user_id"),
        ("two_step_settings", "ix_two_step_settings_user_id"),
    ):
        op.drop_index(index, table_name=table)
        op.drop_table(table)
