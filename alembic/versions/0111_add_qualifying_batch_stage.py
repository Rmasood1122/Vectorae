"""Add 'qualifying' value to lead_batches.stage VARCHAR column.

lead_batches.stage is VARCHAR(32), not a Postgres ENUM type, so no DDL
change is required — the new value is accepted by the column as soon as
Python emits it. This migration exists to record the intent and keep
alembic heads consistent.

Revision ID: 0111_add_qualifying_batch_stage
Revises: 0111_commissions
"""

import sqlalchemy as sa
from alembic import op

revision = "0111_add_qualifying_batch_stage"
# Was "0110_doctor_actions". 0111_commissions (PR #221) was merged first on
# the same parent, which left two heads and made `alembic upgrade head` fail
# on deploy. This migration is a DB no-op that never ran anywhere, so it is
# re-chained after 0111_commissions instead of adding a merge revision.
down_revision = "0111_commissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # lead_batches.stage is VARCHAR(32); the new enum value is accepted without
    # any DDL change. This migration is intentionally a no-op at the DB level.
    pass


def downgrade() -> None:
    # Move any QUALIFYING rows back to ENRICHING so the value is not orphaned.
    op.execute(
        "UPDATE lead_batches SET stage = 'enriching' WHERE stage = 'qualifying'"
    )
