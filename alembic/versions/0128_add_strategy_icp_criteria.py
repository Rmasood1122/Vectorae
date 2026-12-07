"""add_strategy_icp_criteria

Revision ID: 0128_add_strategy_icp_criteria
Revises: 0127_strategy_lead_target
Create Date: 2026-12-07 15:17:34.039316

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "0128_add_strategy_icp_criteria"
down_revision = "0127_strategy_lead_target"


def upgrade() -> None:
    # Add icp_criteria_json column to strategies table
    op.add_column('strategies', sa.Column('icp_criteria_json', sa.JSON(), nullable=True))


def downgrade() -> None:
    # Remove icp_criteria_json column from strategies table
    op.drop_column('strategies', 'icp_criteria_json')
