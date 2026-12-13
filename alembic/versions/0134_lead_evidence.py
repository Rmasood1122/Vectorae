"""Add `lead_evidence`: dated, sourced observations about one lead.

WHY (docs/features/run-pipeline-v2-lead-evidence.md). Nothing recorded WHEN a
problem was observed or WHO says so, so a problem found three years ago and
long since fixed could not be told from one found this morning. Both columns
are NOT NULL here, because a row missing either reads as evidence and is not.

WHY NOT `leads.enrichment_json`. The lead stages rewrite that blob wholesale,
so one stage's write erases another's (MEMORY M-52). A row in its own table
cannot be overwritten by a stage that knows nothing about it.

`pipeline_run_id` is ON DELETE SET NULL: deleting a run must not delete what
it observed. `lead_id` is CASCADE, which is how the row goes when the lead
does; the lead-level GDPR erasure deletes it explicitly as well, because
`db.delete(obj)` does not honour CASCADE (MEMORY M-50) -- see
account_erasure.LEAD_SCRUB.

DOWNGRADE drops the table. Every observation is lost, with no way to recover
the dates: the pages and records they came from are not stored.

Revision ID: 0134_lead_evidence
Revises: 0133_pipeline_run_record
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0134_lead_evidence"
down_revision = "0133_pipeline_run_record"
branch_labels = None
depends_on = None

_TABLE = "lead_evidence"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("lead_id", sa.Uuid(), nullable=False),
        sa.Column("pipeline_run_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("source", sa.String(length=60), nullable=False),
        sa.Column("source_ref", sa.Text(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("fixed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("detail_json", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["lead_id"], ["leads.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["pipeline_run_id"], ["pipeline_runs.id"],
                                ondelete="SET NULL"),
        sa.UniqueConstraint("lead_id", "kind", "source", "observed_at",
                            name="uq_lead_evidence_observation"),
    )
    op.create_index(f"ix_{_TABLE}_lead_id", _TABLE, ["lead_id"])
    op.create_index("ix_lead_evidence_lead_observed", _TABLE, ["lead_id", "observed_at"])


def downgrade() -> None:
    op.drop_index("ix_lead_evidence_lead_observed", table_name=_TABLE)
    op.drop_index(f"ix_{_TABLE}_lead_id", table_name=_TABLE)
    op.drop_table(_TABLE)
