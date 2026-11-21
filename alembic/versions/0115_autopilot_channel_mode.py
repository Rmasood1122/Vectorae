"""Add autopilot_launches.channel_mode: Autopilot on email only, or all channels.

"all" (the server default) is how every existing Autopilot already runs:
email, LinkedIn and WhatsApp, as each becomes ready. "email" launches and
sends on email only, never LinkedIn or WhatsApp, and needs daily send
approval on email only. A person picks the mode when they turn Autopilot on
and confirm the lawful-basis text for that mode
(docs/features/autopilot-launch.md, "Email-only Autopilot").

Additive and backward compatible: one NOT NULL column with a server default,
so existing rows read "all" and the running API keeps working before and
after the upgrade.

Revision ID: 0115_autopilot_channel_mode
Revises: 0114_send_approval_pre_auth
"""

import sqlalchemy as sa

from alembic import op

revision = "0115_autopilot_channel_mode"
down_revision = "0114_send_approval_pre_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "autopilot_launches",
        sa.Column("channel_mode", sa.String(length=20), server_default="all", nullable=False),
    )


def downgrade() -> None:
    with op.batch_alter_table("autopilot_launches") as batch:
        batch.drop_column("channel_mode")
