"""When a lead first became VERIFIED -- the one missing stage timestamp.

Click-to-first-meeting-booked is measured from rows that already exist:
`lead_batches.created_at` is the click, `leads.created_at` is arrival,
`messages.sent_at` is the first touch, and `outcomes.ts` carries the reply
and the booking. Verification was the single stage with no timestamp at
all: `leads.status` moves to `verified` and `updated_at` then moves again
on every later write, so the wait on the email verifier -- the stage most
likely to hold a lead for days -- could not be measured after the fact.

Nullable with no backfill, deliberately. The moment a lead already
verified passed that gate is not recoverable from any row, and writing
`updated_at` or `created_at` into it would manufacture a measurement.
Every existing lead therefore reads as "not measured", and the report
counts it in its sample only for the stages it does have.

Revision ID: 0131_lead_first_verified_at
Revises: 0130_workspace_domain_routing
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0131_lead_first_verified_at"
down_revision = "0130_workspace_domain_routing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "leads",
        sa.Column("first_verified_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("leads", "first_verified_at")
