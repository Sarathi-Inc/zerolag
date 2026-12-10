"""learning plan 4: AI employees' versions (plan version + learned rules, no build)

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

CHECK = "ck_agent_versions_build_or_rules"


def upgrade() -> None:
    op.add_column("agent_versions", sa.Column("prd_version", sa.Integer(), nullable=True))
    op.add_column("agent_versions", sa.Column("rules", sa.Text(), nullable=True))
    op.alter_column("agent_versions", "build_id", existing_type=sa.String(), nullable=True)
    op.create_check_constraint(
        CHECK,
        "agent_versions",
        "(build_id IS NOT NULL) OR (rules IS NOT NULL AND prd_version IS NOT NULL)",
    )


def downgrade() -> None:
    # Employees' versions have no build: the earlier schema can't hold them.
    op.execute("DELETE FROM agent_versions WHERE build_id IS NULL")
    op.drop_constraint(CHECK, "agent_versions", type_="check")
    op.alter_column("agent_versions", "build_id", existing_type=sa.String(), nullable=False)
    op.drop_column("agent_versions", "rules")
    op.drop_column("agent_versions", "prd_version")
