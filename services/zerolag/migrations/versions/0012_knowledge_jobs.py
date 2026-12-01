"""knowledge jobs: the `knowledge` token purpose and per-knowledge-base settings

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

OLD = "purpose IN ('builder','preview','agent','dev')"
NEW = "purpose IN ('builder','preview','agent','dev','knowledge')"


def upgrade() -> None:
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", NEW)
    op.add_column("ingest_jobs", sa.Column("claimed_by", sa.String()), schema="knowledge")
    op.create_table(
        "kb_settings",
        sa.Column("kb_id", sa.String(), primary_key=True),
        sa.Column("graph_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema="knowledge",
    )


def downgrade() -> None:
    op.drop_table("kb_settings", schema="knowledge")
    op.drop_column("ingest_jobs", "claimed_by", schema="knowledge")
    # Their usage rows are metering: keep them, under the generic API purpose.
    op.execute("UPDATE model_tokens SET purpose = 'dev' WHERE purpose = 'knowledge'")
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", OLD)
