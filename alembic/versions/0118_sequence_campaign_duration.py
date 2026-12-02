"""Add sequences.campaign_ends_at: an optional campaign duration.

A sequence can now be created or enrolled with a duration (e.g. "run for 30
days"), stored as the instant it ends. The `end_expired_campaigns` Celery beat
sweep (app/services/sequence_admin.py) marks an ACTIVE sequence COMPLETED once
this passes; the existing GAP-LV-08 gate (STOPPED_SEQUENCE_STATUSES) then
refuses further enrollment and the dispatcher leaves any still-queued message
unsent. See docs/features/sequence-campaign-duration.md.

Additive and backward compatible: one nullable column, no default needed
(NULL = no limit, same convention as Strategy.budget_micros) -- existing rows
read NULL and the running API keeps working before and after the upgrade.

Revision ID: 0118_sequence_campaign_duration
Revises: 0117_smtp_inbox_reading
"""

import sqlalchemy as sa

from alembic import op

revision = "0118_sequence_campaign_duration"
down_revision = "0117_smtp_inbox_reading"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sequences",
        sa.Column("campaign_ends_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("sequences") as batch:
        batch.drop_column("campaign_ends_at")
