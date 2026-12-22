"""Memory events learn `shared` and `unshared` (Level 10, plan 4): the owner shared a fact with
their organisation or a department, or the share was withdrawn (by the owner, or because the
fact was deleted, forgotten, closed, made sensitive, or memory was turned off). The downgrade
drops those events.

Revision ID: 0077
Revises: 0076
"""

from alembic import op

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None

OLD_EVENTS = (
    "saved",
    "approved",
    "rejected",
    "edited",
    "pinned",
    "closed",
    "reopened",
    "deleted",
    "deleted_all",
    "deleted_thread",
    "expired",
    "memory_off",
    "memory_on",
    "merged",
    "suggested",
)
NEW_EVENTS = (*OLD_EVENTS, "shared", "unshared")


def _in(values: tuple[str, ...]) -> str:
    return f"event IN ({','.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.drop_constraint("ck_memory_events_event", "memory_events", type_="check")
    op.create_check_constraint("ck_memory_events_event", "memory_events", _in(NEW_EVENTS))


def downgrade() -> None:
    op.execute("DELETE FROM memory_events WHERE event IN ('shared','unshared')")
    op.drop_constraint("ck_memory_events_event", "memory_events", type_="check")
    op.create_check_constraint("ck_memory_events_event", "memory_events", _in(OLD_EVENTS))
