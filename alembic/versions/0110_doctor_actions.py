"""Doctor: the record of every automatic repair (app/services/doctor.py).

One table, create-only:
  - doctor_actions: one row per automatic fix the Doctor applied or refused
    (e.g. a stuck research pipeline resumed). It is how the Doctor limits
    itself (at most one automatic resume per strategy per week) and what the
    owner's Doctor panel lists as "what the Doctor did".

Revision ID: 0110_doctor_actions
Revises: 0109_business_datasets
"""

import sqlalchemy as sa
from alembic import op

revision = "0110_doctor_actions"
down_revision = "0109_business_datasets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "doctor_actions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("strategy_id", sa.Uuid(), nullable=True),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("detail", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["strategy_id"], ["strategies.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_doctor_actions_user_id", "doctor_actions", ["user_id"])
    op.create_index("ix_doctor_actions_strategy_id", "doctor_actions", ["strategy_id"])
    op.create_index("ix_doctor_actions_created_at", "doctor_actions", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_doctor_actions_created_at", table_name="doctor_actions")
    op.drop_index("ix_doctor_actions_strategy_id", table_name="doctor_actions")
    op.drop_index("ix_doctor_actions_user_id", table_name="doctor_actions")
    op.drop_table("doctor_actions")
