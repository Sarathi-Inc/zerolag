"""Level 9: hand-offs between the owner's agents, and each employee's Can ask list

Revision ID: 0048
Revises: 0047
"""

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "handoffs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "root_job_id",
            sa.String(),
            sa.ForeignKey("assistant_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "caller_job_id",
            sa.String(),
            sa.ForeignKey("assistant_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("caller_seq", sa.Integer(), nullable=False),
        sa.Column("caller_agent_id", sa.String(), nullable=False),
        sa.Column(
            "callee_project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("callee_kind", sa.String(), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("chain", sa.JSON(), nullable=False),
        sa.Column("send_back_of", sa.String(), sa.ForeignKey("handoffs.id", ondelete="SET NULL")),
        sa.Column(
            "thread_id", sa.String(), sa.ForeignKey("assistant_threads.id", ondelete="SET NULL")
        ),
        sa.Column("job_id", sa.String(), sa.ForeignKey("assistant_jobs.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("input_json", sa.Text(), nullable=False),
        sa.Column("result_json", sa.Text()),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("outside", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('queued','running','done','failed','stopped')", name="ck_handoffs_status"
        ),
        sa.CheckConstraint("callee_kind IN ('employee','agent')", name="ck_handoffs_callee_kind"),
        sa.CheckConstraint("depth BETWEEN 1 AND 3", name="ck_handoffs_depth"),
    )
    op.create_index("ix_handoffs_root_job_id", "handoffs", ["root_job_id"])
    op.create_index("ix_handoffs_owner_id_status", "handoffs", ["owner_id", "status"])
    op.create_index("ix_handoffs_job_id", "handoffs", ["job_id"])

    op.create_table(
        "employee_can_ask",
        sa.Column(
            "employee_project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "member_project_id",
            sa.String(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_index(
        "ix_employee_can_ask_member_project_id", "employee_can_ask", ["member_project_id"]
    )

    op.add_column("assistant_jobs", sa.Column("handoff_id", sa.String()))
    op.create_foreign_key(
        "fk_assistant_jobs_handoff",
        "assistant_jobs",
        "handoffs",
        ["handoff_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_assistant_jobs_handoff_id", "assistant_jobs", ["handoff_id"])
    op.add_column(
        "assistant_threads",
        sa.Column("handoff", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("approvals", sa.Column("handoff_id", sa.String()))


def downgrade() -> None:
    op.drop_column("approvals", "handoff_id")
    op.drop_column("assistant_threads", "handoff")
    op.drop_index("ix_assistant_jobs_handoff_id", table_name="assistant_jobs")
    op.drop_constraint("fk_assistant_jobs_handoff", "assistant_jobs", type_="foreignkey")
    op.drop_column("assistant_jobs", "handoff_id")
    op.drop_index("ix_employee_can_ask_member_project_id", table_name="employee_can_ask")
    op.drop_table("employee_can_ask")
    op.drop_index("ix_handoffs_job_id", table_name="handoffs")
    op.drop_index("ix_handoffs_owner_id_status", table_name="handoffs")
    op.drop_index("ix_handoffs_root_job_id", table_name="handoffs")
    op.drop_table("handoffs")
