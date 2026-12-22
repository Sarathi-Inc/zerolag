"""A shared skill's editor: `skill_versions.editor_id` names the colleague with an edit share
who saved a version (null: the skill's owner, as every version before).

Revision ID: 0073
Revises: 0072
"""

import sqlalchemy as sa
from alembic import op

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("skill_versions", sa.Column("editor_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "skill_versions_editor_id_fkey",
        "skill_versions",
        "users",
        ["editor_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("skill_versions_editor_id_fkey", "skill_versions", type_="foreignkey")
    op.drop_column("skill_versions", "editor_id")
