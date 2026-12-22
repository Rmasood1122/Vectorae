"""custom_smtp_accounts.signature: the text an email from this mailbox ends with

Nullable: NULL means "the display name over the company name". Read by
app/services/mailbox_signature.py. Spec: docs/features/mailbox-signature.md.

Revision ID: 0143_smtp_signature
Revises: 0142_billing_hold
Create Date: 2026-12-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0143_smtp_signature"
down_revision = "0142_billing_hold"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("custom_smtp_accounts", sa.Column("signature", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("custom_smtp_accounts", "signature")
