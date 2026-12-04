"""app_calls outcome: add 'pending' (waiting for approval) and 'auto_approved' (standing permission)

Revision ID: 0018
Revises: 0017
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_app_calls_outcome", "app_calls", type_="check")
    op.create_check_constraint(
        "ck_app_calls_outcome",
        "app_calls",
        "outcome IN ('ok','refused','error','pending','auto_approved')",
    )


def downgrade() -> None:
    op.execute("UPDATE app_calls SET outcome = 'refused' WHERE outcome = 'pending'")
    op.execute("UPDATE app_calls SET outcome = 'ok' WHERE outcome = 'auto_approved'")
    op.drop_constraint("ck_app_calls_outcome", "app_calls", type_="check")
    op.create_check_constraint(
        "ck_app_calls_outcome", "app_calls", "outcome IN ('ok','refused','error')"
    )
