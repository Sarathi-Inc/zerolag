"""organisations: members, departments, invites, and a one-person organisation for every user

Revision ID: 0064
Revises: 0063
"""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "organisations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "org_members",
        sa.Column(
            "org_id",
            sa.String(),
            sa.ForeignKey("organisations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('admin','member')", name="ck_org_members_role"),
        sa.UniqueConstraint("user_id", name="uq_org_members_user_id"),
    )
    op.create_table(
        "departments",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "org_id",
            sa.String(),
            sa.ForeignKey("organisations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_departments_org_id", "departments", ["org_id"])
    op.create_index(
        "uq_departments_org_lower_name",
        "departments",
        ["org_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_index(
        "uq_departments_one_default",
        "departments",
        ["org_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )
    op.create_table(
        "department_members",
        sa.Column(
            "department_id",
            sa.String(),
            sa.ForeignKey("departments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_index("ix_department_members_user_id", "department_members", ["user_id"])
    op.create_table(
        "org_invites",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "org_id",
            sa.String(),
            sa.ForeignKey("organisations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column(
            "invited_by", sa.String(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('admin','member')", name="ck_org_invites_role"),
    )
    op.create_index("ix_org_invites_org_id", "org_invites", ["org_id"])
    op.create_index("ix_org_invites_email", "org_invites", ["email"])
    backfill(op.get_bind())


def backfill(conn: sa.engine.Connection) -> None:
    """Give every user without an organisation a one-person one. Safe to run again."""
    users = conn.execute(
        sa.text(
            "SELECT u.id FROM users u "
            "WHERE NOT EXISTS (SELECT 1 FROM org_members m WHERE m.user_id = u.id)"
        )
    ).fetchall()
    for (user_id,) in users:
        org_id = f"org_{uuid4().hex}"
        conn.execute(
            sa.text("INSERT INTO organisations (id, name, created_at) VALUES (:i, :n, now())"),
            {"i": org_id, "n": "My organisation"},
        )
        conn.execute(
            sa.text(
                "INSERT INTO org_members (org_id, user_id, role, joined_at) "
                "VALUES (:o, :u, 'admin', now())"
            ),
            {"o": org_id, "u": user_id},
        )
        conn.execute(
            sa.text(
                "INSERT INTO departments (id, org_id, name, is_default, created_at) "
                "VALUES (:i, :o, 'Everyone', true, now())"
            ),
            {"i": f"dep_{uuid4().hex}", "o": org_id},
        )


def downgrade() -> None:
    op.drop_table("org_invites")
    op.drop_table("department_members")
    op.drop_table("departments")
    op.drop_table("org_members")
    op.drop_table("organisations")
