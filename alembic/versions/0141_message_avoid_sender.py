"""messages.avoid_sender_ref: a mailbox a resend must not choose (GAP-OUT-29)

A policy/reputation rejection (RFC 3463 class X.7.y) means OUR mailbox was
refused, not the recipient's address. Resending is the remedy, but the send
path picks a mailbox fresh on every attempt and a reputation rejection
arrives AFTER the send succeeded, so no failure is recorded against that
mailbox -- `pick_account` would choose it again and be refused again.

Nullable and read only by the resend path: an ordinary message carries NULL
and nothing changes for it.

Revision ID: 0141_message_avoid_sender
Revises: 0140_linkedin_msg_product_key
Create Date: 2026-12-17
"""

import sqlalchemy as sa
from alembic import op

revision = "0141_message_avoid_sender"
down_revision = "0140_linkedin_msg_product_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages",
                  sa.Column("avoid_sender_ref", sa.String(length=64),
                            nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "avoid_sender_ref")
