"""`custom_smtp_accounts.sent_folder` / `.sent_copy_last_error`: the IMAP
folder a sent copy is filed in, and why the last filing failed
(docs/features/smtp-sent-folder.md).

WHY. SMTP delivers to the recipient and writes nothing to the sender's
mailbox -- there is no Sent folder in the protocol. Gmail's server files a
copy by itself, which is why nobody noticed; Microsoft 365 SMTP AUTH and
Namecheap Private Email do not, so every email this product sent through a
custom SMTP mailbox was invisible in that mailbox. The copy is now filed by
IMAP APPEND after the send has already succeeded.

`sent_folder` caches the folder discovered by RFC 6154 SPECIAL-USE (or by
name), so the discovery LIST runs once per mailbox rather than once per send.
`sent_copy_last_error` is a COARSE reason from
`smtp_sent_folder.ERRORS` -- never the server's own reply, which names the
mailbox and can quote the message (R-S5).

Both are nullable: NULL `sent_folder` means "not discovered yet", NULL
`sent_copy_last_error` means the last attempt did not fail. Neither gates a
send -- a mailbox whose IMAP refuses the credentials still sends, and the
only consequence is that no copy is filed.

DOWNGRADE drops both columns. The discovered folder is re-discovered on the
next send; the last error is lost.

Revision ID: 0138_smtp_sent_copy
Revises: 0137_auto_dial_claims
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0138_smtp_sent_copy"
down_revision = "0137_auto_dial_claims"
branch_labels = None
depends_on = None

_TABLE = "custom_smtp_accounts"
_FOLDER = "sent_folder"
_ERROR = "sent_copy_last_error"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column(_FOLDER, sa.String(length=255), nullable=True))
    op.add_column(_TABLE, sa.Column(_ERROR, sa.String(length=200), nullable=True))


def downgrade() -> None:
    op.drop_column(_TABLE, _ERROR)
    op.drop_column(_TABLE, _FOLDER)
