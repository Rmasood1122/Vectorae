"""Add `workspace_members.can_manage_sequences`.

WHY (docs/features/sequence-permissions.md). Only `owner` and `manager`
workspace roles may create, edit, delete, launch or enroll leads into a
sequence; `sdr` and `viewer` could not do any of this unless an owner or
manager explicitly grants them the ability, per-member. This column holds
that grant. One boolean, NOT NULL, DEFAULT false: every existing member
(including every existing owner and manager row, for whom the column is
never consulted -- their role alone already grants it) starts with no extra
grant, which changes nothing until someone uses the new permission UI.

DOWNGRADE drops the column. Every grant is lost; sdr/viewer members who had
it return to being blocked from handling sequences, exactly as before this
migration.

Revision ID: 0132_workspace_member_sequence_permission
Revises: 0131_lead_first_verified_at
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0132_workspace_member_sequence_permission"
down_revision = "0131_lead_first_verified_at"
branch_labels = None
depends_on = None

_TABLE = "workspace_members"
_COLUMN = "can_manage_sequences"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column(
        _COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column(_TABLE, _COLUMN)
