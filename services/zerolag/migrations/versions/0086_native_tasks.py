"""Native task agents: the tables a task agent kept in its own SQLite file (tasks, events,
batch items, model turns, notes, webhook deliveries), now in Zerolag's Postgres, scoped by
project, env and session like the chat and io tables, and the sealed secret that signs a
task agent's webhooks. Partial index on the preview and check tasks (the startup cleanup).
Task ids are unique on their own (steps, cancels and restarts find a task by id), and a
partial index covers the unfinished tasks (admission and recovery scan only those).

The downgrade drops the tables and the column.

Revision ID: 0086
Revises: 0085
"""

import sqlalchemy as sa
from alembic import op

revision = "0086"
down_revision = "0085"
branch_labels = None
depends_on = None

ENV_CHECK = "env IN ('deployed','preview','check')"
TEMP_ENVS = "env <> 'deployed'"
UNFINISHED = "status NOT IN ('succeeded','failed','cancelled','stopped','interrupted')"


def _task_pk() -> sa.Column:
    return sa.Column("task_pk", sa.BigInteger(), nullable=False)


def _task_fk() -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(["task_pk"], ["native_tasks.seq"], ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "native_tasks",
        sa.Column("seq", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("env", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("id", sa.String(40), nullable=False),
        sa.Column("shape", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("input", sa.JSON(), nullable=True),
        sa.Column("instruction", sa.Text(), nullable=True),
        sa.Column("limits", sa.JSON(), nullable=True),
        sa.Column("tokens_in", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("tokens_out", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_usd", sa.Float(), server_default=sa.text("0"), nullable=False),
        sa.Column("tool_calls", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("running_s", sa.Float(), server_default=sa.text("0"), nullable=False),
        sa.Column("counted_until", sa.Float(), nullable=True),
        sa.Column("event_seq", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("workflow_id", sa.String(200), nullable=True),
        sa.Column("app_version", sa.String(200), nullable=True),
        sa.Column("webhook_url", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(255), nullable=True),
        sa.Column("plan_snapshot", sa.JSON(), nullable=True),
        sa.Column("build_id", sa.String(), nullable=True),
        sa.Column("runtime_version", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("seq"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("project_id", "env", "session", "id", name="uq_native_tasks_scope_id"),
        sa.UniqueConstraint("id", name="uq_native_tasks_id"),
        sa.UniqueConstraint(
            "project_id", "env", "session", "idempotency_key", name="uq_native_tasks_scope_idem"
        ),
        sa.CheckConstraint(ENV_CHECK, name="ck_native_tasks_env"),
    )
    op.create_index("ix_native_tasks_project_id", "native_tasks", ["project_id"])
    op.create_index("ix_native_tasks_status", "native_tasks", ["status"])
    op.create_index(
        "ix_native_tasks_temp_envs",
        "native_tasks",
        ["env", "project_id", "session"],
        postgresql_where=sa.text(TEMP_ENVS),
    )
    op.create_index(
        "ix_native_tasks_unfinished",
        "native_tasks",
        ["project_id", "env", "session", "seq"],
        postgresql_where=sa.text(UNFINISHED),
    )

    op.create_table(
        "native_task_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        _task_pk(),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("key", sa.String(200), nullable=True),
        sa.Column("data", sa.JSON(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        _task_fk(),
        sa.UniqueConstraint("task_pk", "seq", name="uq_native_task_events_seq"),
        sa.UniqueConstraint("task_pk", "key", name="uq_native_task_events_key"),
    )
    op.create_index("ix_native_task_events_task_pk", "native_task_events", ["task_pk"])

    op.create_table(
        "native_task_items",
        _task_pk(),
        sa.Column("index", sa.Integer(), nullable=False),
        sa.Column("input", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("usage", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("task_pk", "index"),
        _task_fk(),
    )

    op.create_table(
        "native_task_turns",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        _task_pk(),
        sa.Column("step_key", sa.String(200), nullable=False),
        sa.Column("messages", sa.JSON(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        _task_fk(),
        sa.UniqueConstraint("task_pk", "step_key", name="uq_native_task_turns_step"),
    )
    op.create_index("ix_native_task_turns_task_pk", "native_task_turns", ["task_pk"])

    op.create_table(
        "native_task_notes",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        _task_pk(),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=True),
        sa.Column("sources", sa.JSON(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        _task_fk(),
    )
    op.create_index("ix_native_task_notes_task_pk", "native_task_notes", ["task_pk"])

    op.create_table(
        "native_webhook_deliveries",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        _task_pk(),
        sa.Column("event", sa.String(32), nullable=False),
        sa.Column("webhook_id", sa.String(100), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        _task_fk(),
    )
    op.create_index(
        "ix_native_webhook_deliveries_task_pk", "native_webhook_deliveries", ["task_pk"]
    )

    op.add_column("agent_runtimes", sa.Column("webhook_secret_sealed", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_runtimes", "webhook_secret_sealed")
    for table in (
        "native_webhook_deliveries",
        "native_task_notes",
        "native_task_turns",
        "native_task_items",
        "native_task_events",
        "native_tasks",
    ):
        op.drop_table(table)
