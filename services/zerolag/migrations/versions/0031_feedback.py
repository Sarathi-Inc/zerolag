"""feedback plan 2: feedback items (ratings and corrections sorted into saved test cases)

Revision ID: 0031
Revises: 0030
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _now_col(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "feedback_items",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("origin", sa.String(), nullable=True),
        sa.Column("agent_feedback_id", sa.String(), nullable=True),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("rating", sa.String(), nullable=False),
        sa.Column("content_ciphertext", sa.Text(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("label_reason", sa.Text(), nullable=True),
        sa.Column("duplicate_of", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("status_note", sa.Text(), nullable=True),
        sa.Column("draft_ciphertext", sa.Text(), nullable=True),
        sa.Column("case_id", sa.String(), nullable=True),
        sa.Column("version_number", sa.Integer(), nullable=True),
        sa.Column("pushed_status", sa.String(), nullable=True),
        _now_col("created_at"),
        _now_col("updated_at"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["duplicate_of"], ["feedback_items.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["case_id"], ["saved_cases.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "agent_feedback_id", name="uq_feedback_items_agent_fb"),
        sa.CheckConstraint(_in("source", ("owner", "caller")), name="ck_feedback_items_source"),
        sa.CheckConstraint(_in("rating", ("up", "down")), name="ck_feedback_items_rating"),
        sa.CheckConstraint(
            _in("label", ("fix", "preference", "duplicate", "suspicious", "unlabelled")),
            name="ck_feedback_items_label",
        ),
        sa.CheckConstraint(
            _in(
                "status",
                ("received", "case_waiting", "case_added", "preference", "duplicate", "dismissed"),
            ),
            name="ck_feedback_items_status",
        ),
    )
    op.create_index("ix_feedback_items_project_id", "feedback_items", ["project_id"])
    op.create_index("ix_feedback_items_owner_id", "feedback_items", ["owner_id"])
    op.create_table(
        "feedback_sync",
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("cursor", sa.String(), nullable=True),
        _now_col("synced_at"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id"),
    )


def downgrade() -> None:
    op.drop_table("feedback_sync")
    op.drop_table("feedback_items")
