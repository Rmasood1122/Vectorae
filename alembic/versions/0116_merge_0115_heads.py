"""Merge the three 0115 heads into one. No schema change.

WHY. Three pull requests each added a migration whose down_revision is
0114_send_approval_pre_auth, and all three merged:

    0114_send_approval_pre_auth
      |-- 0115_autopilot_channel_mode      (#288)
      |-- 0115_business_record_title       (#287)
      `-- 0115_linkedin_connection_email   (#283)

`alembic upgrade head` refuses a multi-head chain ("Multiple head revisions
are present"), and the API entrypoint runs exactly that on boot
(render.yaml, MIGRATION_DATABASE_URL), so the next deploy's migration step
would fail before the app started. R-C5 requires exactly one head.

A merge revision is the only fix available here: each of the three is
already on master, and R-C5 forbids editing a migration that has merged.
It joins them and does nothing else -- no table, column, index or data is
touched, in either direction, which is why upgrade() and downgrade() are
empty and why this file is safe to apply to a database sitting at any one
of the three heads.

Revision ID: 0116_merge_0115_heads
Revises: 0115_autopilot_channel_mode, 0115_business_record_title, 0115_linkedin_connection_email
"""

revision = "0116_merge_0115_heads"
down_revision = (
    "0115_autopilot_channel_mode",
    "0115_business_record_title",
    "0115_linkedin_connection_email",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Nothing to do: this revision exists only to join three branches."""


def downgrade() -> None:
    """Nothing to undo. Downgrading past this splits the chain back into the
    three heads it joined, which is the state it was created to end."""
