"""Microsoft 365 inbox reading: the poll's watermark (GAP-OUT-22).

Three nullable columns on `microsoft365_accounts`, mirroring the IMAP
watermark `custom_smtp_accounts` already carries:

  last_poll_at    when the poll last RAN for this mailbox
  last_read_at    the watermark it may resume from
  read_last_error a COARSE reason the mailbox could not be read

All nullable with no default, so the migration is additive and an existing
row is untouched: a NULL `last_read_at` means "never read", which the
service turns into a bounded first-poll window rather than the whole
mailbox history.

Revision ID: 0129_microsoft365_inbox
Revises: 0128_add_strategy_icp_criteria
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0129_microsoft365_inbox"
down_revision = "0128_add_strategy_icp_criteria"
branch_labels = None
depends_on = None

_TABLE = "microsoft365_accounts"
_COLUMNS = ("last_poll_at", "last_read_at", "read_last_error")


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("last_poll_at", sa.DateTime(timezone=True),
                                    nullable=True))
    op.add_column(_TABLE, sa.Column("last_read_at", sa.DateTime(timezone=True),
                                    nullable=True))
    op.add_column(_TABLE, sa.Column("read_last_error", sa.String(length=200),
                                    nullable=True))


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column(_TABLE, name)
