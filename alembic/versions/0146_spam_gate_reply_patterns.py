"""messages.spam_*: the spam gate's result; reply_pattern_runs: weekly readings

Every new column is nullable and NULL on every existing row ("never checked").
Specs: docs/features/spam-gate.md, docs/features/reply-patterns.md.

Revision ID: 0146_spam_gate_reply_patterns
Revises: 0145_growth_cold_callers
Create Date: 2026-12-24
"""

import sqlalchemy as sa
from alembic import op

revision = "0146_spam_gate_reply_patterns"
down_revision = "0145_growth_cold_callers"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("spam_tagged", sa.Boolean()),
    ("spam_verdict", sa.String(10)),
    ("spam_score", sa.Float()),
    ("spam_reasons_json", sa.JSON()),
    ("spam_checked_at", sa.DateTime(timezone=True)),
)


def upgrade() -> None:
    for name, kind in _COLUMNS:
        op.add_column("messages", sa.Column(name, kind, nullable=True))
    op.create_table(
        "reply_pattern_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("emails", sa.Integer(), nullable=False),
        sa.Column("replies", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("findings_json", sa.JSON(), nullable=True),
        sa.Column("lift_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    op.create_index("ix_reply_pattern_runs_user_created", "reply_pattern_runs",
                    ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_reply_pattern_runs_user_created", table_name="reply_pattern_runs")
    op.drop_table("reply_pattern_runs")
    for name, _kind in reversed(_COLUMNS):
        op.drop_column("messages", name)
