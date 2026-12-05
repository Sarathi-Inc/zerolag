"""AI employees: employees, employee_routines, employee_scan_pages, assistant_threads'
agent_id and routine_id, users.timezone and the `employee` token purpose

An employee's jobs run on `employee` tokens: gated like an agent's, and counted toward the
agents' share of the owner's daily cap.

Revision ID: 0026
Revises: 0025
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

OLD = "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant')"
NEW = "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant','employee')"


def upgrade() -> None:
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", NEW)
    op.add_column("users", sa.Column("timezone", sa.String(), nullable=True))

    op.add_column("assistant_threads", sa.Column("agent_id", sa.String(), nullable=True))
    op.add_column("assistant_threads", sa.Column("routine_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "assistant_threads_agent_id_fkey",
        "assistant_threads",
        "projects",
        ["agent_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "uq_assistant_threads_employee_chat",
        "assistant_threads",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text("agent_id IS NOT NULL AND routine_id IS NULL"),
    )
    op.create_index(
        "uq_assistant_threads_routine_id",
        "assistant_threads",
        ["routine_id"],
        unique=True,
        postgresql_where=sa.text("routine_id IS NOT NULL"),
    )

    op.create_table(
        "employees",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("prd_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("chat_thread_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('active','paused')", name="ck_employees_status"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["chat_thread_id"], ["assistant_threads.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id"),
    )
    op.create_index("ix_employees_owner_id", "employees", ["owner_id"])

    op.create_table(
        "employee_routines",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("employee_id", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("cron", sa.String(), nullable=True),
        sa.Column("timezone", sa.String(), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("limits_json", sa.JSON(), nullable=True),
        sa.Column("cursor_json", sa.JSON(), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_job_id", sa.String(), nullable=True),
        sa.Column("last_outcome", sa.String(), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('schedule','new_mail')", name="ck_employee_routines_kind"),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("employee_id", "key", name="uq_employee_routines_employee_id_key"),
    )
    op.create_index("ix_employee_routines_next_run_at", "employee_routines", ["next_run_at"])

    op.create_table(
        "employee_scan_pages",
        sa.Column("agent_id", sa.String(), nullable=False),
        sa.Column("query_hash", sa.String(), nullable=False),
        sa.Column("page_token", sa.String(), nullable=False),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("agent_id", "query_hash", "page_token"),
    )
    op.create_index("ix_employee_scan_pages_created_at", "employee_scan_pages", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_employee_scan_pages_created_at", table_name="employee_scan_pages")
    op.drop_table("employee_scan_pages")
    op.drop_index("ix_employee_routines_next_run_at", table_name="employee_routines")
    op.drop_table("employee_routines")
    op.drop_index("ix_employees_owner_id", table_name="employees")
    op.drop_table("employees")
    # Employee threads (and their jobs and messages) go with the feature.
    op.execute("DELETE FROM assistant_threads WHERE agent_id IS NOT NULL")
    op.drop_index("uq_assistant_threads_routine_id", table_name="assistant_threads")
    op.drop_index("uq_assistant_threads_employee_chat", table_name="assistant_threads")
    op.drop_constraint("assistant_threads_agent_id_fkey", "assistant_threads", type_="foreignkey")
    op.drop_column("assistant_threads", "routine_id")
    op.drop_column("assistant_threads", "agent_id")
    op.drop_column("users", "timezone")
    # Their usage rows are metering: keep them, under the generic API purpose. Revoked, so
    # none becomes a live API token.
    op.execute(
        "UPDATE model_tokens SET purpose = 'dev', revoked_at = coalesce(revoked_at, now()) "
        "WHERE purpose = 'employee'"
    )
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", OLD)
