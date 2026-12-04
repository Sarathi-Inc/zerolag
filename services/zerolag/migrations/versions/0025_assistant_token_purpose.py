"""The `assistant` token purpose

The owner's Assistant runs on `assistant` tokens: gated like an agent's, but its spend
counts toward the owner's daily cap only, not the deployed agents' share of it.

Revision ID: 0025
Revises: 0024
"""

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

OLD = "purpose IN ('builder','preview','agent','dev','knowledge','browser')"
NEW = "purpose IN ('builder','preview','agent','dev','knowledge','browser','assistant')"


def upgrade() -> None:
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", NEW)


def downgrade() -> None:
    # Their usage rows are metering: keep them, under the generic API purpose.
    op.execute("UPDATE model_tokens SET purpose = 'dev' WHERE purpose = 'assistant'")
    op.drop_constraint("ck_model_tokens_purpose", "model_tokens", type_="check")
    op.create_check_constraint("ck_model_tokens_purpose", "model_tokens", OLD)
