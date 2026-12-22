"""Native agents: chat and io agents keep their runs, conversations, memory and feedback in
Zerolag's Postgres (tables scoped by project, env and session), the agent's own sealed
token, and the runtime version a saved-test run used. Each native table has a partial index
on its preview and check rows (the startup cleanup deletes them). The download's leftover
`.standalone/` build files are deleted.

The downgrade drops the tables and columns; the deleted build files are not restored.

Revision ID: 0076
Revises: 0075
"""

import sqlalchemy as sa
from alembic import op

revision = "0076"
down_revision = "0075"
branch_labels = None
depends_on = None

ENV_CHECK = "env IN ('deployed','preview','check')"
TEMP_ENVS = "env <> 'deployed'"  # the startup cleanup's preview and check rows


def _temp_envs_index(table: str) -> None:
    op.create_index(
        f"ix_{table}_temp_envs",
        table,
        ["env", "project_id", "session"],
        postgresql_where=sa.text(TEMP_ENVS),
    )


def _scope() -> list[sa.Column]:
    return [
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("env", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
    ]


def _project_fk() -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "native_runs",
        sa.Column("seq", sa.BigInteger(), autoincrement=True, nullable=False),
        *_scope(),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("input_json", sa.Text(), nullable=False),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("conversation_id", sa.String(), nullable=True),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("tool_calls_json", sa.Text(), nullable=True),
        sa.Column("build_id", sa.String(), nullable=True),
        sa.Column("runtime_version", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("seq"),
        _project_fk(),
        sa.UniqueConstraint("project_id", "env", "session", "id", name="uq_native_runs_scope_id"),
        sa.CheckConstraint(ENV_CHECK, name="ck_native_runs_env"),
        sa.CheckConstraint("status IN ('succeeded','failed')", name="ck_native_runs_status"),
    )
    op.create_index("ix_native_runs_project_id", "native_runs", ["project_id"])
    op.create_index(
        "ix_native_runs_scope_user", "native_runs", ["project_id", "env", "session", "user_id"]
    )

    op.create_table(
        "native_conversations",
        *_scope(),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("project_id", "env", "session", "id"),
        _project_fk(),
        sa.CheckConstraint(ENV_CHECK, name="ck_native_conversations_env"),
    )
    op.create_index("ix_native_conversations_project_id", "native_conversations", ["project_id"])

    op.create_table(
        "native_memories",
        *_scope(),
        sa.Column("id", sa.String(16), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("text", sa.String(200), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaces_id", sa.String(16), nullable=True),
        sa.PrimaryKeyConstraint("project_id", "env", "session", "id"),
        _project_fk(),
        sa.CheckConstraint(ENV_CHECK, name="ck_native_memories_env"),
    )
    op.create_index("ix_native_memories_project_id", "native_memories", ["project_id"])

    op.create_table(
        "native_feedback",
        *_scope(),
        sa.Column("id", sa.String(40), nullable=False),
        sa.Column("run_id", sa.String(40), nullable=False),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("user_key", sa.String(), nullable=False),
        sa.Column("rating", sa.String(8), nullable=False),
        sa.Column("correction", sa.Text(), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("status_note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "env", "session", "id"),
        _project_fk(),
        sa.UniqueConstraint(
            "project_id", "env", "session", "run_id", "user_key", name="uq_native_feedback_run_user"
        ),
        sa.CheckConstraint(ENV_CHECK, name="ck_native_feedback_env"),
    )
    op.create_index("ix_native_feedback_project_id", "native_feedback", ["project_id"])

    for table in ("native_runs", "native_conversations", "native_memories", "native_feedback"):
        _temp_envs_index(table)

    op.add_column("agent_runtimes", sa.Column("agent_token_sealed", sa.Text(), nullable=True))
    op.add_column(
        "agent_runtimes",
        sa.Column("legacy_copied_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("case_runs", sa.Column("runtime_version", sa.String(), nullable=True))
    op.execute("DELETE FROM build_files WHERE path LIKE '.standalone/%'")


def downgrade() -> None:
    op.drop_column("case_runs", "runtime_version")
    op.drop_column("agent_runtimes", "legacy_copied_at")
    op.drop_column("agent_runtimes", "agent_token_sealed")
    for table in ("native_feedback", "native_memories", "native_conversations", "native_runs"):
        op.drop_table(table)
