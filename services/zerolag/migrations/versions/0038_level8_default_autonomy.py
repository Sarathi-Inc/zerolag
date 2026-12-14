"""Every chat, io and employee agent gets its autonomy row (mode Earned, standing Suggest), so
the watcher sees it: until now a row appeared only with test pools, a watch or the Learning tab

Revision ID: 0038
Revises: 0037
"""

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO agent_autonomy (
            project_id, owner_id, mode, standing, clean_releases, pools_status,
            paused_after_rollbacks, auto_started, created_at, updated_at
        )
        SELECT p.id, p.owner_id, 'earned', 'suggest', 0, 'none', false, 0, now(), now()
        FROM projects p
        WHERE NOT EXISTS (SELECT 1 FROM agent_autonomy a WHERE a.project_id = p.id)
          AND (
            EXISTS (SELECT 1 FROM employees e WHERE e.project_id = p.id)
            OR (
              SELECT v.data::jsonb ->> 'template' FROM prd_versions v
              WHERE v.project_id = p.id ORDER BY v.version DESC LIMIT 1
            ) IN ('chat', 'io', 'employee')
          )
        """
    )


def downgrade() -> None:
    # The rows made here can't be told from those made since; they are harmless defaults.
    pass
