"""Sharing: a collaborator's feedback, saved cases, Changes lines and improvements are theirs

Revision ID: 0042
Revises: 0041
"""

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

# (table, constraint, column, values before, the value they fall back to on downgrade)
CHECKS = (
    (
        "feedback_items",
        "ck_feedback_items_source",
        "source",
        ("owner", "caller", "rollback", "drift"),
        "owner",
    ),
    (
        "saved_cases",
        "ck_saved_cases_source",
        "source",
        ("build", "owner", "feedback", "generated"),
        "owner",
    ),
    ("agent_changes", "ck_agent_changes_actor", "actor", ("owner", "agent"), "owner"),
    (
        "improvements",
        "ck_improvements_trigger",
        "trigger",
        ("owner", "fixes", "weekly", "drift", "tidy"),
        "owner",
    ),
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def upgrade() -> None:
    for table, name, column, values, _back in CHECKS:
        _swap_check(table, name, _in(column, (*values, "collaborator")))


def downgrade() -> None:
    for table, name, column, values, back in CHECKS:
        op.execute(f"UPDATE {table} SET {column} = '{back}' WHERE {column} = 'collaborator'")
        _swap_check(table, name, _in(column, values))
