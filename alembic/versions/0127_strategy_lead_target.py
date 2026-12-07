"""Add `strategies.monthly_lead_target`.

WHY (docs/features/monthly-lead-target.md). The daily discovery job sources a
fixed number of leads per active strategy and an owner had no way to ask for
a given number in a month. This column holds that number; the discovery job
spreads its batches over the days left in the month toward it, inside the
plan's lead limit and the account's spend cap.

One column, NULLABLE, no default and no backfill. NULL means "no target",
which is every strategy that exists: with NULL the discovery job behaves
exactly as it did before this migration. Nothing paces while the deployment
setting `lead_target_enabled` is off, whatever the column holds.

The code running before this migration never reads the column, so the old
API and worker are unaffected while a deploy is in progress.

DOWNGRADE drops the column. Every stored target is lost and the discovery
job returns to its fixed size; no lead and no batch is touched.

Revision ID: 0127_strategy_lead_target
Revises: 0126_call_sheet
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0127_strategy_lead_target"
down_revision = "0126_call_sheet"
branch_labels = None
depends_on = None

_TABLE = "strategies"
_COLUMN = "monthly_lead_target"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column(_COLUMN, sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column(_TABLE, _COLUMN)
