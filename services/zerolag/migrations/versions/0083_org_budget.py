"""An organisation's daily and monthly totals and its time zone. A one-person organisation
takes its member's own caps as its totals (null stays null); a larger one gets no totals, so
only each person's share applies. The time zone is the first admin's.

Revision ID: 0083
Revises: 0082
"""

import sqlalchemy as sa
from alembic import op

revision = "0083"
down_revision = "0082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("organisations", sa.Column("daily_cap_usd", sa.Numeric(12, 6), nullable=True))
    op.add_column("organisations", sa.Column("monthly_cap_usd", sa.Numeric(12, 6), nullable=True))
    op.add_column("organisations", sa.Column("timezone", sa.String(), nullable=True))
    op.execute(
        """
        UPDATE organisations o
        SET daily_cap_usd = u.daily_cap_usd, monthly_cap_usd = u.monthly_cap_usd
        FROM org_members m JOIN users u ON u.id = m.user_id
        WHERE m.org_id = o.id
          AND (SELECT count(*) FROM org_members c WHERE c.org_id = o.id) = 1
        """
    )
    op.execute(
        """
        UPDATE organisations o
        SET timezone = (
            SELECT u.timezone FROM org_members m JOIN users u ON u.id = m.user_id
            WHERE m.org_id = o.id AND m.role = 'admin'
            ORDER BY m.joined_at, m.user_id
            LIMIT 1
        )
        """
    )


def downgrade() -> None:
    op.drop_column("organisations", "timezone")
    op.drop_column("organisations", "monthly_cap_usd")
    op.drop_column("organisations", "daily_cap_usd")
