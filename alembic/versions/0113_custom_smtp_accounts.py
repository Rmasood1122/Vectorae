"""Add custom_smtp_accounts table for multi-account outbound email sending.

Each user can connect up to 12 SMTP accounts, each capped at daily_limit
(default 25) sends per day. Credentials are stored as Fernet ciphertext.

Revision ID: 0113_custom_smtp_accounts
Revises: 0112_sales_ledger
"""

import sqlalchemy as sa
from alembic import op

revision = "0113_custom_smtp_accounts"
down_revision = "0112_sales_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "custom_smtp_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("email_address", sa.String(320), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=True),
        sa.Column("smtp_host", sa.String(255), nullable=False),
        sa.Column("smtp_port", sa.Integer(), server_default="587", nullable=False),
        sa.Column("smtp_username", sa.String(320), nullable=False),
        sa.Column("smtp_password_ciphertext", sa.Text(), nullable=False),
        sa.Column("use_tls", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("daily_limit", sa.Integer(), server_default="25", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_custom_smtp_accounts_user_id", "custom_smtp_accounts", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_custom_smtp_accounts_user_id", table_name="custom_smtp_accounts")
    op.drop_table("custom_smtp_accounts")
