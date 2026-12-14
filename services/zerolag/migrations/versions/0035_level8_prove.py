"""Level 8 prove: test pools, the autonomy settings, the release gate's columns

Revision ID: 0035
Revises: 0034
"""

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

OLD_SOURCES = ("build", "owner", "feedback")
NEW_SOURCES = (*OLD_SOURCES, "generated")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def upgrade() -> None:
    # Existing cases are Learn cases.
    op.add_column(
        "saved_cases",
        sa.Column("pool", sa.String(), nullable=False, server_default="learn"),
    )
    op.create_check_constraint(
        "ck_saved_cases_pool", "saved_cases", _in("pool", ("learn", "hidden", "core"))
    )
    _swap_check("saved_cases", "ck_saved_cases_source", _in("source", NEW_SOURCES))

    op.create_table(
        "agent_autonomy",
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("standing", sa.String(), nullable=False),
        sa.Column("clean_releases", sa.Integer(), nullable=False),
        sa.Column("last_rollback_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pools_status", sa.String(), nullable=False),
        sa.Column("pools_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id"),
        sa.CheckConstraint(
            _in("mode", ("earned", "suggest", "off")), name="ck_agent_autonomy_mode"
        ),
        sa.CheckConstraint(
            _in("standing", ("suggest", "automatic")), name="ck_agent_autonomy_standing"
        ),
        sa.CheckConstraint(
            _in("pools_status", ("none", "generating", "ready", "failed")),
            name="ck_agent_autonomy_pools",
        ),
    )
    op.create_index("ix_agent_autonomy_owner_id", "agent_autonomy", ["owner_id"])

    op.add_column(
        "improvements",
        sa.Column("trigger", sa.String(), nullable=False, server_default="owner"),
    )
    op.create_check_constraint(
        "ck_improvements_trigger",
        "improvements",
        _in("trigger", ("owner", "fixes", "weekly", "drift")),
    )
    op.add_column("improvements", sa.Column("gate_passed", sa.Boolean(), nullable=True))
    op.add_column("improvements", sa.Column("gate_rule", sa.String(), nullable=True))
    op.add_column("improvements", sa.Column("scorecard_ciphertext", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("improvements", "scorecard_ciphertext")
    op.drop_column("improvements", "gate_rule")
    op.drop_column("improvements", "gate_passed")
    op.drop_constraint("ck_improvements_trigger", "improvements", type_="check")
    op.drop_column("improvements", "trigger")
    op.drop_index("ix_agent_autonomy_owner_id", table_name="agent_autonomy")
    op.drop_table("agent_autonomy")
    # The earlier schema has no generated cases and no pools.
    op.execute("DELETE FROM saved_cases WHERE source = 'generated'")
    _swap_check("saved_cases", "ck_saved_cases_source", _in("source", OLD_SOURCES))
    op.drop_constraint("ck_saved_cases_pool", "saved_cases", type_="check")
    op.drop_column("saved_cases", "pool")
