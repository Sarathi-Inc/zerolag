"""Level 8 watch: deploy history, per-run rows, release watches, notices, the rebuild check

Revision ID: 0036
Revises: 0035
"""

import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None

OLD_SOURCES = ("owner", "caller")
NEW_SOURCES = (*OLD_SOURCES, "rollback")
ACTORS = ("owner", "agent")
WATCH_OUTCOMES = (
    "clean",
    "not_enough",
    "rolled_back",
    "shadow_failed",
    "canary_failed",
    "replaced",
    "undone",
    "rollback_failed",
)
NOTICE_KINDS = (
    "rolled_back",
    "rollback_failed",
    "shadow_failed",
    "canary_failed",
    "paused",
    "watch_report",
    "rebuild_warning",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def upgrade() -> None:
    op.create_table(
        "deploy_events",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("build_id", sa.String(), nullable=True),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(_in("actor", ACTORS), name="ck_deploy_events_actor"),
    )
    op.create_index("ix_deploy_events_project_at", "deploy_events", ["project_id", "at"])

    op.create_table(
        "agent_runs",
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("failed", sa.Boolean(), nullable=False),
        sa.Column("tool_errors", sa.Integer(), nullable=False),
        sa.Column("refused", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "run_id"),
    )
    op.create_index("ix_agent_runs_project_created", "agent_runs", ["project_id", "created_at"])

    op.create_table(
        "release_watch",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("previous_number", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=True),
        sa.Column("improvement_id", sa.String(), nullable=True),
        sa.Column("gate_passed", sa.Boolean(), nullable=True),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(_in("kind", ("rules", "owner")), name="ck_release_watch_kind"),
        sa.CheckConstraint(
            _in("stage", ("shadow", "canary", "watching", "closed")),
            name="ck_release_watch_stage",
        ),
        sa.CheckConstraint(
            f"outcome IS NULL OR {_in('outcome', WATCH_OUTCOMES)}",
            name="ck_release_watch_outcome",
        ),
    )
    op.create_index("ix_release_watch_project_id", "release_watch", ["project_id"])
    op.create_index("ix_release_watch_owner_id", "release_watch", ["owner_id"])
    op.create_index(
        "uq_release_watch_open",
        "release_watch",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("stage <> 'closed'"),
    )

    op.create_table(
        "notices",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_status", sa.String(), nullable=False),
        sa.Column("email_attempts", sa.Integer(), nullable=False),
        sa.Column("next_email_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(_in("kind", NOTICE_KINDS), name="ck_notices_kind"),
        sa.CheckConstraint(
            _in("email_status", ("none", "pending", "sent", "failed")),
            name="ck_notices_email_status",
        ),
    )
    op.create_index("ix_notices_owner_id", "notices", ["owner_id"])

    op.add_column(
        "agent_autonomy",
        sa.Column(
            "paused_after_rollbacks", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column("agent_autonomy", sa.Column("runs_mark", sa.String(), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "self_improvement_paused", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )

    # Existing changes were all the owner's.
    op.add_column(
        "agent_changes",
        sa.Column("actor", sa.String(), nullable=False, server_default="owner"),
    )
    op.add_column("agent_changes", sa.Column("reason", sa.Text(), nullable=True))
    op.create_check_constraint("ck_agent_changes_actor", "agent_changes", _in("actor", ACTORS))

    op.add_column(
        "agent_versions",
        sa.Column("check_status", sa.String(), nullable=False, server_default="none"),
    )
    op.add_column("agent_versions", sa.Column("check_base", sa.Integer(), nullable=True))
    op.add_column("agent_versions", sa.Column("check_ciphertext", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_agent_versions_check",
        "agent_versions",
        _in("check_status", ("none", "pending", "running", "done", "failed")),
    )

    op.add_column("assistant_jobs", sa.Column("version_number", sa.Integer(), nullable=True))
    _swap_check("feedback_items", "ck_feedback_items_source", _in("source", NEW_SOURCES))

    # Old agents qualify without a rebuild: one live event per deployed agent, for the
    # version of the build it runs, and one per AI employee, for its current version.
    op.execute(
        """
        INSERT INTO deploy_events (id, project_id, owner_id, version_number, build_id, actor, at)
        SELECT 'dev_' || md5(random()::text || r.project_id), r.project_id, v.owner_id,
               v.number, v.build_id, 'owner', COALESCE(r.deployed_at, now())
        FROM agent_runtimes r
        JOIN agent_versions v
          ON v.build_id = r.deployed_build_id AND v.project_id = r.project_id
        WHERE r.deployed_status = 'running' AND r.deployed_build_id IS NOT NULL
        """
    )
    op.execute(
        """
        INSERT INTO deploy_events (id, project_id, owner_id, version_number, build_id, actor, at)
        SELECT 'dev_' || md5(random()::text || e.project_id), e.project_id, e.owner_id,
               COALESCE(pinned.number, latest.number), NULL, 'owner', now()
        FROM employees e
        JOIN projects p ON p.id = e.project_id
        LEFT JOIN agent_versions pinned
          ON pinned.id = p.current_version_id AND pinned.project_id = p.id
        LEFT JOIN LATERAL (
            SELECT number FROM agent_versions
            WHERE project_id = e.project_id ORDER BY number DESC LIMIT 1
        ) latest ON true
        WHERE COALESCE(pinned.number, latest.number) IS NOT NULL
        """
    )


def downgrade() -> None:
    # The earlier schema has no rollback feedback.
    op.execute("DELETE FROM feedback_items WHERE source = 'rollback'")
    _swap_check("feedback_items", "ck_feedback_items_source", _in("source", OLD_SOURCES))
    op.drop_column("assistant_jobs", "version_number")
    op.drop_constraint("ck_agent_versions_check", "agent_versions", type_="check")
    op.drop_column("agent_versions", "check_ciphertext")
    op.drop_column("agent_versions", "check_base")
    op.drop_column("agent_versions", "check_status")
    op.drop_constraint("ck_agent_changes_actor", "agent_changes", type_="check")
    op.drop_column("agent_changes", "reason")
    op.drop_column("agent_changes", "actor")
    op.drop_column("users", "self_improvement_paused")
    op.drop_column("agent_autonomy", "runs_mark")
    op.drop_column("agent_autonomy", "paused_after_rollbacks")
    op.drop_index("ix_notices_owner_id", table_name="notices")
    op.drop_table("notices")
    op.drop_index("uq_release_watch_open", table_name="release_watch")
    op.drop_index("ix_release_watch_owner_id", table_name="release_watch")
    op.drop_index("ix_release_watch_project_id", table_name="release_watch")
    op.drop_table("release_watch")
    op.drop_index("ix_agent_runs_project_created", table_name="agent_runs")
    op.drop_table("agent_runs")
    op.drop_index("ix_deploy_events_project_at", table_name="deploy_events")
    op.drop_table("deploy_events")
