"""linkedin_network_messages: put product_id in the unique key (GAP-LI-12)

The table carried UniqueConstraint("user_id", "connection_id") while
product_id sat beside it as a NOT NULL column outside the key, so one
connection could hold exactly one message row across every product a user
sells. A LinkedIn connection is a PERSON, not a campaign.

Revision ID: 0140_linkedin_msg_product_key
Revises: 0139_sequence_pause
Create Date: 2026-12-17
"""

from alembic import op

revision = "0140_linkedin_msg_product_key"
down_revision = "0139_sequence_pause"
branch_labels = None
depends_on = None

_TABLE = "linkedin_network_messages"
_OLD = "uq_linkedin_msg_user_conn"
_NEW = "uq_linkedin_msg_user_conn_product"


def upgrade() -> None:
    # batch_alter_table: SQLite cannot drop a constraint in place, and the
    # offline suite runs on SQLite (R-G6). naming_convention is passed so the
    # batch copy can resolve the existing constraint by name on SQLite, which
    # does not record one.
    with op.batch_alter_table(
        _TABLE, naming_convention={"uq": "uq_%(table_name)s_%(column_0_name)s"}
    ) as batch:
        batch.drop_constraint(_OLD, type_="unique")
        batch.create_unique_constraint(
            _NEW, ["user_id", "connection_id", "product_id"])


def downgrade() -> None:
    # Narrowing the key back can collide: any user who, after the upgrade,
    # holds two rows for one connection under different products would break
    # the old constraint. Those extra rows are deleted, keeping the OLDEST per
    # (user_id, connection_id) -- the row that existed before this migration,
    # and the only one the old schema could represent.
    op.execute(
        f"""
        DELETE FROM {_TABLE}
        WHERE EXISTS (
            SELECT 1 FROM {_TABLE} AS older
            WHERE older.user_id = {_TABLE}.user_id
              AND older.connection_id = {_TABLE}.connection_id
              AND (older.created_at < {_TABLE}.created_at
                   OR (older.created_at = {_TABLE}.created_at
                       AND older.id < {_TABLE}.id))
        )
        """
    )
    with op.batch_alter_table(
        _TABLE, naming_convention={"uq": "uq_%(table_name)s_%(column_0_name)s"}
    ) as batch:
        batch.drop_constraint(_NEW, type_="unique")
        batch.create_unique_constraint(_OLD, ["user_id", "connection_id"])
