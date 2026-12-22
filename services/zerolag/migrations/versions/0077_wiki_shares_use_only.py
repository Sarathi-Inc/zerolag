"""A collection (`shares.kind = 'wiki'`) is shared only for use, and only with the
organisation or a department: its named editors are `knowledge.kb_editors` rows, never person
shares. No existing row breaks the rule (nothing wrote `wiki` shares before this).

Revision ID: 0077
Revises: 0076
"""

from alembic import op

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_shares_wiki_use",
        "shares",
        "kind <> 'wiki' OR (level = 'use' AND audience_kind <> 'person')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_shares_wiki_use", "shares", type_="check")
