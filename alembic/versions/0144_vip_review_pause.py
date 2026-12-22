"""users.vip_review_paused_until: the executive hold is off for this account until then

Nullable: NULL (every existing account) means the hold is on. A time in the
past means the same, so the pause ends by itself. Read by
app/services/send_review.py. Spec: docs/features/executive-hold-pause.md.

Revision ID: 0144_vip_review_pause
Revises: 0143_smtp_signature
Create Date: 2026-12-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0144_vip_review_pause"
down_revision = "0143_smtp_signature"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("vip_review_paused_until",
                                     sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "vip_review_paused_until")
