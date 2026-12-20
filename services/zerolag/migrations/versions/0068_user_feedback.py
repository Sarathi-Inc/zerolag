"""Feedback from people using a shared AI employee: the "user" source and who rated
(`feedback_items.rater_id`). Their items keep only the comment and the step that went wrong.

The downgrade deletes those items: they were never the owner's own.

Revision ID: 0068
Revises: 0067
"""

import sqlalchemy as sa
from alembic import op

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None

BEFORE = ("owner", "caller", "rollback", "drift", "collaborator", "handoff", "token")


def _in(values: tuple[str, ...]) -> str:
    return f"source IN ({','.join(repr(v) for v in values)})"


def _swap_check(values: tuple[str, ...]) -> None:
    op.drop_constraint("ck_feedback_items_source", "feedback_items", type_="check")
    op.create_check_constraint("ck_feedback_items_source", "feedback_items", _in(values))


def upgrade() -> None:
    op.add_column(
        "feedback_items",
        sa.Column(
            "rater_id",
            sa.String(),
            sa.ForeignKey("users.id", name="feedback_items_rater_id_fkey", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index("ix_feedback_items_rater_id", "feedback_items", ["rater_id"])
    _swap_check((*BEFORE, "user"))


def downgrade() -> None:
    op.execute("DELETE FROM feedback_items WHERE source = 'user'")
    _swap_check(BEFORE)
    op.drop_index("ix_feedback_items_rater_id", table_name="feedback_items")
    op.drop_column("feedback_items", "rater_id")
