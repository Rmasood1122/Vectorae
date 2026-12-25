"""product updates and the one-month feedback email

All empty on arrival (docs/features/product-updates.md):

* product_updates            announcements an administrator writes and publishes
* product_update_deliveries  who each one was sent to (unique per pair)
* users.feedback_email_sent_at / users.product_mail_opt_out_at, both nullable
  with no backfill.

Revision ID: 0147_product_updates
Revises: 0146_mailbox_plan_mail
Create Date: 2026-12-25
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0147_product_updates"
down_revision = "0146_mailbox_plan_mail"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("users", sa.Column("feedback_email_sent_at", _TS, nullable=True))
    op.add_column("users", sa.Column("product_mail_opt_out_at", _TS, nullable=True))

    op.create_table(
        "product_updates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(length=150), nullable=False),
        sa.Column("changed_on", sa.Date(), nullable=False),
        sa.Column("what_changed", sa.Text(), nullable=False),
        sa.Column("affects", sa.Text(), nullable=False),
        sa.Column("better", sa.Text(), nullable=False),
        sa.Column("weaker", sa.Text(), nullable=False),
        sa.Column("vs_competitors", sa.Text(), nullable=True),
        sa.Column("competitor_source_url", sa.String(length=500), nullable=True),
        sa.Column("published_at", _TS, nullable=True),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_product_updates_published_at", "product_updates", ["published_at"])

    op.create_table(
        "product_update_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("update_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("attempted_at", _TS, nullable=False),
        sa.Column("sent_at", _TS, nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("update_id", "user_id", name="uq_product_update_delivery"),
    )
    op.create_index("ix_product_update_deliveries_user_id", "product_update_deliveries",
                    ["user_id"])


def downgrade() -> None:
    op.drop_table("product_update_deliveries")
    op.drop_table("product_updates")
    op.drop_column("users", "product_mail_opt_out_at")
    op.drop_column("users", "feedback_email_sent_at")
