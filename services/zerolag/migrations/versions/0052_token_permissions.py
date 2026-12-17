"""Personal tokens hold permissions and reach over agents

Replaces `all_employees`, `employee_ids` and `delegate` with `permissions`, `all_agents`,
`project_ids`, `daily_cap_usd` and `confirm_risky`. Existing tokens keep exactly their reach:
`use` on the employees they reached, `delegate` if their switch was on. The downgrade maps back
(`use` to the employees of the reached agents, `delegate` to the switch).

Revision ID: 0052
Revises: 0051
"""

import json
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def migrate_rows(conn) -> None:
    """Fill the new columns of every token from its old ones."""
    from zerolag.config import Settings

    default_cap = Settings().default_daily_cap_usd
    rows = conn.execute(
        sa.text(
            "SELECT t.id, t.owner_id, t.all_employees, t.employee_ids, t.delegate, "
            "u.daily_cap_usd FROM personal_tokens t JOIN users u ON u.id = t.owner_id"
        )
    ).all()
    for tid, owner_id, all_employees, employee_ids, delegate, user_cap in rows:
        if isinstance(employee_ids, str):
            employee_ids = json.loads(employee_ids)
        employee_ids = list(employee_ids or [])
        project_ids: list[str] = []
        if not all_employees and employee_ids:
            project_ids = list(
                conn.execute(
                    sa.text(
                        "SELECT project_id FROM employees WHERE owner_id = :o "
                        "AND id = ANY(:ids) ORDER BY created_at, id"
                    ),
                    {"o": owner_id, "ids": employee_ids},
                ).scalars()
            )
        uses = bool(all_employees or project_ids)
        permissions = (["use"] if uses else []) + (["delegate"] if delegate else [])
        cap = Decimal(user_cap) if user_cap is not None else default_cap
        conn.execute(
            sa.text(
                "UPDATE personal_tokens SET permissions = CAST(:perms AS json), "
                "all_agents = :all_agents, project_ids = CAST(:pids AS json), "
                "daily_cap_usd = :cap, confirm_risky = true WHERE id = :id"
            ),
            {
                "perms": json.dumps(permissions),
                "all_agents": bool(all_employees),
                "pids": json.dumps(project_ids),
                "cap": cap.quantize(Decimal("0.01")),
                "id": tid,
            },
        )


def upgrade() -> None:
    op.add_column(
        "personal_tokens",
        sa.Column("permissions", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column(
        "personal_tokens",
        sa.Column("all_agents", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "personal_tokens",
        sa.Column("project_ids", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column("personal_tokens", sa.Column("daily_cap_usd", sa.Numeric(10, 2)))
    op.add_column(
        "personal_tokens",
        sa.Column("confirm_risky", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    migrate_rows(op.get_bind())
    op.alter_column("personal_tokens", "daily_cap_usd", nullable=False)
    op.alter_column("personal_tokens", "permissions", server_default=None)
    op.alter_column("personal_tokens", "project_ids", server_default=None)
    op.drop_column("personal_tokens", "all_employees")
    op.drop_column("personal_tokens", "employee_ids")
    op.drop_column("personal_tokens", "delegate")


def downgrade() -> None:
    op.add_column(
        "personal_tokens",
        sa.Column("all_employees", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "personal_tokens",
        sa.Column("employee_ids", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.add_column(
        "personal_tokens",
        sa.Column("delegate", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, owner_id, permissions, all_agents, project_ids FROM personal_tokens")
    ).all()
    for tid, owner_id, permissions, all_agents, project_ids in rows:
        permissions = json.loads(permissions) if isinstance(permissions, str) else permissions
        project_ids = json.loads(project_ids) if isinstance(project_ids, str) else project_ids
        uses = "use" in (permissions or [])
        ids: list[str] = []
        if uses and not all_agents and project_ids:
            ids = list(
                conn.execute(
                    sa.text(
                        "SELECT id FROM employees WHERE owner_id = :o "
                        "AND project_id = ANY(:pids) ORDER BY created_at, id"
                    ),
                    {"o": owner_id, "pids": list(project_ids)},
                ).scalars()
            )
        conn.execute(
            sa.text(
                "UPDATE personal_tokens SET all_employees = :a, "
                "employee_ids = CAST(:ids AS json), delegate = :d WHERE id = :id"
            ),
            {
                "a": bool(uses and all_agents),
                "ids": json.dumps(ids),
                "d": "delegate" in (permissions or []),
                "id": tid,
            },
        )
    op.alter_column("personal_tokens", "all_employees", server_default=None)
    op.alter_column("personal_tokens", "employee_ids", server_default=None)
    op.alter_column("personal_tokens", "delegate", server_default=None)
    op.drop_column("personal_tokens", "confirm_risky")
    op.drop_column("personal_tokens", "daily_cap_usd")
    op.drop_column("personal_tokens", "project_ids")
    op.drop_column("personal_tokens", "all_agents")
    op.drop_column("personal_tokens", "permissions")
