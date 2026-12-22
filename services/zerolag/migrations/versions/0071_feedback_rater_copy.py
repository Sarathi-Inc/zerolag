"""A co-editor's rating of their own AI employee run keeps two forms: the item's content is
the comment and the step that went wrong (what the owner and everyone else read, and all the
learning works from), and `rater_ciphertext` is the run whole, for the co-editor who rated it.

The downgrade drops the rater's copy; the items keep their comment and step.

Revision ID: 0071
Revises: 0070
"""

import sqlalchemy as sa
from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("feedback_items", sa.Column("rater_ciphertext", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("feedback_items", "rater_ciphertext")
