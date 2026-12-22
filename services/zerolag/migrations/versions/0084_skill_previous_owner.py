"""A skill handed over to a colleague remembers who had it and under which name
(`previous_owner_id`, `previous_name`), so a colleague's agent that pinned it by its old
owner still finds it.

Revision ID: 0084
Revises: 0083
"""

import sqlalchemy as sa
from alembic import op

revision = "0084"
down_revision = "0083"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("skills", sa.Column("previous_owner_id", sa.String(), nullable=True))
    op.add_column("skills", sa.Column("previous_name", sa.String(), nullable=True))
    op.create_index("ix_skills_previous_owner_id", "skills", ["previous_owner_id"])


def downgrade() -> None:
    op.drop_index("ix_skills_previous_owner_id", table_name="skills")
    op.drop_column("skills", "previous_name")
    op.drop_column("skills", "previous_owner_id")
