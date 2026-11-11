"""Add send_approval_pre_auth table for monthly pre-authorization (Option C).

A row here means the account owner has pre-authorized daily automatic
approval (email channel only, never LinkedIn) for up to `authorized_until`.
The Celery Beat task at 07:30 UTC reads active rows and calls
daily_send_approval.approve() on behalf of each user.

IMPORTANT: this feature is OFF by default (send_approval_pre_auth_enabled
in system_settings). An admin must enable it AFTER updating the Terms of
Service (§3) and Privacy Policy (§3) to reflect that the account owner may
pre-authorize automated sends for up to 30 days.

Revision ID: 0114_send_approval_pre_auth
Revises: 0113_custom_smtp_accounts
"""

import sqlalchemy as sa
from alembic import op

revision = "0114_send_approval_pre_auth"
down_revision = "0113_custom_smtp_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "send_approval_pre_auth",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        # JSON array of channel names (email only allowed; linkedin never)
        sa.Column("channels_json", sa.JSON(), nullable=False),
        # UTC timestamp when this pre-auth expires
        sa.Column("authorized_until", sa.DateTime(timezone=True), nullable=False),
        # The workspace owner/manager who set this up
        sa.Column("authorized_by_actor_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_send_approval_pre_auth_user_id",
                    "send_approval_pre_auth", ["user_id"])
    op.create_index("ix_send_approval_pre_auth_authorized_until",
                    "send_approval_pre_auth", ["authorized_until"])


def downgrade() -> None:
    op.drop_index("ix_send_approval_pre_auth_authorized_until",
                  table_name="send_approval_pre_auth")
    op.drop_index("ix_send_approval_pre_auth_user_id",
                  table_name="send_approval_pre_auth")
    op.drop_table("send_approval_pre_auth")
