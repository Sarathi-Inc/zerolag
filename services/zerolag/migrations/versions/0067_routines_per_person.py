"""Level 10 plan 2a: a shared AI employee's routines per person

`employee_routine_people` holds the state of a routine for each person it is shared with
(their switch, cursor, schedule, last run and thread); the owner's state stays on
`employee_routines`. A routine's thread is one per (routine, person).

The downgrade archives the routine threads of people other than the agent's owner and
unlinks them from their routine (they keep their messages), so the one-thread-per-routine
index fits again.

Revision ID: 0067
Revises: 0066
"""

import sqlalchemy as sa
from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None


def _routine_index(columns: list[str]) -> None:
    op.drop_index("uq_assistant_threads_routine_id", table_name="assistant_threads")
    op.create_index(
        "uq_assistant_threads_routine_id",
        "assistant_threads",
        columns,
        unique=True,
        postgresql_where=sa.text("routine_id IS NOT NULL"),
    )


def upgrade() -> None:
    op.create_table(
        "employee_routine_people",
        sa.Column(
            "routine_id",
            sa.String(),
            sa.ForeignKey("employee_routines.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "owner_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("cursor_json", sa.JSON(), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_job_id", sa.String(), nullable=True),
        sa.Column("last_outcome", sa.String(), nullable=True),
        sa.Column(
            "thread_id",
            sa.String(),
            sa.ForeignKey("assistant_threads.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_employee_routine_people_next_run_at", "employee_routine_people", ["next_run_at"]
    )
    _routine_index(["routine_id", "owner_id"])


def downgrade() -> None:
    op.drop_table("employee_routine_people")
    op.execute(
        "UPDATE assistant_threads AS t SET routine_id = NULL, "
        "archived_at = COALESCE(archived_at, now()) "
        "WHERE routine_id IS NOT NULL AND owner_id <> "
        "(SELECT p.owner_id FROM projects AS p WHERE p.id = t.agent_id)"
    )
    _routine_index(["routine_id"])
