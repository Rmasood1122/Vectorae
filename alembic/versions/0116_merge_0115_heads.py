"""Rejoin the three 0115 heads into one chain.

WHY THIS EXISTS. Three branches each added a migration whose down_revision is
"0114_send_approval_pre_auth", and all three merged to master:

    0115_autopilot_channel_mode      (#288)  autopilot_launches.channel_mode
    0115_business_record_title       (#287)  business_records.title
    0115_linkedin_connection_email   (#283)  linkedin_connections.email

Nothing detected it, because each one is a single head on its own branch and
the fork only exists once they are all present. `alembic heads` then reports
three, `alembic upgrade head` refuses with "Multiple head revisions are
present", and the API entrypoint runs migrations on boot -- so the next deploy
would have failed partway rather than at a gate.

WHY A MERGE REVISION AND NOT A RE-CHAIN. R-C5 forbids editing a migration that
is already on master, which rules out repointing two of the three
down_revisions. A merge revision is the only legal fix, and it is also the
right one: all three are additive columns on three different tables
(autopilot_launches, business_records, linkedin_connections) with working
downgrades, so they commute and no ordering between them matters.

This revision changes no schema itself. It only states that the three
branches are joined, which is why upgrade() and downgrade() are empty -- the
work is in the three parents, and downgrading past this point unwinds them
individually.

Revision ID: 0116_merge_0115_heads
Revises: 0115_autopilot_channel_mode, 0115_business_record_title,
         0115_linkedin_connection_email
"""

from __future__ import annotations

revision = "0116_merge_0115_heads"
# KEEP THIS ON ONE LINE. Three tests (test_send_approval_pre_auth,
# test_custom_smtp_accounts, test_business_dataset_migration) find the chain's
# head with their own line regex, `^down_revision\s*=\s*(.+)$`, and pull the
# parents out of that single captured line. Split across lines, they see this
# revision as parentless and the three 0115s as unparented, and report FOUR
# heads where alembic reports one. Reported as an out-of-scope discovery: the
# authoritative check is alembic's ScriptDirectory (.github/workflows/verify.yml
# does it that way), and those three guards should use it instead of a regex.
down_revision = ("0115_autopilot_channel_mode", "0115_business_record_title", "0115_linkedin_connection_email")  # noqa: E501
branch_labels = None
depends_on = None


def upgrade() -> None:
    """No-op: a merge revision joins branches, it does not change schema."""


def downgrade() -> None:
    """No-op: the three parents own their own downgrades."""
