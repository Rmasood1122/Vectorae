"""Add optional email column to linkedin_connections (always NULL for privacy).

Revision ID: 0115_linkedin_connection_email
Revises: 0114_send_approval_pre_auth
Create Date: 2026-11-21 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "0115_linkedin_connection_email"
down_revision = "0114_send_approval_pre_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add optional email column to linkedin_connections
    # NOTE: This column exists for potential future enrichment features but is
    # ALWAYS kept NULL to enforce the published privacy boundary: "email addresses
    # are discarded when the export is read" (help-center/11-linkedin.md:104).
    # Code that tries to populate this column violates the privacy constraint
    # and must be blocked by test_linkedin_l3_attestation.py::TestNeverEmail.
    op.add_column(
        'linkedin_connections',
        sa.Column('email', sa.String(320), nullable=True)
    )
    # Index email for quick lookups (if future enrichment is added)
    op.create_index(
        'ix_linkedin_connections_email',
        'linkedin_connections',
        ['email'],
        unique=False
    )


def downgrade() -> None:
    # Remove email index and column
    op.drop_index('ix_linkedin_connections_email', table_name='linkedin_connections')
    op.drop_column('linkedin_connections', 'email')
