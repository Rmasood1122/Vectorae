"""Add the IMAP reading state to custom_smtp_accounts.

WHY. Custom SMTP mailboxes send (M-70) but nothing read their inboxes, so a
reply, a bounce and an unsubscribe-by-reply were invisible. The poller in
app/services/smtp_inbox.py needs somewhere to keep an optional IMAP endpoint
override, its UID watermark, its per-mailbox claim and the last coarse error.

Schema only, all nullable, no data read or written: the code before this
migration ignores the columns and the code after it treats NULL as "never
polled" (docs/features/smtp-inbox-reading.md).

Revision ID: 0117_smtp_inbox_reading
Revises: 0116_merge_0115_heads
"""

import sqlalchemy as sa
from alembic import op

revision = "0117_smtp_inbox_reading"
down_revision = "0116_merge_0115_heads"
branch_labels = None
depends_on = None

_TABLE = "custom_smtp_accounts"
_COLUMNS = (
    ("imap_host", sa.String(length=255)),
    ("imap_port", sa.Integer()),
    ("imap_uidvalidity", sa.BigInteger()),
    ("imap_last_uid", sa.BigInteger()),
    ("last_poll_at", sa.DateTime(timezone=True)),
    ("last_read_at", sa.DateTime(timezone=True)),
    ("imap_last_error", sa.String(length=200)),
)


def upgrade() -> None:
    for name, type_ in _COLUMNS:
        op.add_column(_TABLE, sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column(_TABLE, name)
