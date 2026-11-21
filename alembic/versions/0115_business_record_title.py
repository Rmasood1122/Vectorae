"""Add business_records.title -- the contact's role, where the source gives one.

WHY. #282 made a non-empty Lead.title a precondition of an automatic
VERIFIED, and VERIFIED is the send gate (sequence_engine.ENROLLABLE_STATUSES
is exactly {VERIFIED}). The dataset path had nowhere to put a title, so every
dataset lead held at FLAGGED and nothing from that source could be mailed.

Schema only, and nullable: no data is read or written here. Rows imported
before this column existed keep their title inside raw_json; recovering it is
a separate, dry-run-first step (scripts/backfill_business_record_title.py),
not a migration, so a 1M-row dataset does not rewrite itself inside a DDL
transaction and the data change stays a founder decision (R-S7).

CHAIN NOTE. This was written on 0114_send_approval_pre_auth, as were
0115_linkedin_connection_email (#283) and 0115_autopilot_channel_mode (#288).
All three merged, leaving three alembic heads and a production API that
crash-looped on `alembic upgrade head`. The chain is now linear --
0114 -> linkedin_connection_email -> business_record_title ->
autopilot_channel_mode, the order they merged -- because a merge revision
cannot work here: verify.yml runs `alembic downgrade -1`, which is
structurally ambiguous from a merge point. Founder decision 2026-11-21
(GAP-OPS-03).

Revision ID: 0115_business_record_title
Revises: 0115_linkedin_connection_email
"""

import sqlalchemy as sa
from alembic import op

revision = "0115_business_record_title"
down_revision = "0115_linkedin_connection_email"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("business_records",
                  sa.Column("title", sa.String(length=200), nullable=True))


def downgrade() -> None:
    op.drop_column("business_records", "title")
