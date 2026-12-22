"""Test sessions per person (Level 10, 2c): `preview_sessions` holds one row per project and
person trying it (the owner, a co-editor, or someone it is shared with for use), in place of
`agent_runtimes`' single preview columns. No session survives a restart, so nothing is copied;
the downgrade keeps only the owner's.

Revision ID: 0074
Revises: 0073
"""

import sqlalchemy as sa
from alembic import op

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preview_sessions",
        sa.Column(
            "project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "person_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("container", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_preview_sessions_person_id", "preview_sessions", ["person_id"])
    op.drop_column("agent_runtimes", "preview_container")
    op.drop_column("agent_runtimes", "preview_started_at")
    op.drop_column("agent_runtimes", "preview_last_used_at")


def downgrade() -> None:
    op.add_column("agent_runtimes", sa.Column("preview_container", sa.String(), nullable=True))
    op.add_column(
        "agent_runtimes",
        sa.Column("preview_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_runtimes",
        sa.Column("preview_last_used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE agent_runtimes r SET preview_container = p.container, "
        "preview_started_at = p.started_at, preview_last_used_at = p.last_used_at "
        "FROM preview_sessions p "
        "WHERE p.project_id = r.project_id AND p.person_id = r.owner_id"
    )
    op.drop_index("ix_preview_sessions_person_id", table_name="preview_sessions")
    op.drop_table("preview_sessions")
