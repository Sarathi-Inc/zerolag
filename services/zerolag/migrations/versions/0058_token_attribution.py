"""What a personal token did is its own: feedback, saved cases, Changes lines and improvements
take the "token" source, actor or trigger (never the owner's own, which Level 8 trusts)

The downgrade records them as the owner's, as before.

Revision ID: 0058
Revises: 0057
"""

from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None

# (table, constraint, column, values before)
CHECKS = (
    (
        "feedback_items",
        "ck_feedback_items_source",
        "source",
        ("owner", "caller", "rollback", "drift", "collaborator", "handoff"),
    ),
    (
        "saved_cases",
        "ck_saved_cases_source",
        "source",
        ("build", "owner", "feedback", "generated", "collaborator"),
    ),
    ("agent_changes", "ck_agent_changes_actor", "actor", ("owner", "agent", "collaborator")),
    (
        "improvements",
        "ck_improvements_trigger",
        "trigger",
        ("owner", "fixes", "weekly", "drift", "tidy", "collaborator"),
    ),
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def upgrade() -> None:
    for table, name, column, values in CHECKS:
        _swap_check(table, name, _in(column, (*values, "token")))


def downgrade() -> None:
    for table, name, column, values in CHECKS:
        op.execute(f"UPDATE {table} SET {column} = 'owner' WHERE {column} = 'token'")
        _swap_check(table, name, _in(column, values))
