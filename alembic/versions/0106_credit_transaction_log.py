"""Create credit_transaction_log -- the model existed, no migration did.

WHAT HAPPENED. CreditTransactionLog (app/db/models.py) was added with the
pay-per-meeting credit feature, and the GDPR account export
(app/services/account_export.py) and erasure (app/services/account_erasure.py)
were taught to read and delete it -- but no migration ever created the table.
On PostgreSQL every export and every erasure therefore raised
`relation "credit_transaction_log" does not exist`: a data-subject access or
erasure request could not be completed. verify-backend-postgres has been red
on exactly that (tests/integration/test_account_export_pg.py,
test_gdpr_erasure_pg.py).

THE FIX. Create the table exactly as the model declares it: user_id FK to
users ON DELETE CASCADE (erasure), the user_id index and the (user_id,
created_at) index, names from the metadata naming convention. Skipped when the
table already exists (a database built with create_all).

DOWNGRADE drops the table.

Revision ID: 0106_credit_transaction_log
Revises: 0105_ppm_credits_columns_repair
"""

import sqlalchemy as sa
from alembic import op

revision = "0106_credit_transaction_log"
down_revision = "0105_ppm_credits_columns_repair"
branch_labels = None
depends_on = None

TABLE = "credit_transaction_log"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("transaction_type", sa.String(20), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("old_limit_cents", sa.BigInteger(), nullable=True),
        sa.Column("new_limit_cents", sa.BigInteger(), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("reference_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_credit_transaction_log"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE",
                                name="fk_credit_transaction_log_user_id_users"),
    )
    op.create_index("ix_credit_transaction_log_user_id", TABLE, ["user_id"])
    op.create_index("ix_credit_transaction_user_ts", TABLE, ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_credit_transaction_user_ts", table_name=TABLE)
    op.drop_index("ix_credit_transaction_log_user_id", table_name=TABLE)
    op.drop_table(TABLE)
