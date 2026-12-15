"""Outside access: keys, tasks, events and webhooks; the outside thread and job flag

Revision ID: 0040
Revises: 0039
"""

import sqlalchemy as sa
from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

STATUSES = "'queued','running','waiting','succeeded','failed','cancelled','stopped','expired'"


def _chat_index(where: str) -> None:
    op.drop_index("uq_assistant_threads_employee_chat", table_name="assistant_threads")
    op.create_index(
        "uq_assistant_threads_employee_chat",
        "assistant_threads",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text(where),
    )


def upgrade() -> None:
    op.add_column(
        "assistant_threads",
        sa.Column("outside", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "assistant_jobs",
        sa.Column("outside", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    _chat_index(
        "agent_id IS NOT NULL AND routine_id IS NULL AND NOT outside AND archived_at IS NULL"
    )
    op.add_column("employees", sa.Column("slug", sa.String(), nullable=True))
    op.create_unique_constraint("uq_employees_slug", "employees", ["slug"])
    op.add_column(
        "employees",
        sa.Column("outside_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("employees", sa.Column("webhook_secret", sa.Text(), nullable=True))

    op.create_table(
        "employee_keys",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "employee_id",
            sa.String(),
            sa.ForeignKey("employees.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("key_hash", sa.String(), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_employee_keys_employee_id", "employee_keys", ["employee_id"])
    op.create_table(
        "employee_tasks",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "employee_id",
            sa.String(),
            sa.ForeignKey("employees.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "key_id",
            sa.String(),
            sa.ForeignKey("employee_keys.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "thread_id", sa.String(), sa.ForeignKey("assistant_threads.id", ondelete="SET NULL")
        ),
        sa.Column("job_id", sa.String(), sa.ForeignKey("assistant_jobs.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("input_json", sa.Text(), nullable=False),
        sa.Column("limits_json", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=True),
        sa.Column("webhook_url", sa.String(), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("notified_waiting", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"status IN ({STATUSES})", name="ck_employee_tasks_status"),
        sa.UniqueConstraint("key_id", "idempotency_key", name="uq_employee_tasks_key_id_idem"),
    )
    op.create_index(
        "ix_employee_tasks_employee_id_status_created_at",
        "employee_tasks",
        ["employee_id", "status", "created_at"],
    )
    op.create_table(
        "employee_task_events",
        sa.Column(
            "task_id",
            sa.String(),
            sa.ForeignKey("employee_tasks.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("body_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('status','tool_call','cost')", name="ck_employee_task_events_kind"
        ),
    )
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(),
            sa.ForeignKey("employee_tasks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("gave_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("event IN ('waiting','ended')", name="ck_webhook_deliveries_event"),
    )
    op.create_index("ix_webhook_deliveries_task_id", "webhook_deliveries", ["task_id"])


def downgrade() -> None:
    op.drop_table("webhook_deliveries")
    op.drop_table("employee_task_events")
    op.drop_table("employee_tasks")
    op.drop_table("employee_keys")
    op.drop_column("employees", "webhook_secret")
    op.drop_column("employees", "outside_enabled")
    op.drop_constraint("uq_employees_slug", "employees", type_="unique")
    op.drop_column("employees", "slug")
    # Outside threads would collide with the chat under the old index: drop them.
    op.execute("DELETE FROM assistant_threads WHERE outside")
    _chat_index("agent_id IS NOT NULL AND routine_id IS NULL AND archived_at IS NULL")
    op.drop_column("assistant_jobs", "outside")
    op.drop_column("assistant_threads", "outside")
