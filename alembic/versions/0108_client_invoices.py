"""Admin client dashboard: invoices issued to client workspaces.

CREATES
  client_invoices   one invoice an admin issued to one client workspace, and
                    whether it was paid or voided

WHY A TABLE. Client invoices are made by hand, outside Vectorae, and until now
nothing recorded that one had been issued or paid -- so "which clients still
need an invoice for March" and "which invoices are overdue" had no answer.
The Stripe pay-per-meeting path (billable_meetings) bills USER accounts, not an
agency's clients, and is untouched.

Additive only: a new table, no change to any existing row.

DOWNGRADE drops the table (and the invoice history in it).

Revision ID: 0108_client_invoices
Revises: 0107_bulk_import_ts_defaults
"""

import sqlalchemy as sa
from alembic import op

revision = "0108_client_invoices"
down_revision = "0107_bulk_import_ts_defaults"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client_invoices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("client_workspace_id", sa.Uuid(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("meetings_count", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False,
                  server_default=sa.text("'issued'")),
        sa.Column("reference", sa.String(length=100), nullable=True),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("issued_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("paid_recorded_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("voided_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_client_invoices"),
        sa.ForeignKeyConstraint(["client_workspace_id"], ["client_workspaces.id"],
                                ondelete="CASCADE",
                                name="fk_client_invoices_client_workspace_id_client_workspaces"),
        sa.ForeignKeyConstraint(["issued_by_user_id"], ["users.id"], ondelete="SET NULL",
                                name="fk_client_invoices_issued_by_user_id_users"),
        sa.ForeignKeyConstraint(["paid_recorded_by_user_id"], ["users.id"],
                                ondelete="SET NULL",
                                name="fk_client_invoices_paid_recorded_by_user_id_users"),
        sa.ForeignKeyConstraint(["voided_by_user_id"], ["users.id"], ondelete="SET NULL",
                                name="fk_client_invoices_voided_by_user_id_users"),
    )
    op.create_index("ix_client_invoices_client_workspace_id", "client_invoices",
                    ["client_workspace_id"])
    op.create_index("ix_client_invoices_client_period", "client_invoices",
                    ["client_workspace_id", "period_start"])


def downgrade() -> None:
    op.drop_index("ix_client_invoices_client_period", table_name="client_invoices")
    op.drop_index("ix_client_invoices_client_workspace_id", table_name="client_invoices")
    op.drop_table("client_invoices")
