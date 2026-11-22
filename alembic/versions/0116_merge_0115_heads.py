"""Close the chain after the three 0115 revisions.

WHY THIS EXISTS. Three branches each added a migration whose down_revision was
"0114_send_approval_pre_auth", and all three merged to master:

    0115_linkedin_connection_email   (#283)  linkedin_connections.email
    0115_business_record_title       (#287)  business_records.title
    0115_autopilot_channel_mode      (#288)  autopilot_launches.channel_mode

Nothing detected it, because each is a single head on its own branch and the
fork only exists once all three are present. `alembic heads` then reported
three, `alembic upgrade head` refuses with "Multiple head revisions are
present", and the API entrypoint runs migrations on boot -- so production
crash-looped.

WHY NOT A MERGE REVISION, WHICH IS WHAT THIS ORIGINALLY WAS. A merge revision
joins the branches and `upgrade head` works, but .github/workflows/verify.yml
runs `alembic downgrade -1`, and from a merge point alembic cannot pick a
parent: "Ambiguous walk". That workflow is sealed (R-G1), so a merge revision
is simply not usable in this repository. The three 0115s were therefore
re-pointed into a LINE under the founder's R-C5 exception of 2026-11-21:

    0114 -> linkedin_connection_email -> business_record_title
         -> autopilot_channel_mode -> this revision

This revision kept its original three-parent down_revision for a while after
that re-chaining, which left two revisions claimed as a parent by two
migrations each -- a fork. `alembic heads` still reported ONE head, so the
quick gate passed, while
tests/test_crm_migration.py::test_the_revision_chain_stays_linear failed and
the downgrade stayed ambiguous. It now has the single parent at the tip of
the line.

Kept rather than deleted because production is already stamped at this
revision id; removing it would leave that database pointing at a revision
alembic no longer knows. Changing its parent is safe for the same reason the
id matters: the id did not change, and this revision does no schema work at
all -- upgrade() and downgrade() are empty, the work is in the parents.

Revision ID: 0116_merge_0115_heads
Revises: 0115_autopilot_channel_mode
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
# SINGLE parent, not the original three. The three 0115 revisions were
# re-pointed into a LINE (0114 -> linkedin_connection_email ->
# business_record_title -> autopilot_channel_mode) under the founder's R-C5
# exception of 2026-11-21, but this merge revision kept claiming all three as
# parents. That left two of them claimed by two migrations each, which forks
# the chain: `alembic heads` still reported one head, so quick_gate passed,
# while tests/test_crm_migration.py::test_the_revision_chain_stays_linear
# failed and `alembic downgrade -1` from here stayed an Ambiguous walk -- the
# exact thing verify.yml runs. Pointing at the tip of the line makes the
# whole chain linear and the downgrade well defined.
#
# Safe to change in place: this revision is a NO-OP (both upgrade and
# downgrade are empty), and its revision id is unchanged, so a database
# already stamped at 0116_merge_0115_heads -- production is -- stays
# correctly stamped and needs nothing.
down_revision = "0115_autopilot_channel_mode"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """No-op: a merge revision joins branches, it does not change schema."""


def downgrade() -> None:
    """No-op: the three parents own their own downgrades."""
