"""learning plan 3: improvements, candidate builds, feedback statuses for versions

Revision ID: 0032
Revises: 0031
"""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

OLD_STATUSES = ("received", "case_waiting", "case_added", "preference", "duplicate", "dismissed")
NEW_STATUSES = (*OLD_STATUSES, "proposed", "live", "reverted")
OLD_PURPOSES = (
    "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant',"
    "'employee','memory','judge')"
)
NEW_PURPOSES = (
    "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant',"
    "'employee','memory','judge','improver')"
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def _now_col(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.add_column(
        "builds",
        sa.Column("candidate", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "improvements",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("stage", sa.String(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("base_version_id", sa.String(), nullable=False),
        sa.Column("candidate_build_id", sa.String(), nullable=True),
        sa.Column("old_rules", sa.Text(), nullable=False),
        sa.Column("new_rules", sa.Text(), nullable=True),
        sa.Column("sentence", sa.Text(), nullable=True),
        sa.Column("results_ciphertext", sa.Text(), nullable=True),
        sa.Column("live_passed", sa.Integer(), nullable=False),
        sa.Column("live_total", sa.Integer(), nullable=False),
        sa.Column("candidate_passed", sa.Integer(), nullable=False),
        sa.Column("candidate_total", sa.Integer(), nullable=False),
        sa.Column("regressions", sa.Integer(), nullable=False),
        sa.Column("feedback_ids", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("discard_reason", sa.Text(), nullable=True),
        sa.Column("version_number", sa.Integer(), nullable=True),
        _now_col("created_at"),
        _now_col("finished_at", nullable=True),
        _now_col("approved_at", nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["base_version_id"], ["agent_versions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["candidate_build_id"], ["builds.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            _in("status", ("running", "review", "failed", "approved", "discarded")),
            name="ck_improvements_status",
        ),
        sa.CheckConstraint("attempt BETWEEN 1 AND 3", name="ck_improvements_attempt"),
    )
    op.create_index("ix_improvements_project_id", "improvements", ["project_id"])
    op.create_index("ix_improvements_owner_id", "improvements", ["owner_id"])
    _swap_check("feedback_items", "ck_feedback_items_status", _in("status", NEW_STATUSES))
    _swap_check("model_tokens", "ck_model_tokens_purpose", NEW_PURPOSES)
    op.create_index("ix_feedback_items_project_status", "feedback_items", ["project_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_feedback_items_project_status", table_name="feedback_items")
    # Their usage rows are metering: keep them, under the generic API purpose. Revoked, so
    # none becomes a live API token.
    op.execute(
        "UPDATE model_tokens SET purpose = 'dev', revoked_at = coalesce(revoked_at, now()) "
        "WHERE purpose = 'improver'"
    )
    _swap_check("model_tokens", "ck_model_tokens_purpose", OLD_PURPOSES)
    # Items in a version go back to the status the earlier schema had for them.
    op.execute(
        "UPDATE feedback_items SET status = 'case_added' "
        "WHERE status IN ('proposed', 'live', 'reverted')"
    )
    _swap_check("feedback_items", "ck_feedback_items_status", _in("status", OLD_STATUSES))
    op.drop_table("improvements")
    # Candidates were never versions: drop them with the column.
    op.execute("DELETE FROM builds WHERE candidate")
    op.drop_column("builds", "candidate")
