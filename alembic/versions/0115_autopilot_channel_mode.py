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

CHAIN NOTE (not this feature's doing). This was written on
0114_send_approval_pre_auth, as were 0115_linkedin_connection_email (#283)
and 0115_business_record_title (#287). All three merged, leaving three
alembic heads, and the API entrypoint runs `alembic upgrade head` on boot --
so production crash-looped. `down_revision` is re-pointed to make the chain
linear; nothing this migration DOES has changed, and it is still additive
and backward compatible. A merge revision was tried first and cannot work
here: verify.yml runs `alembic downgrade -1`, which is structurally
ambiguous from a merge point. Re-pointing a migration already on master is
an R-C5 exception taken on an explicit founder decision, 2026-11-21
(GAP-OPS-03). Any database already stamped at this revision needs
`alembic stamp 0115_autopilot_channel_mode` after pulling; production was at
0114 throughout, so it is unaffected.

Revision ID: 0115_autopilot_channel_mode
Revises: 0115_business_record_title
"""

import sqlalchemy as sa

from alembic import op

revision = "0115_autopilot_channel_mode"
down_revision = "0115_business_record_title"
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
