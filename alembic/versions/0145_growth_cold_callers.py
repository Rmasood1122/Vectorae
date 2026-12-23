"""billing_subscriptions.cold_callers: how many cold callers a Growth client chose

Nullable: NULL on every existing row and on every tier other than Growth. Growth
is priced by this count (1 = $1,420/month, 2 = $6,260/month), so a renewal or a
webhook charges the price the client chose. Spec: docs/features/growth-cold-callers.md.

Revision ID: 0145_growth_cold_callers
Revises: 0144_vip_review_pause
Create Date: 2026-12-23
"""

import sqlalchemy as sa
from alembic import op

revision = "0145_growth_cold_callers"
down_revision = "0144_vip_review_pause"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("billing_subscriptions",
                  sa.Column("cold_callers", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("billing_subscriptions", "cold_callers")
