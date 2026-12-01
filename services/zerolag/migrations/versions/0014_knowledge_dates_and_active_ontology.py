"""knowledge: dated chunks, row units and the account's active ontology version

The three columns exist in the package models since 852e704 (the package's own `create_schema`
adds them with IF NOT EXISTS); `account_ontology` records which saved ontology version an account
extracts with. No row means the shared base ontology.

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE knowledge.chunks ADD COLUMN IF NOT EXISTS effective_date date")
    op.execute("ALTER TABLE knowledge.chunks ADD COLUMN IF NOT EXISTS row_units jsonb")
    op.execute("ALTER TABLE knowledge.documents ADD COLUMN IF NOT EXISTS effective_date date")
    op.create_table(
        "account_ontology",
        sa.Column("account_id", sa.String(), primary_key=True),
        sa.Column("active_version", sa.String(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema="knowledge",
    )


def downgrade() -> None:
    op.drop_table("account_ontology", schema="knowledge")
    op.drop_column("documents", "effective_date", schema="knowledge")
    op.drop_column("chunks", "row_units", schema="knowledge")
    op.drop_column("chunks", "effective_date", schema="knowledge")
