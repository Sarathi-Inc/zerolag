"""Co-editors: an agent shared with one colleague by name at edit level (a `person` share).

Collaborators in the owner's organisation become co-editors (their collaborator row goes);
those outside it keep their collaborator row and helper mode. A co-editor uses an AI employee
as themselves, so their old helper threads stay in the owner's account as history, out of
their reach, and any of their helper jobs still running stop (as `stop_helper_jobs` does: the
approvals those jobs wait on expire). No new invite links are made, and open, unused ones are
revoked.

The downgrade turns co-editors still in the owner's organisation back into collaborators
(before 0069, that was how a named person edited an agent; one who has left reaches nothing
now, and stays that way) and narrows the check again. Links stay revoked: which ones the
upgrade revoked isn't recorded, and reopening a link the owner cancelled would be worse.
Stopped helper jobs stay stopped.

Revision ID: 0069
Revises: 0068
"""

from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def _audiences(kinds: str) -> None:
    op.drop_constraint("ck_shares_audience_kind", "shares", type_="check")
    op.create_check_constraint("ck_shares_audience_kind", "shares", f"audience_kind IN ({kinds})")


def upgrade() -> None:
    _audiences("'organisation','department','person'")
    # A collaborator in the same organisation as the agent's owner now (one organisation each).
    op.execute(
        """
        INSERT INTO shares (id, kind, thing_id, owner_id, audience_kind, audience_id, level,
                            created_by, created_at)
        SELECT 'shr_' || md5(pc.project_id || ':' || pc.user_id), 'agent', pc.project_id,
               p.owner_id, 'person', pc.user_id, 'edit', p.owner_id, pc.created_at
        FROM project_collaborators pc
        JOIN projects p ON p.id = pc.project_id AND p.kind = 'agent'
        JOIN org_members theirs ON theirs.user_id = pc.user_id
        JOIN org_members owners ON owners.user_id = p.owner_id AND owners.org_id = theirs.org_id
        WHERE pc.user_id <> p.owner_id
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        """
        DELETE FROM project_collaborators pc
        USING shares s
        WHERE s.kind = 'agent' AND s.audience_kind = 'person' AND s.level = 'edit'
          AND s.thing_id = pc.project_id AND s.audience_id = pc.user_id
        """
    )
    _stop_moved_helper_jobs()
    op.execute(
        "UPDATE project_invite_links SET revoked_at = now() "
        "WHERE used_at IS NULL AND revoked_at IS NULL"
    )


def _stop_moved_helper_jobs() -> None:
    """Running or waiting jobs on the helper threads of collaborators who just became
    co-editors: each is asked to stop, and the approvals it waits on expire (those its steps
    name, and those made through its tokens), their pending items skipped."""
    op.execute(
        """
        CREATE TEMP TABLE moved_helper_jobs AS
        SELECT j.id, j.owner_id, j.agent_id
        FROM assistant_jobs j
        JOIN assistant_threads t ON t.id = j.thread_id
        WHERE j.status IN ('running', 'waiting')
          AND t.helper_user_id IS NOT NULL
          AND EXISTS (
              SELECT 1 FROM shares s
              WHERE s.kind = 'agent' AND s.audience_kind = 'person'
                AND s.thing_id = t.agent_id AND s.audience_id = t.helper_user_id
          )
        """
    )
    op.execute(
        """
        CREATE TEMP TABLE moved_helper_approvals AS
        SELECT a.id FROM approvals a
        JOIN moved_helper_jobs m ON m.owner_id = a.owner_id
        WHERE a.status = 'pending'
          AND (
              a.id IN (
                  SELECT st.approval_id FROM assistant_steps st
                  WHERE st.job_id = m.id AND st.approval_id IS NOT NULL
              )
              OR (
                  a.agent_id = m.agent_id
                  AND a.token_id IN (
                      SELECT e.token_id FROM tool_events e
                      WHERE e.run_id = m.id AND e.owner_id = m.owner_id
                  )
              )
          )
        """
    )
    op.execute(
        "UPDATE approval_items SET status = 'skipped', selected = false "
        "WHERE status = 'pending' AND approval_id IN (SELECT id FROM moved_helper_approvals)"
    )
    op.execute(
        "UPDATE approvals SET status = 'expired' "
        "WHERE id IN (SELECT id FROM moved_helper_approvals)"
    )
    op.execute(
        "UPDATE assistant_jobs SET stop_requested = true "
        "WHERE id IN (SELECT id FROM moved_helper_jobs)"
    )
    op.execute("DROP TABLE moved_helper_approvals")
    op.execute("DROP TABLE moved_helper_jobs")


def downgrade() -> None:
    op.execute(
        """
        INSERT INTO project_collaborators (project_id, user_id, added_by, created_at)
        SELECT s.thing_id, s.audience_id, s.created_by, s.created_at
        FROM shares s
        JOIN projects p ON p.id = s.thing_id
        JOIN users u ON u.id = s.audience_id
        JOIN org_members theirs ON theirs.user_id = s.audience_id
        JOIN org_members owners ON owners.user_id = p.owner_id AND owners.org_id = theirs.org_id
        WHERE s.kind = 'agent' AND s.audience_kind = 'person'
        ON CONFLICT DO NOTHING
        """
    )
    op.execute("DELETE FROM shares WHERE audience_kind = 'person'")
    _audiences("'organisation','department'")
