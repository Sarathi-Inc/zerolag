"""Co-editors as an actor and a source: "editor" on feedback items, saved cases, Changes lines
and improvements (trusted like the owner's own), and a co-editor (a person share) is always
at edit level. A Changes line keeps who did it (`agent_changes.actor_id`), so a co-editor's
or collaborator's line names them.

The downgrade records a co-editor's rows as a collaborator's (the closest earlier actor) and
drops `actor_id`.

Revision ID: 0070
Revises: 0069
"""

import sqlalchemy as sa
from alembic import op

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None

# (table, column, check name, the values before 0070)
CHECKS = (
    (
        "feedback_items",
        "source",
        "ck_feedback_items_source",
        ("owner", "caller", "rollback", "drift", "collaborator", "handoff", "token", "user"),
    ),
    (
        "saved_cases",
        "source",
        "ck_saved_cases_source",
        ("build", "owner", "feedback", "generated", "collaborator", "token"),
    ),
    (
        "agent_changes",
        "actor",
        "ck_agent_changes_actor",
        ("owner", "agent", "collaborator", "token"),
    ),
    (
        "improvements",
        "trigger",
        "ck_improvements_trigger",
        ("owner", "fixes", "weekly", "drift", "tidy", "collaborator", "token"),
    ),
)


def _swap(table: str, column: str, name: str, values: tuple[str, ...]) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, f"{column} IN ({','.join(repr(v) for v in values)})")


def upgrade() -> None:
    for table, column, name, before in CHECKS:
        _swap(table, column, name, (*before, "editor"))
    op.create_check_constraint(
        "ck_shares_person_edit", "shares", "audience_kind <> 'person' OR level = 'edit'"
    )
    op.add_column(
        "agent_changes",
        sa.Column(
            "actor_id",
            sa.String(),
            sa.ForeignKey("users.id", name="agent_changes_actor_id_fkey", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("agent_changes", "actor_id")
    op.drop_constraint("ck_shares_person_edit", "shares", type_="check")
    for table, column, name, before in CHECKS:
        op.execute(f"UPDATE {table} SET {column} = 'collaborator' WHERE {column} = 'editor'")
        _swap(table, column, name, before)
