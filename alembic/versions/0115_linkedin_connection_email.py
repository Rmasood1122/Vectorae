"""Add optional email column to linkedin_connections for enriched imports.

Revision ID: 0115_linkedin_connection_email
Revises: 0114_send_approval_pre_auth
Create Date: 2026-11-21 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0115_linkedin_connection_email'
down_revision = '0114_send_approval_pre_auth'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add optional email column to linkedin_connections
    # This allows storing email addresses when connections are imported from enriched CSVs
    # (e.g., after running through Hunter, Apollo, or Clearbit to add emails)
    op.add_column(
        'linkedin_connections',
        sa.Column('email', sa.String(320), nullable=True)
    )
    # Index email for quick lookups when matching to leads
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
