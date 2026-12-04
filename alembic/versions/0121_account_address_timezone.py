"""Add a postal address to users and client_workspaces, and users.timezone.

Founder requirements 2026-12-03: sign-up asks for the postal address the
email footer prints, and for the account's time zone (GAP-OPS-04, GAP-OUT-12;
docs/features/account-address-timezone.md).

* users.address_* / client_workspaces.address_* -- a structured postal
  address. The footer line is built from it by
  app/services/account_profile.py: the campaign's client first, then the
  account, then the deployment-wide SENDER_IDENTITY string.
* users.timezone -- an IANA zone name. Read first by
  daily_send_approval.account_timezone, ahead of the calendar row.

Additive and backward compatible: every column is NULLABLE with no default
and NOTHING is backfilled, so every existing account and client reads "not
set" and keeps the deployment footer and its present timezone resolution.
The code running before this migration never reads any of them. Adding a
nullable column takes no table rewrite on PostgreSQL.

Revision ID: 0121_account_address_timezone
Revises: 0120_sequence_auto_enroll
"""

import sqlalchemy as sa

from alembic import op

revision = "0121_account_address_timezone"
down_revision = "0120_sequence_auto_enroll"
branch_labels = None
depends_on = None

#: (column, length). The lengths match app/db/models.py and the caps in
#: app/services/account_profile.py (LIMITS).
ADDRESS_COLUMNS = (
    ("address_line1", 120),
    ("address_line2", 120),
    ("address_city", 80),
    ("address_region", 80),
    ("address_postal_code", 20),
    ("address_country", 2),
)
TIMEZONE_COLUMN = ("timezone", 64)
TABLES = {
    "users": ADDRESS_COLUMNS + (TIMEZONE_COLUMN,),
    "client_workspaces": ADDRESS_COLUMNS,
}


def upgrade() -> None:
    for table, columns in TABLES.items():
        with op.batch_alter_table(table) as batch:
            for name, length in columns:
                batch.add_column(sa.Column(name, sa.String(length), nullable=True))


def downgrade() -> None:
    for table, columns in reversed(list(TABLES.items())):
        with op.batch_alter_table(table) as batch:
            for name, _length in reversed(columns):
                batch.drop_column(name)
