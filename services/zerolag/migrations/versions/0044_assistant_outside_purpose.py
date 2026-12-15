"""The `assistant_outside` token purpose: Delegate's outside tasks (a personal token's)

They act as the Assistant but spend from the agents' share of the daily cap.

Revision ID: 0044
Revises: 0043
"""

from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

OLD_PURPOSES = (
    "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant',"
    "'employee','memory','judge','improver')"
)
NEW_PURPOSES = (
    "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant',"
    "'assistant_outside','employee','memory','judge','improver')"
)


def _swap_check(expr: str) -> None:
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", expr)


def upgrade() -> None:
    _swap_check(NEW_PURPOSES)


def downgrade() -> None:
    # Their usage rows are metering: keep them, under the Assistant's own purpose. Revoked,
    # so none lives on.
    op.execute(
        "UPDATE model_tokens SET purpose = 'assistant', revoked_at = coalesce(revoked_at, now()) "
        "WHERE purpose = 'assistant_outside'"
    )
    _swap_check(OLD_PURPOSES)
