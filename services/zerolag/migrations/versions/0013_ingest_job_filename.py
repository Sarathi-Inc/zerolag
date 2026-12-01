"""ingest jobs remember the uploaded file's name (a failed job's upload is removed)

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ingest_jobs", sa.Column("filename", sa.String()), schema="knowledge")


def downgrade() -> None:
    op.drop_column("ingest_jobs", "filename", schema="knowledge")
