"""Scoped "always allow" rules, a daily limit per agent, and the rule behind each auto call

- `standing_permissions`: a surrogate `id` primary key, `scope_kind` (any, sql, recipients),
  `scope` (JSON) and `scope_key` (its hash, in the unique key). Existing rows become `any`,
  except rules on SQL actions, which are dropped (they need a table and a project now).
- `projects.auto_daily_limit` (default 200, 0 to 2,000).
- `app_calls.rule_id` and an index to count an agent's automatic calls.
- `approval_items.note` (why a call became a card, e.g. the daily limit).

Revision ID: 0055
Revises: 0054
"""

import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None

ANY_KEY = "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
SQL_ACTIONS = ("SUPABASE_BETA_RUN_SQL_QUERY",)


def upgrade() -> None:
    op.execute(
        sa.text("DELETE FROM standing_permissions WHERE action IN :a").bindparams(
            sa.bindparam("a", value=SQL_ACTIONS, expanding=True)
        )
    )
    op.add_column("standing_permissions", sa.Column("id", sa.String(), nullable=True))
    op.add_column(
        "standing_permissions",
        sa.Column("scope_kind", sa.String(), server_default="any", nullable=False),
    )
    op.add_column(
        "standing_permissions",
        sa.Column("scope", sa.JSON(), server_default=sa.text("'{}'::json"), nullable=False),
    )
    op.add_column(
        "standing_permissions",
        sa.Column("scope_key", sa.String(), server_default=ANY_KEY, nullable=False),
    )
    op.execute(
        "UPDATE standing_permissions SET id = 'spr_' || md5(random()::text || clock_timestamp()::text || owner_id || agent_id || app || action)"
    )
    op.alter_column("standing_permissions", "id", nullable=False)
    op.alter_column("standing_permissions", "scope", server_default=None)
    op.alter_column("standing_permissions", "scope_key", server_default=None)
    op.drop_constraint("standing_permissions_pkey", "standing_permissions", type_="primary")
    op.create_primary_key("standing_permissions_pkey", "standing_permissions", ["id"])
    op.create_unique_constraint(
        "uq_standing_permissions_rule",
        "standing_permissions",
        ["owner_id", "agent_id", "app", "action", "scope_kind", "scope_key"],
    )
    op.create_check_constraint(
        "ck_standing_permissions_scope_kind",
        "standing_permissions",
        "scope_kind IN ('any','sql','recipients')",
    )
    op.create_index(
        "ix_standing_permissions_owner_agent", "standing_permissions", ["owner_id", "agent_id"]
    )

    op.add_column(
        "projects",
        sa.Column("auto_daily_limit", sa.Integer(), server_default=sa.text("200"), nullable=False),
    )
    op.create_check_constraint(
        "ck_projects_auto_daily_limit", "projects", "auto_daily_limit BETWEEN 0 AND 2000"
    )

    op.add_column("app_calls", sa.Column("rule_id", sa.String(), nullable=True))
    op.create_index(
        "ix_app_calls_agent_id_outcome_created_at",
        "app_calls",
        ["agent_id", "outcome", "created_at"],
    )
    op.add_column("approval_items", sa.Column("note", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("approval_items", "note")
    op.drop_index("ix_app_calls_agent_id_outcome_created_at", table_name="app_calls")
    op.drop_column("app_calls", "rule_id")
    op.drop_constraint("ck_projects_auto_daily_limit", "projects", type_="check")
    op.drop_column("projects", "auto_daily_limit")

    # Narrow rules can't be expressed as the old (agent, app, action) rule: drop them.
    op.execute("DELETE FROM standing_permissions WHERE scope_kind <> 'any'")
    op.drop_index("ix_standing_permissions_owner_agent", table_name="standing_permissions")
    op.drop_constraint("ck_standing_permissions_scope_kind", "standing_permissions", type_="check")
    op.drop_constraint("uq_standing_permissions_rule", "standing_permissions", type_="unique")
    op.drop_constraint("standing_permissions_pkey", "standing_permissions", type_="primary")
    op.create_primary_key(
        "standing_permissions_pkey",
        "standing_permissions",
        ["owner_id", "agent_id", "app", "action"],
    )
    op.drop_column("standing_permissions", "scope_key")
    op.drop_column("standing_permissions", "scope")
    op.drop_column("standing_permissions", "scope_kind")
    op.drop_column("standing_permissions", "id")
