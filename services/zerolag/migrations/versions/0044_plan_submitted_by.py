"""Who submitted a plan version: a collaborator's change to an AI employee waits for the owner

Revision ID: 0044
Revises: 0043
"""

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("prd_versions", sa.Column("submitted_by", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("prd_versions", "submitted_by")
