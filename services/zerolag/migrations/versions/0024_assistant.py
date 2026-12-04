"""The Assistant: projects.kind, assistant_threads, assistant_messages, assistant_jobs and
assistant_steps

`projects.kind` is `agent` for every existing row; the owner's Assistant identity is the one
row with `kind = 'assistant'` (at most one per owner).

Revision ID: 0024
Revises: 0023
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "projects", sa.Column("kind", sa.String(), server_default="agent", nullable=False)
    )
    op.create_check_constraint("ck_projects_kind", "projects", "kind IN ('agent','assistant')")
    op.create_index(
        "uq_projects_owner_id_assistant",
        "projects",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'assistant'"),
    )
    op.create_table(
        "assistant_threads",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_assistant_threads_owner_id_updated_at",
        "assistant_threads",
        ["owner_id", "updated_at"],
    )
    op.create_table(
        "assistant_messages",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("thread_id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=True),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("body_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('user','assistant')", name="ck_assistant_messages_role"),
        sa.CheckConstraint(
            "kind IN ('text','plan','progress','approval','browser','employee','result','error')",
            name="ck_assistant_messages_kind",
        ),
        sa.ForeignKeyConstraint(["thread_id"], ["assistant_threads.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_assistant_messages_thread_id_created_at",
        "assistant_messages",
        ["thread_id", "created_at"],
    )
    op.create_table(
        "assistant_jobs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("thread_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("agent_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("steps", sa.Integer(), nullable=False),
        sa.Column("spent_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("active_seconds", sa.Float(), nullable=False),
        sa.Column("max_steps", sa.Integer(), nullable=False),
        sa.Column("max_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("max_seconds", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("stop_requested", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("token_id", sa.String(), nullable=True),
        sa.Column("input_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running','waiting','done','error','stopped')",
            name="ck_assistant_jobs_status",
        ),
        sa.ForeignKeyConstraint(["thread_id"], ["assistant_threads.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_assistant_jobs_owner_id_status", "assistant_jobs", ["owner_id", "status"])
    op.create_index("ix_assistant_jobs_thread_id", "assistant_jobs", ["thread_id"])
    op.create_table(
        "assistant_steps",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("tool_use_id", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("body_json", sa.Text(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("seconds", sa.Float(), nullable=False),
        sa.Column("approval_id", sa.String(), nullable=True),
        sa.Column("browser_run_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('model','tool')", name="ck_assistant_steps_kind"),
        sa.CheckConstraint(
            "status IN ('pending','started','done','unknown')",
            name="ck_assistant_steps_status",
        ),
        sa.ForeignKeyConstraint(["job_id"], ["assistant_jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "seq", name="uq_assistant_steps_job_id_seq"),
    )


def downgrade() -> None:
    op.drop_table("assistant_steps")
    op.drop_index("ix_assistant_jobs_thread_id", table_name="assistant_jobs")
    op.drop_index("ix_assistant_jobs_owner_id_status", table_name="assistant_jobs")
    op.drop_table("assistant_jobs")
    op.drop_index("ix_assistant_messages_thread_id_created_at", table_name="assistant_messages")
    op.drop_table("assistant_messages")
    op.drop_index("ix_assistant_threads_owner_id_updated_at", table_name="assistant_threads")
    op.drop_table("assistant_threads")
    op.drop_index("uq_projects_owner_id_assistant", table_name="projects")
    op.drop_constraint("ck_projects_kind", "projects", type_="check")
    op.drop_column("projects", "kind")
