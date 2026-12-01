"""ingest jobs remember the sha256 a re-extraction replaced, to restore it on failure

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ingest_jobs", sa.Column("reextract_of", sa.String()), schema="knowledge")
    op.add_column("ingest_jobs", sa.Column("prior_sha256", sa.String()), schema="knowledge")


def downgrade() -> None:
    op.drop_column("ingest_jobs", "prior_sha256", schema="knowledge")
    op.drop_column("ingest_jobs", "reextract_of", schema="knowledge")
