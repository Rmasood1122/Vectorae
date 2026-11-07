"""bulk_imports / bulk_import_rows: give created_at and updated_at their
server default, as the model (TimestampMixin) declares.

0104 created both columns NOT NULL with no default, while the ORM relies on
the database default (server_default=now()) and never sends a value. Every
insert into either table therefore failed with NotNullViolation -- found by
the GDPR erasure suite on PostgreSQL once 0106 let it get that far. 0104 is
already applied in production, so the fix is a new revision. Re-setting an
existing default is harmless, so this is safe on any database.

DOWNGRADE removes the defaults again.

Revision ID: 0107_bulk_import_ts_defaults
Revises: 0106_credit_transaction_log
"""

import sqlalchemy as sa
from alembic import op

revision = "0107_bulk_import_ts_defaults"
down_revision = "0106_credit_transaction_log"
branch_labels = None
depends_on = None

TABLES = ("bulk_imports", "bulk_import_rows")
COLUMNS = ("created_at", "updated_at")


def upgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            for column in COLUMNS:
                batch.alter_column(column, existing_type=sa.DateTime(timezone=True),
                                   existing_nullable=False, server_default=sa.func.now())


def downgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            for column in COLUMNS:
                batch.alter_column(column, existing_type=sa.DateTime(timezone=True),
                                   existing_nullable=False, server_default=None)
