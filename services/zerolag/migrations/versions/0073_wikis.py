"""Collections at three levels: `knowledge.kb_groups` turns a collection into the company's
or a department's, `knowledge.kb_editors` names its editors, `ingest_jobs.payer_id` records
who pays for an upload, and a personal collection can be shared (`shares.kind = 'wiki'`).

No foreign keys: the knowledge tables point at nothing in `public` (see
`zerolag/knowledge/models.py`), and a deleted department drops its readers at read time.

The downgrade drops them and deletes `wiki` shares before restoring the check.

Revision ID: 0073
Revises: 0072
"""

import sqlalchemy as sa
from alembic import op

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None

KINDS = ("agent", "skill")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _swap(table: str, name: str, expr: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, expr)


def upgrade() -> None:
    op.create_table(
        "kb_groups",
        sa.Column("kb_id", sa.String(), primary_key=True),
        sa.Column("org_id", sa.String(), nullable=False),
        sa.Column("department_id", sa.String(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema="knowledge",
    )
    op.create_index("ix_knowledge_kb_groups_org_id", "kb_groups", ["org_id"], schema="knowledge")
    op.create_index(
        "ix_knowledge_kb_groups_department_id",
        "kb_groups",
        ["department_id"],
        schema="knowledge",
    )
    op.create_table(
        "kb_editors",
        sa.Column("kb_id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), primary_key=True),
        sa.Column("added_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema="knowledge",
    )
    op.create_index(
        "ix_knowledge_kb_editors_user_id", "kb_editors", ["user_id"], schema="knowledge"
    )
    op.add_column(
        "ingest_jobs", sa.Column("payer_id", sa.String(), nullable=True), schema="knowledge"
    )
    _swap("shares", "ck_shares_kind", _in("kind", (*KINDS, "wiki")))


def downgrade() -> None:
    op.execute("DELETE FROM shares WHERE kind = 'wiki'")
    _swap("shares", "ck_shares_kind", _in("kind", KINDS))
    op.drop_column("ingest_jobs", "payer_id", schema="knowledge")
    op.drop_index("ix_knowledge_kb_editors_user_id", "kb_editors", schema="knowledge")
    op.drop_table("kb_editors", schema="knowledge")
    op.drop_index("ix_knowledge_kb_groups_department_id", "kb_groups", schema="knowledge")
    op.drop_index("ix_knowledge_kb_groups_org_id", "kb_groups", schema="knowledge")
    op.drop_table("kb_groups", schema="knowledge")
