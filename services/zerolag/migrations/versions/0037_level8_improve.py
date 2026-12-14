"""Level 8 improve by itself: triggers, who released, builder requests, the daily budget, and
the agent's own rollbacks told apart from its automatic releases

Revision ID: 0037
Revises: 0036
"""

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

OLD_TRIGGERS = ("owner", "fixes", "weekly", "drift")
NEW_TRIGGERS = (*OLD_TRIGGERS, "tidy")
OLD_SOURCES = ("owner", "caller", "rollback")
NEW_SOURCES = (*OLD_SOURCES, "drift")
OLD_NOTICE_KINDS = (
    "rolled_back",
    "rollback_failed",
    "shadow_failed",
    "canary_failed",
    "paused",
    "watch_report",
    "rebuild_warning",
)
NEW_NOTICE_KINDS = (
    *OLD_NOTICE_KINDS,
    "released",
    "needs_you",
    "promoted",
    "builder_request",
    "drift",
    "judge_check",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def upgrade() -> None:
    _swap_check("improvements", "ck_improvements_trigger", _in("trigger", NEW_TRIGGERS))
    op.add_column("improvements", sa.Column("builder_request", sa.Text(), nullable=True))
    op.add_column("improvements", sa.Column("released_by", sa.String(), nullable=True))
    op.add_column("improvements", sa.Column("ask_reason", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_improvements_released_by",
        "improvements",
        f"released_by IS NULL OR {_in('released_by', ('owner', 'agent'))}",
    )
    # Every approval so far was the owner's.
    op.execute("UPDATE improvements SET released_by = 'owner' WHERE status = 'approved'")

    op.add_column("agent_autonomy", sa.Column("auto_day", sa.Date(), nullable=True))
    op.add_column(
        "agent_autonomy",
        sa.Column("auto_started", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "agent_autonomy", sa.Column("weekly_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("agent_autonomy", sa.Column("tidy_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column(
        "deploy_events",
        sa.Column("rollback", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # Until now the agent moved itself only to roll back.
    op.execute("UPDATE deploy_events SET rollback = true WHERE actor = 'agent'")

    _swap_check("feedback_items", "ck_feedback_items_source", _in("source", NEW_SOURCES))
    _swap_check("notices", "ck_notices_kind", _in("kind", NEW_NOTICE_KINDS))


def downgrade() -> None:
    # The earlier schema has none of these.
    op.execute(f"DELETE FROM notices WHERE NOT ({_in('kind', OLD_NOTICE_KINDS)})")
    _swap_check("notices", "ck_notices_kind", _in("kind", OLD_NOTICE_KINDS))
    op.execute("DELETE FROM feedback_items WHERE source = 'drift'")
    _swap_check("feedback_items", "ck_feedback_items_source", _in("source", OLD_SOURCES))
    # An automatic release reads as the owner's in the earlier schema (agent meant rollback).
    op.execute("UPDATE deploy_events SET actor = 'owner' WHERE actor = 'agent' AND NOT rollback")
    op.drop_column("deploy_events", "rollback")
    op.drop_column("agent_autonomy", "tidy_at")
    op.drop_column("agent_autonomy", "weekly_at")
    op.drop_column("agent_autonomy", "auto_started")
    op.drop_column("agent_autonomy", "auto_day")
    op.drop_constraint("ck_improvements_released_by", "improvements", type_="check")
    op.drop_column("improvements", "ask_reason")
    op.drop_column("improvements", "released_by")
    op.drop_column("improvements", "builder_request")
    op.execute("DELETE FROM improvements WHERE trigger = 'tidy'")
    _swap_check("improvements", "ck_improvements_trigger", _in("trigger", OLD_TRIGGERS))
