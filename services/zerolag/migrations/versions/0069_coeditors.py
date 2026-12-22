"""Co-editors: an agent shared with one colleague by name at edit level (a `person` share).

Collaborators in the owner's organisation become co-editors (their collaborator row goes);
those outside it keep their collaborator row and helper mode. No new invite links are made,
and open, unused ones are revoked.

The downgrade turns every co-editor back into a collaborator (before 0069, that was how a
named person edited an agent) and narrows the check again. Links stay revoked: which ones the
upgrade revoked isn't recorded, and reopening a link the owner cancelled would be worse.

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
    op.execute(
        "UPDATE project_invite_links SET revoked_at = now() "
        "WHERE used_at IS NULL AND revoked_at IS NULL"
    )


def downgrade() -> None:
    op.execute(
        """
        INSERT INTO project_collaborators (project_id, user_id, added_by, created_at)
        SELECT s.thing_id, s.audience_id, s.created_by, s.created_at
        FROM shares s
        JOIN projects p ON p.id = s.thing_id
        JOIN users u ON u.id = s.audience_id
        WHERE s.kind = 'agent' AND s.audience_kind = 'person'
        ON CONFLICT DO NOTHING
        """
    )
    op.execute("DELETE FROM shares WHERE audience_kind = 'person'")
    _audiences("'organisation','department'")
