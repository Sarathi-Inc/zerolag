"""assistant_messages.memory_id: which memory a `memory` message is about, kept plain so that
erasing a memory can find and redact its chat messages (their bodies are sealed)

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assistant_messages", sa.Column("memory_id", sa.String(), nullable=True))
    op.create_index("ix_assistant_messages_memory_id", "assistant_messages", ["memory_id"])


def downgrade() -> None:
    op.drop_index("ix_assistant_messages_memory_id", table_name="assistant_messages")
    op.drop_column("assistant_messages", "memory_id")
