"""learning plan 4: AI employees' versions (plan version + learned rules, no build)

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

CHECK = "ck_agent_versions_build_or_rules"

# An AI employee made before this revision has no version: it gets v1 on the plan version it
# runs, with no learned rules (as `versions.store.ensure_employee_version`). Ids match
# `ids.new_id` (`<prefix>_<uuid hex>`); the summary matches `versions.store.plan_summary`.
BACKFILL_VERSIONS = """
INSERT INTO agent_versions
    (id, project_id, owner_id, number, build_id, prd_version, rules, kind, summary, created_at)
SELECT 'ver_' || replace(gen_random_uuid()::text, '-', ''), e.project_id, e.owner_id, 1, NULL,
       e.prd_version, '', 'plan', 'Built from plan version ' || e.prd_version || '.', now()
FROM employees e
WHERE NOT EXISTS (SELECT 1 FROM agent_versions v WHERE v.project_id = e.project_id)
"""
# Before this revision every version had a build, so the versions with none are the backfill.
BACKFILL_CHANGES = """
INSERT INTO agent_changes (id, project_id, owner_id, kind, version_number, summary, created_at)
SELECT 'chg_' || replace(gen_random_uuid()::text, '-', ''), v.project_id, v.owner_id,
       'version', v.number, v.summary, v.created_at
FROM agent_versions v
WHERE v.build_id IS NULL
"""


def upgrade() -> None:
    op.add_column("agent_versions", sa.Column("prd_version", sa.Integer(), nullable=True))
    op.add_column("agent_versions", sa.Column("rules", sa.Text(), nullable=True))
    op.alter_column("agent_versions", "build_id", existing_type=sa.String(), nullable=True)
    op.create_check_constraint(
        CHECK,
        "agent_versions",
        "(build_id IS NOT NULL) OR (rules IS NOT NULL AND prd_version IS NOT NULL)",
    )
    op.execute(BACKFILL_VERSIONS)
    op.execute(BACKFILL_CHANGES)


def downgrade() -> None:
    # Employees' versions have no build: the earlier schema can't hold them, nor their notes in
    # the Changes list.
    op.execute(
        "DELETE FROM agent_changes c USING agent_versions v WHERE v.build_id IS NULL "
        "AND c.project_id = v.project_id AND c.kind = 'version' AND c.version_number = v.number"
    )
    op.execute("DELETE FROM agent_versions WHERE build_id IS NULL")
    op.drop_constraint(CHECK, "agent_versions", type_="check")
    op.alter_column("agent_versions", "build_id", existing_type=sa.String(), nullable=False)
    op.drop_column("agent_versions", "rules")
    op.drop_column("agent_versions", "prd_version")
