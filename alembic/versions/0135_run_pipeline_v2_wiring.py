"""Run Pipeline v2 wiring: `pipeline_claims`, and three record columns on `leads`.

WHY `pipeline_claims`. Several v2 jobs must happen ONCE -- the kickoff mail of
a run, one weekly update per week, one send-health report per week, one audit
per period -- and each must be recorded BEFORE the thing is done, in its own
commit, so a worker killed after the mail does not mail again (MEMORY M-110).
One generic table, (scope, scope_id, key) UNIQUE: the database arbitrates two
workers claiming the same thing, and the loser is told so. It holds ids and
short keys; never a name, an address or a message.

WHY COLUMNS ON `leads` AND NOT KEYS IN `enrichment_json`. The lead stages
rewrite that blob wholesale, so one stage's write erases another's (MEMORY
M-52). Each of these is written by exactly one stage:
  `scoring_gate_json`       the rule-by-rule gate breakdown
  `gate_verification_json`  the verifier's answer about that breakdown
  `pain_freshness_json`     the pain-freshness verdict for the lead
All three are nullable JSON with no default: NULL = never evaluated (every
existing row, and every row while the flags are off).

DOWNGRADE drops the three columns and the table. What they held is lost; all
of it can be recomputed by running the stages again, except the claims -- a
downgrade followed by an upgrade forgets which mails were sent, so the first
sweep after it may send one again.

Revision ID: 0135_run_pipeline_v2_wiring
Revises: 0134_lead_evidence
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0135_run_pipeline_v2_wiring"
down_revision = "0134_lead_evidence"
branch_labels = None
depends_on = None

_TABLE = "pipeline_claims"
_LEAD_COLUMNS = ("scoring_gate_json", "gate_verification_json", "pain_freshness_json")


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scope", sa.String(length=40), nullable=False),
        sa.Column("scope_id", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=60), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("scope", "scope_id", "key", name="uq_pipeline_claims_once"),
    )
    for name in _LEAD_COLUMNS:
        op.add_column("leads", sa.Column(name, sa.JSON(), nullable=True))


def downgrade() -> None:
    for name in reversed(_LEAD_COLUMNS):
        op.drop_column("leads", name)
    op.drop_table(_TABLE)
