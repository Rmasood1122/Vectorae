"""Add the two tables behind the daily call sheet.

WHY (docs/features/daily-call-sheet.md, "Delivery"): the call sheet is mailed
once a day and lists each lead once. Nothing in the schema could say "today's
sheet has been claimed" or "this lead has been listed".

* `call_sheet_runs` -- one row per account per date. The unique pair
  (owner_id, run_date) is the daily job's ONLY lock: the row is inserted and
  committed before any mail is sent, so a second run on the same date -- a
  second beat during a deploy, a redelivered task -- fails the insert and
  sends nothing. `result_json` holds counts only.
* `call_sheet_items` -- one row per account per lead that has been listed:
  the date it was first listed and whether its phone was shown. A lead listed
  with its phone hidden is listed once more when its state is cleared.

Neither table stores a phone, an address, a name or a recipient.

NEW TABLES ONLY: no existing table or row is touched, so the code running
before this migration is unaffected, and the feature stays off until
CALL_SHEET_ENABLED is set.

DOWNGRADE drops both tables. That forgets which leads were listed: with the
feature on, the next sheet after an upgrade lists every qualifying lead again.

Revision ID: 0126_call_sheet
Revises: 0125_strategy_auto_run_schedule
"""

import sqlalchemy as sa

from alembic import op

revision = "0126_call_sheet"
down_revision = "0125_strategy_auto_run_schedule"
branch_labels = None
depends_on = None


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def _owner() -> sa.Column:
    return sa.Column("owner_id", sa.Uuid(),
                     sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "call_sheet_runs",
        _id(), _owner(),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("owner_id", "run_date", name="uq_call_sheet_runs_owner_date"),
    )
    op.create_index("ix_call_sheet_runs_owner_id", "call_sheet_runs", ["owner_id"])

    op.create_table(
        "call_sheet_items",
        _id(), _owner(),
        sa.Column("lead_id", sa.Uuid(),
                  sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("first_sent_on", sa.Date(), nullable=False),
        sa.Column("phone_shown", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("phone_shown_on", sa.Date(), nullable=True),
        sa.UniqueConstraint("owner_id", "lead_id", name="uq_call_sheet_items_owner_lead"),
    )
    op.create_index("ix_call_sheet_items_owner_id", "call_sheet_items", ["owner_id"])
    op.create_index("ix_call_sheet_items_lead_id", "call_sheet_items", ["lead_id"])


def downgrade() -> None:
    op.drop_index("ix_call_sheet_items_lead_id", table_name="call_sheet_items")
    op.drop_index("ix_call_sheet_items_owner_id", table_name="call_sheet_items")
    op.drop_table("call_sheet_items")
    op.drop_index("ix_call_sheet_runs_owner_id", table_name="call_sheet_runs")
    op.drop_table("call_sheet_runs")
