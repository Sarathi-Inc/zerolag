"""A deploy a personal token made at once (its confirmations off) is its own in the deploy
history: deploy events take the "token" actor

The downgrade records them as the owner's, as before.

Revision ID: 0059
Revises: 0058
"""

from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None

BEFORE = ("owner", "agent")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(expr: str) -> None:
    op.drop_constraint("ck_deploy_events_actor", "deploy_events", type_="check")
    op.create_check_constraint("ck_deploy_events_actor", "deploy_events", expr)


def upgrade() -> None:
    _swap_check(_in("actor", (*BEFORE, "token")))


def downgrade() -> None:
    op.execute("UPDATE deploy_events SET actor = 'owner' WHERE actor = 'token'")
    _swap_check(_in("actor", BEFORE))
