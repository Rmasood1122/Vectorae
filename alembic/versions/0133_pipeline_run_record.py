"""Add `pipeline_runs`: one record per Run Pipeline.

WHY (docs/features/run-pipeline-v2-orchestrator.md). A run had no identity:
nothing could say that a lead, a message or a notification belonged to the run
that produced it, and a run that died left nothing behind. This table gives a
run an id, a start time, who asked for it and how it ended.

It holds no lead data -- a strategy, an actor, timestamps, a status and
per-stage counts.

`started_by_user_id` is ON DELETE SET NULL because it is an actor column, not
the row's owner: the owner is reached through `strategy_id` (account_export
OWNERSHIP). Erasing a member must not take the strategy's own run history.

DOWNGRADE drops the table. Every run record is lost; nothing else reads it, so
the pipeline itself is unaffected.

Revision ID: 0133_pipeline_run_record
Revises: 0132_member_seq_permission
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0133_pipeline_run_record"
down_revision = "0132_member_seq_permission"
branch_labels = None
depends_on = None

_TABLE = "pipeline_runs"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("strategy_id", sa.Uuid(), nullable=False),
        sa.Column("started_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("trigger_source", sa.String(length=20), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary_json", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["strategy_id"], ["strategies.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["started_by_user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index(f"ix_{_TABLE}_strategy_id", _TABLE, ["strategy_id"])
    op.create_index(f"ix_{_TABLE}_started_by_user_id", _TABLE, ["started_by_user_id"])


def downgrade() -> None:
    op.drop_index(f"ix_{_TABLE}_started_by_user_id", table_name=_TABLE)
    op.drop_index(f"ix_{_TABLE}_strategy_id", table_name=_TABLE)
    op.drop_table(_TABLE)
