"""Shared business datasets: import once, every strategy filters it.

Two global tables (no owner column, like suppression_list):
  - business_datasets: one row per import (source URL, status, counts)
  - business_records:  the normalised businesses, filtered per strategy by
    app/integrations/business_dataset.py (lead source "dataset")

Spec: docs/features/business-dataset.md.

Revision ID: 0109_business_datasets
Revises: 0108_client_invoices
"""

import sqlalchemy as sa
from alembic import op

revision = "0109_business_datasets"
down_revision = "0108_client_invoices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "business_datasets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("source_url", sa.String(2048), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="importing"),
        sa.Column("column_mapping_json", sa.JSON(), nullable=True),
        sa.Column("rows_seen", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rows_imported", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rows_skipped", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("imported_by", sa.Uuid(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["imported_by"], ["users.id"], ondelete="SET NULL",
                                name="fk_business_datasets_imported_by_users"),
        sa.PrimaryKeyConstraint("id", name="pk_business_datasets"),
    )
    op.create_table(
        "business_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("external_key", sa.String(200), nullable=False),
        sa.Column("business_name", sa.String(300), nullable=True),
        sa.Column("contact_name", sa.String(200), nullable=True),
        sa.Column("industry", sa.String(200), nullable=True),
        sa.Column("city", sa.String(120), nullable=True),
        sa.Column("state", sa.String(60), nullable=True),
        sa.Column("county", sa.String(120), nullable=True),
        sa.Column("postal_code", sa.String(20), nullable=True),
        sa.Column("country", sa.String(60), nullable=True),
        sa.Column("phone", sa.String(50), nullable=True),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("domain", sa.String(255), nullable=True),
        sa.Column("raw_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["dataset_id"], ["business_datasets.id"], ondelete="CASCADE",
                                name="fk_business_records_dataset_id_business_datasets"),
        sa.PrimaryKeyConstraint("id", name="pk_business_records"),
        sa.UniqueConstraint("dataset_id", "external_key", name="uq_business_record_key"),
    )
    for column in ("dataset_id", "industry", "city", "state", "postal_code"):
        op.create_index(f"ix_business_records_{column}", "business_records", [column])


def downgrade() -> None:
    for column in ("postal_code", "state", "city", "industry", "dataset_id"):
        op.drop_index(f"ix_business_records_{column}", table_name="business_records")
    op.drop_table("business_records")
    op.drop_table("business_datasets")
