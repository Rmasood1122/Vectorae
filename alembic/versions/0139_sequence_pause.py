"""`sequences.paused_from_status`: the status a paused sequence returns to
when it is resumed (docs/features/sequence-pause.md).

WHY. `STOPPED_SEQUENCE_STATUSES` has gated PAUSED since GAP-LV-08, but until
now nothing in `app/`, `scripts/` or `frontend/src` ever WROTE
`SequenceStatus.PAUSED`: the gate was honoured and unreachable (GAP-LV-15).
The only automatic writer of a stopped status is `end_expired_campaigns`,
which writes COMPLETED and is deliberately one-way. So a single cadence could
not be stopped at all -- the choices were `pause_campaign` (the whole
strategy's sending) or `delete_sequence` (refused once anything was sent),
and the delete refusal says "Pause it instead" of a control that did not
exist.

WHY A COLUMN AND NOT "RESUME ALWAYS GOES TO ACTIVE". Three statuses can be
paused -- DRAFT, PENDING_APPROVAL and ACTIVE -- and resuming any of them to
ACTIVE would be a privilege escalation, not a restore: PENDING_APPROVAL means
an SDR asked to launch and a manager has NOT approved yet, so
pause-then-resume would hand anyone who can pause a route around the approval
gate (`app/api/sequences.py` approve). DRAFT would likewise skip
`sequence_launch.launch_checks`. The prior status is therefore recorded and
put back verbatim.

NULL means "not paused" and is the state of every existing row. The value is
a `SequenceStatus` value (draft | pending_approval | active), String(32) to
match the status column's own VARCHAR(32) backing, so no enum type changes.

DOWNGRADE drops the column. A sequence paused before the downgrade stays
PAUSED and loses the status it would have returned to; resuming it after that
is a manual status decision.

Revision ID: 0139_sequence_pause
Revises: 0138_smtp_sent_copy
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0139_sequence_pause"
down_revision = "0138_smtp_sent_copy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sequences",
        sa.Column("paused_from_status", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("sequences", "paused_from_status")
