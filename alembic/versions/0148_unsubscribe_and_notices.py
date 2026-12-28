"""human-confirmed unsubscribe, delivery notices and link domains

All empty on arrival, no backfill:

* unsubscribe_events        who (or what) used an unsubscribe link, and how sure
                            we are; never an address, an IP or a user agent
* delivery_notices          an owner's explanation for a group of emails
* delivery_notice_messages  which emails it covers (one notice per email)
* link_domains              the host a sending domain's links should use

Revision ID: 0148_unsubscribe_and_notices
Revises: 0147_product_updates
Create Date: 2026-12-28
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0148_unsubscribe_and_notices"
down_revision = "0147_product_updates"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "unsubscribe_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("lead_id", sa.Uuid(), nullable=True),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column("verdict", sa.String(length=30), nullable=False),
        sa.Column("method", sa.String(length=30), nullable=False),
        sa.Column("reasons_json", sa.JSON(), nullable=False),
        sa.Column("agent_family", sa.String(length=60), nullable=True),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["lead_id"], ["leads.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_unsubscribe_events_user_created", "unsubscribe_events",
                    ["user_id", "created_at"])
    op.create_index("ix_unsubscribe_events_lead_id", "unsubscribe_events", ["lead_id"])
    op.create_index("ix_unsubscribe_events_message_id", "unsubscribe_events", ["message_id"])

    op.create_table(
        "delivery_notices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("cause", sa.String(length=40), nullable=False),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_delivery_notices_user_created", "delivery_notices",
                    ["user_id", "created_at"])

    op.create_table(
        "delivery_notice_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("notice_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["notice_id"], ["delivery_notices.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("message_id", name="uq_delivery_notice_messages_message"),
    )
    op.create_index("ix_delivery_notice_messages_notice_id", "delivery_notice_messages",
                    ["notice_id"])

    op.create_table(
        "link_domains",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("sending_domain", sa.String(length=255), nullable=False),
        sa.Column("link_host", sa.String(length=255), nullable=False),
        sa.Column("verified_at", _TS, nullable=True),
        sa.Column("last_checked_at", _TS, nullable=True),
        sa.Column("last_error", sa.String(length=200), nullable=True),
        sa.Column("failed_checks", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("proof_needed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "sending_domain", name="uq_link_domains_user_sending"),
    )


def downgrade() -> None:
    op.drop_table("link_domains")
    op.drop_table("delivery_notice_messages")
    op.drop_table("delivery_notices")
    op.drop_table("unsubscribe_events")
