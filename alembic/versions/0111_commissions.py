"""Commissions: who sourced and closed each won deal, what the client paid,
and what commission was sent to each employee (docs/features/commissions.md).

Four tables, create-only:
  - commission_members: employees who earn commission, with default rates
  - commission_deals: one commission record per won deal (setter, closer,
    rates copied at creation, invoice reference and due date)
  - commission_client_payments: bank transfers received from the client
  - commission_payouts: commission sent to an employee for one role

Revision ID: 0111_commissions
Revises: 0110_doctor_actions
"""

import sqlalchemy as sa
from alembic import op

revision = "0111_commissions"
down_revision = "0110_doctor_actions"
branch_labels = None
depends_on = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "commission_members",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("member_user_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("setter_rate_bp", sa.Integer(), server_default=sa.text("1000"), nullable=False),
        sa.Column("closer_rate_bp", sa.Integer(), server_default=sa.text("1500"), nullable=False),
        sa.Column("payout_method", sa.String(200), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["member_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("user_id", "member_user_id", name="commission_member_login"),
    )
    op.create_index("ix_commission_members_user_id", "commission_members", ["user_id"])
    op.create_index("ix_commission_members_member_user_id", "commission_members",
                    ["member_user_id"])

    op.create_table(
        "commission_deals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("deal_id", sa.Uuid(), nullable=False),
        sa.Column("setter_member_id", sa.Uuid(), nullable=True),
        sa.Column("closer_member_id", sa.Uuid(), nullable=True),
        sa.Column("setter_source", sa.String(30), nullable=True),
        sa.Column("closer_source", sa.String(30), nullable=True),
        sa.Column("setter_rate_bp", sa.Integer(), nullable=False),
        sa.Column("closer_rate_bp", sa.Integer(), nullable=False),
        sa.Column("invoice_ref", sa.String(100), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deal_id"], ["deals.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["setter_member_id"], ["commission_members.id"],
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["closer_member_id"], ["commission_members.id"],
                                ondelete="SET NULL"),
        sa.UniqueConstraint("deal_id", name="commission_deal_deal"),
    )
    for col in ("user_id", "deal_id", "setter_member_id", "closer_member_id"):
        op.create_index(f"ix_commission_deals_{col}", "commission_deals", [col])

    op.create_table(
        "commission_client_payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("commission_deal_id", sa.Uuid(), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("reference", sa.String(100), nullable=True),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["commission_deal_id"], ["commission_deals.id"],
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recorded_by_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    for col in ("user_id", "commission_deal_id"):
        op.create_index(f"ix_commission_client_payments_{col}", "commission_client_payments",
                        [col])

    op.create_table(
        "commission_payouts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("commission_deal_id", sa.Uuid(), nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=True),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("method", sa.String(200), nullable=True),
        sa.Column("reference", sa.String(100), nullable=True),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["commission_deal_id"], ["commission_deals.id"],
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["member_id"], ["commission_members.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["recorded_by_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    for col in ("user_id", "commission_deal_id", "member_id"):
        op.create_index(f"ix_commission_payouts_{col}", "commission_payouts", [col])


def downgrade() -> None:
    for col in ("member_id", "commission_deal_id", "user_id"):
        op.drop_index(f"ix_commission_payouts_{col}", table_name="commission_payouts")
    op.drop_table("commission_payouts")
    for col in ("commission_deal_id", "user_id"):
        op.drop_index(f"ix_commission_client_payments_{col}",
                      table_name="commission_client_payments")
    op.drop_table("commission_client_payments")
    for col in ("closer_member_id", "setter_member_id", "deal_id", "user_id"):
        op.drop_index(f"ix_commission_deals_{col}", table_name="commission_deals")
    op.drop_table("commission_deals")
    op.drop_index("ix_commission_members_member_user_id", table_name="commission_members")
    op.drop_index("ix_commission_members_user_id", table_name="commission_members")
    op.drop_table("commission_members")
