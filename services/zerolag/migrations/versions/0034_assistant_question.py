"""Delegate asks: a message may be a `question` (the Assistant's ask_person)

Revision ID: 0034
Revises: 0033
"""

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

CHECK = "ck_assistant_messages_kind"
OLD_KINDS = (
    "kind IN ('text','plan','progress','approval','browser','employee','memory','result','error')"
)
NEW_KINDS = (
    "kind IN ('text','plan','progress','approval','browser','employee','memory','question',"
    "'result','error')"
)


def upgrade() -> None:
    op.drop_constraint(CHECK, "assistant_messages", type_="check")
    op.create_check_constraint(CHECK, "assistant_messages", NEW_KINDS)


def downgrade() -> None:
    # The earlier schema can't hold a question.
    op.execute("DELETE FROM assistant_messages WHERE kind = 'question'")
    op.drop_constraint(CHECK, "assistant_messages", type_="check")
    op.create_check_constraint(CHECK, "assistant_messages", OLD_KINDS)
