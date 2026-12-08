"""versions plan 1: agent versions, the Changes list, saved test cases, the judge token purpose

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

OLD_PURPOSES = (
    "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant',"
    "'employee','memory')"
)
NEW_PURPOSES = (
    "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant',"
    "'employee','memory','judge')"
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def _now_col(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "agent_versions",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("build_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        _now_col("created_at"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["build_id"], ["builds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("build_id"),
        sa.UniqueConstraint("project_id", "number", name="uq_agent_versions_project_number"),
        sa.CheckConstraint(
            _in("kind", ("plan", "template", "improve")), name="ck_agent_versions_kind"
        ),
    )
    op.create_index("ix_agent_versions_project_id", "agent_versions", ["project_id"])
    op.create_index("ix_agent_versions_owner_id", "agent_versions", ["owner_id"])

    op.create_table(
        "agent_changes",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        _now_col("created_at"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            _in("kind", ("version", "revert", "case_added", "case_edited", "case_removed")),
            name="ck_agent_changes_kind",
        ),
    )
    op.create_index("ix_agent_changes_project_id", "agent_changes", ["project_id"])
    op.create_index("ix_agent_changes_owner_id", "agent_changes", ["owner_id"])

    op.create_table(
        "saved_cases",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("case_ciphertext", sa.Text(), nullable=False),
        sa.Column("case_hash", sa.String(length=64), nullable=False),
        _now_col("created_at"),
        _now_col("updated_at"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "case_hash", name="uq_saved_cases_project_hash"),
        sa.CheckConstraint(
            _in("source", ("build", "owner", "feedback")), name="ck_saved_cases_source"
        ),
    )
    op.create_index("ix_saved_cases_project_id", "saved_cases", ["project_id"])
    op.create_index("ix_saved_cases_owner_id", "saved_cases", ["owner_id"])

    op.create_table(
        "case_runs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("results_json", sa.Text(), nullable=True),
        sa.Column("passed", sa.Integer(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        _now_col("created_at"),
        _now_col("finished_at", nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            _in("status", ("running", "done", "failed")), name="ck_case_runs_status"
        ),
    )
    op.create_index("ix_case_runs_project_id", "case_runs", ["project_id"])
    op.create_index("ix_case_runs_owner_id", "case_runs", ["owner_id"])

    op.add_column("projects", sa.Column("current_version_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "fk_projects_current_version",
        "projects",
        "agent_versions",
        ["current_version_id"],
        ["id"],
        ondelete="SET NULL",
    )
    _swap_check("model_tokens", "ck_model_tokens_purpose", NEW_PURPOSES)

    # Back-fill: each project's ready builds, oldest first, become v1, v2, ...
    op.execute(
        """
        INSERT INTO agent_versions
            (id, project_id, owner_id, number, build_id, kind, summary, created_at)
        SELECT 'ver_' || replace(gen_random_uuid()::text, '-', ''), project_id, owner_id,
               row_number() OVER (PARTITION BY project_id ORDER BY created_at, id),
               id, 'plan', 'Built from plan version ' || prd_version || '.',
               COALESCE(finished_at, created_at)
        FROM builds WHERE status = 'ready'
        """
    )
    op.execute(
        """
        INSERT INTO agent_changes
            (id, project_id, owner_id, kind, version_number, summary, created_at)
        SELECT 'chg_' || replace(gen_random_uuid()::text, '-', ''), project_id, owner_id,
               'version', number, summary, created_at
        FROM agent_versions
        """
    )


def downgrade() -> None:
    # Their usage rows are metering: keep them, under the generic API purpose. Revoked, so
    # none becomes a live API token.
    op.execute(
        "UPDATE model_tokens SET purpose = 'dev', revoked_at = coalesce(revoked_at, now()) "
        "WHERE purpose = 'judge'"
    )
    _swap_check("model_tokens", "ck_model_tokens_purpose", OLD_PURPOSES)
    op.drop_constraint("fk_projects_current_version", "projects", type_="foreignkey")
    op.drop_column("projects", "current_version_id")
    op.drop_table("case_runs")
    op.drop_table("saved_cases")
    op.drop_table("agent_changes")
    op.drop_table("agent_versions")
