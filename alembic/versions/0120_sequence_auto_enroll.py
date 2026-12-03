"""Add sequences.auto_enroll and the stored lawful-basis confirmation for it.

A "standing" sequence: once a person switches auto_enroll on (and confirms the
standing lawful-basis text), every newly verified lead of the strategy is
enrolled into it when its batch finalizes -- no per-batch click. See
docs/features/standing-sequence.md and app/services/standing_enrollment.py.

The four auto_enroll_* confirmation columns mirror autopilot_launches
(migration 0087): who confirmed, when, the text version AND the exact text.
Enrolment refuses unless the stored version equals the current one, so a
changed text stops auto-enrolment until a person confirms again.

Additive and backward compatible: auto_enroll is NOT NULL with a constant
server default (false -- no rewrite on PostgreSQL >= 11, and every existing
sequence reads "off"); the confirmation columns are nullable. The code
running before this migration never reads any of them.

Revision ID: 0120_sequence_auto_enroll
Revises: 0119_microsoft365_accounts
"""

import sqlalchemy as sa

from alembic import op

revision = "0120_sequence_auto_enroll"
down_revision = "0119_microsoft365_accounts"
branch_labels = None
depends_on = None

FK_NAME = "fk_sequences_auto_enroll_confirmed_by_user_id_users"


def upgrade() -> None:
    with op.batch_alter_table("sequences") as batch:
        batch.add_column(sa.Column("auto_enroll", sa.Boolean(), nullable=False,
                                   server_default=sa.false()))
        batch.add_column(sa.Column("auto_enroll_confirmed_by_user_id", sa.Uuid(),
                                   nullable=True))
        batch.add_column(sa.Column("auto_enroll_confirmed_at",
                                   sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("auto_enroll_text_version", sa.String(length=60),
                                   nullable=True))
        batch.add_column(sa.Column("auto_enroll_confirmed_text", sa.Text(), nullable=True))
        batch.create_foreign_key(FK_NAME, "users", ["auto_enroll_confirmed_by_user_id"],
                                 ["id"], ondelete="SET NULL")


def downgrade() -> None:
    with op.batch_alter_table("sequences") as batch:
        batch.drop_constraint(FK_NAME, type_="foreignkey")
        batch.drop_column("auto_enroll_confirmed_text")
        batch.drop_column("auto_enroll_text_version")
        batch.drop_column("auto_enroll_confirmed_at")
        batch.drop_column("auto_enroll_confirmed_by_user_id")
        batch.drop_column("auto_enroll")
