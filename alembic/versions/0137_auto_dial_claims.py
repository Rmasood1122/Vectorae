"""`auto_dial_claims`: the automatic dialler's claim on a lead
(docs/features/auto-dialler.md).

WHY A TABLE. The dialler must never dial one lead twice. A claim has to be on
record BEFORE the provider is asked to dial (a worker killed mid-sweep must
not redial, MEMORY M-110), and it has to be arbitrated by the DATABASE: during
a deploy two beat processes overlap (M-37) and two sweeps can read the same
lead as free. `lead_id` is unique, so the second insert is refused. The
`calls` row cannot serve: it is written after the script is, and a model call
sits between "chosen" and "written".

One row per lead, ever. No phone, name or address: ids, a status, a count and
two timestamps.

DOWNGRADE drops the table. Which leads the dialler had already called is then
known only from `calls`; the dialler also refuses a lead with an earlier
call, so a downgrade followed by an upgrade does not make it redial a lead
whose call row exists, but a claim that never became a call row (a killed
worker, an unknown outcome before the row) is forgotten.

Revision ID: 0137_auto_dial_claims
Revises: 0136_user_cold_calling_allowed
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0137_auto_dial_claims"
down_revision = "0136_user_cold_calling_allowed"
branch_labels = None
depends_on = None

_TABLE = "auto_dial_claims"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lead_id", sa.Uuid(),
                  sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("call_id", sa.Uuid(),
                  sa.ForeignKey("calls.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("reason", sa.String(60), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("lead_id", name="uq_auto_dial_claims_lead"),
    )
    op.create_index("ix_auto_dial_claims_owner_id", _TABLE, ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_auto_dial_claims_owner_id", table_name=_TABLE)
    op.drop_table(_TABLE)
