"""A co-editor's release is theirs: an improvement a co-editor approves is `released_by`
"editor", and the version it puts live is the co-editor's in the deploy history (actor
"editor"). Level 8 counts it as a person's release, never the agent's own.

The downgrade records them as the owner's, as before.

Revision ID: 0072
Revises: 0071
"""

from alembic import op

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None

RELEASERS = ("owner", "agent")
DEPLOY_ACTORS = ("owner", "agent", "token")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def upgrade() -> None:
    _swap(
        "improvements",
        "ck_improvements_released_by",
        f"released_by IS NULL OR {_in('released_by', (*RELEASERS, 'editor'))}",
    )
    _swap("deploy_events", "ck_deploy_events_actor", _in("actor", (*DEPLOY_ACTORS, "editor")))


def downgrade() -> None:
    op.execute("UPDATE improvements SET released_by = 'owner' WHERE released_by = 'editor'")
    op.execute("UPDATE deploy_events SET actor = 'owner' WHERE actor = 'editor'")
    _swap(
        "improvements",
        "ck_improvements_released_by",
        f"released_by IS NULL OR {_in('released_by', RELEASERS)}",
    )
    _swap("deploy_events", "ck_deploy_events_actor", _in("actor", DEPLOY_ACTORS))
