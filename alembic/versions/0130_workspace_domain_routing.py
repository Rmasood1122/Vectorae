"""A branded domain's ROUTING is verified separately from its ownership.

`workspaces.domain_verified_at` recorded whichever of two unrelated checks
happened to pass first: the TXT ownership token, or a CNAME to our target.
A domain with only the TXT was therefore marked verified while nothing on
the internet pointed at us, so the branded link could not load -- and the
UI hid the DNS instructions once "verified" appeared, so the operator was
never told a second record was needed.

This adds the second fact. `domain_verified_at` keeps its meaning and its
data: ownership, which is exactly what the TXT proves. The new column
records that the hostname actually resolves to us. A domain is only served
when BOTH are set.

Nullable with no default, so every existing row keeps its ownership proof
and simply reads as "not routed yet" -- which is the truth for any domain
that was verified by TXT alone.

Revision ID: 0130_workspace_domain_routing
Revises: 0129_microsoft365_inbox
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0130_workspace_domain_routing"
down_revision = "0129_microsoft365_inbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("domain_routing_verified_at",
                                          sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("workspaces", "domain_routing_verified_at")
