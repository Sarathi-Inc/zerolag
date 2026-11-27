"""agent_runtimes: slug, keys and container ids for each project's agent

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_runtimes",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("slug", sa.String(), nullable=True),
        sa.Column("deployed_build_id", sa.String(), nullable=True),
        sa.Column("deployed_container", sa.String(), nullable=True),
        sa.Column("deployed_status", sa.String(), nullable=False),
        sa.Column("agent_key_hash", sa.String(), nullable=True),
        sa.Column("agent_token_id", sa.String(), nullable=True),
        sa.Column("deployed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("preview_container", sa.String(), nullable=True),
        sa.Column("preview_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("preview_last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "deployed_status IN ('none','deploying','running','stopped','failed')",
            name="ck_agent_runtimes_status",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deployed_build_id"], ["builds.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["agent_token_id"], ["model_tokens.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id"),
        sa.UniqueConstraint("slug"),
    )
    op.create_index("ix_agent_runtimes_owner_id", "agent_runtimes", ["owner_id"])


def downgrade() -> None:
    op.drop_table("agent_runtimes")
