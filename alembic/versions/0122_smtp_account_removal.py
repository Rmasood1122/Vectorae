"""Let a removed custom SMTP mailbox keep its row and lose its password.

WHY (GAP-OUT-15, founder decision 2026-12-03). `DELETE /smtp-accounts/{id}`
only set `is_active = false`, so a mailbox its owner had removed still held its
encrypted password, was listed back to the owner and could be switched on
again. The row cannot simply be deleted: history names a mailbox by the string
`messages.sender_ref = "smtp:<id>"`, and no analytics may be lost.

So removal now ERASES the credential and marks the row
(app/services/custom_smtp_service.py remove_account,
docs/features/inactive-mailboxes.md). That needs three things here:

* `smtp_password_ciphertext` becomes NULLABLE (it was NOT NULL since 0113);
* `removed_at` -- when the mailbox was removed; NULL means "not removed";
* `removed_by_user_id` -- who removed it (ON DELETE SET NULL, so erasing that
  person's account leaves the row and drops the name).

NO DATA IS CHANGED. Rows that were already inactive keep their password and a
NULL `removed_at`: one boolean covered a removal, a pause and a rejected login,
and nothing on record says which a given row was.

Backward compatible with the code running before it (the worker runs the old
code until it is redeployed): that code never reads the two new columns and
never writes NULL to the password.

DOWNGRADE. A removed mailbox has no password left, and NOT NULL cannot be
restored over a NULL. The downgrade therefore writes an EMPTY STRING into those
rows first -- not a credential: it decrypts to nothing, so the mailbox fails
closed as "credential decrypt failed" -- and then drops the two columns, which
loses the record of which mailboxes were removed.

Revision ID: 0122_smtp_account_removal
Revises: 0121_account_address_timezone
"""

import sqlalchemy as sa

from alembic import op

revision = "0122_smtp_account_removal"
down_revision = "0121_account_address_timezone"
branch_labels = None
depends_on = None

TABLE = "custom_smtp_accounts"
FK_NAME = "fk_custom_smtp_accounts_removed_by_user_id_users"


def upgrade() -> None:
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("smtp_password_ciphertext", existing_type=sa.Text(),
                           nullable=True)
        batch.add_column(sa.Column("removed_at", sa.DateTime(timezone=True),
                                   nullable=True))
        batch.add_column(sa.Column("removed_by_user_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(FK_NAME, "users", ["removed_by_user_id"], ["id"],
                                 ondelete="SET NULL")


def downgrade() -> None:
    op.execute(sa.text(
        f"UPDATE {TABLE} SET smtp_password_ciphertext = '' "
        "WHERE smtp_password_ciphertext IS NULL"))
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint(FK_NAME, type_="foreignkey")
        batch.drop_column("removed_by_user_id")
        batch.drop_column("removed_at")
        batch.alter_column("smtp_password_ciphertext", existing_type=sa.Text(),
                           nullable=False)
