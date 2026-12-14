"""`users.cold_calling_allowed`: an administrator's per-account grant of the
phone channel to a Growth account (docs/features/cold-calling-access.md).

WHY A COLUMN. Scale's plan carries the phone channel; Growth's does not. The
founder's rule of 2026-12-14 is that an administrator may allow calling for
NAMED Growth accounts, so the grant belongs to the account, not to the plan
table. `app.core.plans.check_channel` reads it, and only for Growth.

NOT NULL with a server default of false: every existing account, and every
account created by a path that does not name the column, is not allowed.
The column switches nothing on by itself -- calling stays off deployment-wide
(`phone_calling_enabled`) and consent-only (`phone_require_consent`).

DOWNGRADE drops the column. Which Growth accounts had been allowed is lost;
the `security_audit_events` rows that recorded each grant are kept.

Revision ID: 0136_user_cold_calling_allowed
Revises: 0135_run_pipeline_v2_wiring
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0136_user_cold_calling_allowed"
down_revision = "0135_run_pipeline_v2_wiring"
branch_labels = None
depends_on = None

_COLUMN = "cold_calling_allowed"


def upgrade() -> None:
    op.add_column("users", sa.Column(_COLUMN, sa.Boolean(), nullable=False,
                                     server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("users", _COLUMN)
