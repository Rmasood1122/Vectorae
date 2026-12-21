"""billing holds: stop charging one account while it keeps working

An administrator can stop an account being charged for a while without
taking the product away from it (docs/features/billing-hold.md). That is
deliberately NOT `users.is_suspended`, which blocks sign-in
(app/api/deps.py require_admin, app/services/auth.py) -- the whole point of
a hold is that the customer keeps working.

One row per hold, kept after release, because this is a money record: who
stopped the charging, when, why, until when, and whether Stripe actually
accepted the pause. A partial unique index allows at most one LIVE hold per
account (released_at IS NULL) while leaving the history in place.

user_id is CASCADE, NOT the RESTRICT that billing_subscriptions and
billable_meetings use under decision E1. Those hold the money itself --
invoices and charges that must survive an erasure for financial records. A
hold is an administrative decision ABOUT them, and the durable record of it
is the append-only security_audit_events row (admin.billing_hold_placed /
_released / _expired), which outlives the account on purpose. So erasing an
account may take its hold rows; it cannot take the evidence that charging
was stopped. This also keeps the sealed tests/test_account_export.py green
without a gate PR (R-G1), since that file allows RESTRICT for exactly two
named billing tables.

The two administrator columns are SET NULL -- a member of staff may be
erased, and losing their id must not destroy the row.

Revision ID: 0142_billing_hold
Revises: 0141_message_avoid_sender
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0142_billing_hold"
down_revision = "0141_message_avoid_sender"
branch_labels = None
depends_on = None

# At most one live hold per account. Partial, so released holds stay.
_LIVE_HOLD = "released_at IS NULL"


def upgrade() -> None:
    op.create_table(
        "billing_holds",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("placed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=False),
        # While now() <= access_until the account keeps working, unpaid.
        sa.Column("access_until", sa.DateTime(timezone=True), nullable=False),
        # What the expiry sweep does when access_until passes: "notify" (the
        # default -- report it and leave the account alone) or "suspend".
        sa.Column("on_expiry", sa.String(length=20), nullable=False,
                  server_default="notify"),
        # Whether Stripe accepted pause_collection. False with a stub or
        # unconfigured Stripe, and False when the call failed -- in which case
        # the card is STILL being charged and stripe_error says why.
        sa.Column("stripe_paused", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("stripe_error", sa.String(length=500), nullable=True),
        sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("release_reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["placed_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["released_by_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_billing_holds_user_id", "billing_holds", ["user_id"])
    op.create_index(
        "uq_billing_hold_live", "billing_holds", ["user_id"], unique=True,
        sqlite_where=sa.text(_LIVE_HOLD), postgresql_where=sa.text(_LIVE_HOLD),
    )


def downgrade() -> None:
    op.drop_index("uq_billing_hold_live", table_name="billing_holds")
    op.drop_index("ix_billing_holds_user_id", table_name="billing_holds")
    op.drop_table("billing_holds")
