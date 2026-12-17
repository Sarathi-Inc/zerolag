"""Level 9: teams. Projects drafted as a lead's team members, and team builds

The downgrade drops the team builds and the drafted members' link to their lead (the drafted
projects themselves stay, as plain agents).

Revision ID: 0050
Revises: 0049
"""

import sqlalchemy as sa
from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column(
            "team_lead_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="SET NULL", name="projects_team_lead_id_fkey"),
        ),
    )
    op.add_column("projects", sa.Column("team_key", sa.String()))
    op.create_index("ix_projects_team_lead_id", "projects", ["team_lead_id"])
    op.create_index(
        "uq_projects_team_lead_id_team_key",
        "projects",
        ["team_lead_id", "team_key"],
        unique=True,
        postgresql_where=sa.text("team_lead_id IS NOT NULL AND team_key IS NOT NULL"),
    )

    op.create_table(
        "team_builds",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "lead_project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("prd_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("error", sa.String()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('building','ready','failed')", name="ck_team_builds_status"),
    )
    op.create_index(
        "ix_team_builds_lead_project_id_created_at",
        "team_builds",
        ["lead_project_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_team_builds_lead_project_id_created_at", table_name="team_builds")
    op.drop_table("team_builds")
    op.drop_index("uq_projects_team_lead_id_team_key", table_name="projects")
    op.drop_index("ix_projects_team_lead_id", table_name="projects")
    op.drop_column("projects", "team_key")
    op.drop_column("projects", "team_lead_id")
