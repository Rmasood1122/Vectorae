"""mailbox planner: one row per saved version of an account's mailbox plan

mailbox_plan_changes, empty on arrival (docs/features/mailbox-planner.md).

Revision ID: 0146_mailbox_plan_mail
Revises: 0145_growth_cold_callers
Create Date: 2026-12-25
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0146_mailbox_plan_mail"
down_revision = "0145_growth_cold_callers"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "mailbox_plan_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("mailboxes_json", sa.JSON(), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=True),
        sa.Column("weekly_emails", sa.Integer(), nullable=False),
        sa.Column("monthly_price_cents", sa.Integer(), nullable=False),
        sa.Column("domain_price_cents", sa.Integer(), nullable=False),
        sa.Column("owner_notified_at", _TS, nullable=True),
        sa.Column("admins_notified_at", _TS, nullable=True),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_mailbox_plan_changes_user_created", "mailbox_plan_changes",
                    ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_table("mailbox_plan_changes")
