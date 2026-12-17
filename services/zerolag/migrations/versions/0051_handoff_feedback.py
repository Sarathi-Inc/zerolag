"""Level 9: a sent-back hand-off is feedback for its member

Feedback items take the "handoff" source and the hand-off whose answer was sent back (at most
one item per hand-off). The downgrade deletes the "handoff" items.

Revision ID: 0051
Revises: 0050
"""

import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None

BEFORE = ("owner", "caller", "rollback", "drift", "collaborator")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(expr: str) -> None:
    op.drop_constraint("ck_feedback_items_source", "feedback_items", type_="check")
    op.create_check_constraint("ck_feedback_items_source", "feedback_items", expr)


def upgrade() -> None:
    _swap_check(_in("source", (*BEFORE, "handoff")))
    op.add_column(
        "feedback_items",
        sa.Column(
            "handoff_id",
            sa.String(),
            sa.ForeignKey(
                "handoffs.id", ondelete="SET NULL", name="feedback_items_handoff_id_fkey"
            ),
        ),
    )
    op.create_index(
        "uq_feedback_items_handoff_id",
        "feedback_items",
        ["handoff_id"],
        unique=True,
        postgresql_where=sa.text("handoff_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM feedback_items WHERE source = 'handoff'")
    op.drop_index("uq_feedback_items_handoff_id", table_name="feedback_items")
    op.drop_constraint("feedback_items_handoff_id_fkey", "feedback_items", type_="foreignkey")
    op.drop_column("feedback_items", "handoff_id")
    _swap_check(_in("source", BEFORE))
