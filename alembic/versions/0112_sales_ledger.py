"""Vectorae sales ledger: Admin > Sales (docs/features/sales-ledger.md).

Five tables, create-only:
  - customer_payments: every successful payment from a Vectorae customer
  - cancellation_feedback: why a customer cancelled (asked in-app, or Stripe's)
  - sales_reps: the Vectorae sales team, with default commission rates
  - customer_sales: who messaged and who closed each customer, rates copied
  - sales_payouts: commission sent to a rep for one role on one customer

Revision ID: 0112_sales_ledger
Revises: 0111_add_qualifying_batch_stage
"""

import sqlalchemy as sa
from alembic import op

revision = "0112_sales_ledger"
down_revision = "0111_add_qualifying_batch_stage"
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
        "customer_payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("external_ref", sa.String(128), nullable=True),
        sa.Column("note", sa.String(300), nullable=True),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recorded_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("external_ref", name="customer_payment_external_ref"),
    )
    op.create_index("ix_customer_payments_user_id", "customer_payments", ["user_id"])
    op.create_index("ix_customer_payments_user_paid", "customer_payments",
                    ["user_id", "paid_at"])

    op.create_table(
        "cancellation_feedback",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(40), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("tier", sa.String(20), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_cancellation_feedback_user_id", "cancellation_feedback", ["user_id"])
    op.create_index("ix_cancellation_feedback_created_at", "cancellation_feedback",
                    ["created_at"])

    op.create_table(
        "sales_reps",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("phone", sa.String(40), nullable=True),
        sa.Column("role", sa.String(60), nullable=True),
        sa.Column("setter_rate_bp", sa.Integer(), server_default=sa.text("1000"), nullable=False),
        sa.Column("closer_rate_bp", sa.Integer(), server_default=sa.text("1500"), nullable=False),
        sa.Column("payout_method", sa.String(200), nullable=True),
        sa.Column("joined_on", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("user_id", name="uq_sales_reps_user_id"),
    )

    op.create_table(
        "customer_sales",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_user_id", sa.Uuid(), nullable=False),
        sa.Column("lead_id", sa.Uuid(), nullable=True),
        sa.Column("setter_rep_id", sa.Uuid(), nullable=True),
        sa.Column("closer_rep_id", sa.Uuid(), nullable=True),
        sa.Column("setter_source", sa.String(30), nullable=True),
        sa.Column("closer_source", sa.String(30), nullable=True),
        sa.Column("setter_rate_bp", sa.Integer(), nullable=False),
        sa.Column("closer_rate_bp", sa.Integer(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["customer_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["lead_id"], ["leads.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["setter_rep_id"], ["sales_reps.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["closer_rep_id"], ["sales_reps.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("customer_user_id", name="customer_sale_customer"),
    )
    for col in ("customer_user_id", "setter_rep_id", "closer_rep_id"):
        op.create_index(f"ix_customer_sales_{col}", "customer_sales", [col])

    op.create_table(
        "sales_payouts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_sale_id", sa.Uuid(), nullable=False),
        sa.Column("rep_id", sa.Uuid(), nullable=True),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("method", sa.String(200), nullable=True),
        sa.Column("reference", sa.String(100), nullable=True),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["customer_sale_id"], ["customer_sales.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rep_id"], ["sales_reps.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["recorded_by_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    for col in ("customer_sale_id", "rep_id"):
        op.create_index(f"ix_sales_payouts_{col}", "sales_payouts", [col])


def downgrade() -> None:
    for col in ("rep_id", "customer_sale_id"):
        op.drop_index(f"ix_sales_payouts_{col}", table_name="sales_payouts")
    op.drop_table("sales_payouts")
    for col in ("closer_rep_id", "setter_rep_id", "customer_user_id"):
        op.drop_index(f"ix_customer_sales_{col}", table_name="customer_sales")
    op.drop_table("customer_sales")
    op.drop_table("sales_reps")
    op.drop_index("ix_cancellation_feedback_created_at", table_name="cancellation_feedback")
    op.drop_index("ix_cancellation_feedback_user_id", table_name="cancellation_feedback")
    op.drop_table("cancellation_feedback")
    op.drop_index("ix_customer_payments_user_paid", table_name="customer_payments")
    op.drop_index("ix_customer_payments_user_id", table_name="customer_payments")
    op.drop_table("customer_payments")
