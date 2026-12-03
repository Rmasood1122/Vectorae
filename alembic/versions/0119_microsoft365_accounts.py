"""Add microsoft365_accounts: connect-only OAuth storage for a user's
Microsoft 365 (work/school) mailbox via Entra ID + Microsoft Graph.

Same shape as gmail_accounts (0003): id, user_id (unique, CASCADE), the
mailbox address, an encrypted token blob, its plaintext expiry (so the
refresh check needs no decrypt) and the granted scope string. No
last_poll_at — fetch_replies is not implemented yet, this chunk only
proves the OAuth connection and stores the token
(docs/features/microsoft365-connect.md).

Revision ID: 0119_microsoft365_accounts
Revises: 0118_sequence_campaign_duration
"""

import sqlalchemy as sa

from alembic import op

revision = "0119_microsoft365_accounts"
down_revision = "0118_sequence_campaign_duration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "microsoft365_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("email_address", sa.String(length=320), nullable=True),
        sa.Column("token_ciphertext", sa.Text(), nullable=False),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scopes", sa.String(length=500), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"],
            name=op.f("fk_microsoft365_accounts_user_id_users"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_microsoft365_accounts")),
    )
    op.create_index(
        op.f("ix_microsoft365_accounts_user_id"), "microsoft365_accounts",
        ["user_id"], unique=True,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_microsoft365_accounts_user_id"), table_name="microsoft365_accounts")
    op.drop_table("microsoft365_accounts")
