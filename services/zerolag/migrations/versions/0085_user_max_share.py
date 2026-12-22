"""The platform admin's per-person daily cap is also a ceiling an organisation admin can't
set a share above (`users.max_share_usd`). Every explicit daily cap so far was set by
Zerolag, so it becomes that person's ceiling.

Revision ID: 0085
Revises: 0084
"""

import sqlalchemy as sa
from alembic import op

revision = "0085"
down_revision = "0084"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("max_share_usd", sa.Numeric(12, 6), nullable=True))
    op.execute("UPDATE users SET max_share_usd = daily_cap_usd WHERE daily_cap_usd IS NOT NULL")


def downgrade() -> None:
    op.drop_column("users", "max_share_usd")
