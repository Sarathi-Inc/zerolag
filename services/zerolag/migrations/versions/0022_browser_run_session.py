"""browser_runs.session_id and the `browser` token purpose

A run's provider session id is kept so a restart can close it. A browser run's own model
token (for a dev or test caller) has the `browser` purpose.

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

OLD = "purpose IN ('builder','preview','agent','dev','knowledge')"
NEW = "purpose IN ('builder','preview','agent','dev','knowledge','browser')"


def upgrade() -> None:
    op.add_column("browser_runs", sa.Column("session_id", sa.String(), nullable=True))
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", NEW)


def downgrade() -> None:
    # Their usage rows are metering: keep them, under the generic API purpose.
    op.execute("UPDATE model_tokens SET purpose = 'dev' WHERE purpose = 'browser'")
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", OLD)
    op.drop_column("browser_runs", "session_id")
