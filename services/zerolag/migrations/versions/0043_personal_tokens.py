"""Personal tokens: the owner's own AI tools reach their employees and Delegate

A task from outside is started by an employee key or by a personal token (exactly one); a
token's task may have no employee (a Delegate task) and may end with a sealed question.

Revision ID: 0043
Revises: 0042
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "personal_tokens",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "owner_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False, unique=True),
        sa.Column("all_employees", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("employee_ids", sa.JSON(), nullable=False),
        sa.Column("delegate", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_personal_tokens_owner_id", "personal_tokens", ["owner_id"])
    op.add_column(
        "employee_tasks",
        sa.Column(
            "token_id",
            sa.String(),
            sa.ForeignKey("personal_tokens.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column("employee_tasks", sa.Column("question_json", sa.Text(), nullable=True))
    op.alter_column("employee_tasks", "key_id", existing_type=sa.String(), nullable=True)
    op.alter_column("employee_tasks", "employee_id", existing_type=sa.String(), nullable=True)
    op.create_check_constraint(
        "ck_employee_tasks_one_caller", "employee_tasks", "(key_id IS NULL) <> (token_id IS NULL)"
    )
    op.create_check_constraint(
        "ck_employee_tasks_employee",
        "employee_tasks",
        "employee_id IS NOT NULL OR token_id IS NOT NULL",
    )
    op.create_unique_constraint(
        "uq_employee_tasks_token_id_idem", "employee_tasks", ["token_id", "idempotency_key"]
    )


def downgrade() -> None:
    # Tasks a token started have no key to fall back to: they go with the tokens.
    op.execute("DELETE FROM employee_tasks WHERE token_id IS NOT NULL")
    # So are Delegate's outside threads (only a token starts them): without their tasks they'd
    # show in Delegate's history unlabelled. Their jobs, steps and messages cascade.
    op.execute("DELETE FROM assistant_threads WHERE outside AND agent_id IS NULL")
    op.drop_constraint("uq_employee_tasks_token_id_idem", "employee_tasks", type_="unique")
    op.drop_constraint("ck_employee_tasks_employee", "employee_tasks", type_="check")
    op.drop_constraint("ck_employee_tasks_one_caller", "employee_tasks", type_="check")
    op.alter_column("employee_tasks", "employee_id", existing_type=sa.String(), nullable=False)
    op.alter_column("employee_tasks", "key_id", existing_type=sa.String(), nullable=False)
    op.drop_column("employee_tasks", "question_json")
    op.drop_column("employee_tasks", "token_id")
    op.drop_index("ix_personal_tokens_owner_id", table_name="personal_tokens")
    op.drop_table("personal_tokens")
