"""builds, build files and the build_failed project status

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

OLD = "status IN ('conversing','prd','approved','building','ready')"
NEW = "status IN ('conversing','prd','approved','building','ready','build_failed')"


def upgrade() -> None:
    op.drop_constraint("ck_projects_status", "projects", type_="check")
    op.create_check_constraint("ck_projects_status", "projects", NEW)
    op.create_table(
        "builds",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("prd_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("stages", sa.JSON(), nullable=False),
        sa.Column("cases", sa.JSON(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('building','ready','build_failed')", name="ck_builds_status"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_builds_project_id", "builds", ["project_id"])
    op.create_index("ix_builds_owner_id", "builds", ["owner_id"])
    op.create_table(
        "build_files",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("build_id", sa.String(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["build_id"], ["builds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("build_id", "path", name="uq_build_files_build_path"),
    )
    op.create_index("ix_build_files_build_id", "build_files", ["build_id"])


def downgrade() -> None:
    op.drop_table("build_files")
    op.drop_table("builds")
    op.execute("UPDATE projects SET status = 'approved' WHERE status = 'build_failed'")
    op.drop_constraint("ck_projects_status", "projects", type_="check")
    op.create_check_constraint("ck_projects_status", "projects", OLD)
