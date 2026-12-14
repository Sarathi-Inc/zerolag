"""The autonomy row: reads and writes on the caller's session (the caller commits)."""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.models import User
from zerolag.autonomy import notices
from zerolag.autonomy.models import AgentAutonomy
from zerolag.builder.models import Project

AUTOMATIC_CLEAN_RELEASES = 3  # clean releases before Earned may rise to Automatic


async def ensure_row(db: AsyncSession, project_id: str, owner_id: str) -> AgentAutonomy:
    """The agent's autonomy row, created with the defaults when it has none; locked for the
    rest of the transaction."""
    await db.execute(
        insert(AgentAutonomy)
        .values(project_id=project_id, owner_id=owner_id)
        .on_conflict_do_nothing(index_elements=[AgentAutonomy.project_id])
    )
    row = await db.scalar(
        select(AgentAutonomy)
        .where(AgentAutonomy.project_id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert row is not None
    return row


PAUSED_TITLE = "{name} stopped improving by itself"
PAUSED_BODY = (
    "{name} was rolled back twice within {days} days, so it won't release improvements by "
    "itself until you turn it back on under Self-improvement in its Learning tab."
)


async def demote(db: AsyncSession, project_id: str, now: datetime, *, settings: Any = None) -> bool:
    """After a rollback (by the agent, or the owner undoing a watched release): standing back
    to Suggest and no clean releases. A second rollback within `REPEAT_DAYS` also pauses
    automatic improvements, with a `paused` notice. Returns whether it paused. The caller
    commits."""
    from zerolag.autonomy.watch import REPEAT_DAYS

    project = await db.get(Project, project_id)
    assert project is not None
    row = await ensure_row(db, project_id, project.owner_id)
    row.standing, row.clean_releases = "suggest", 0
    last = row.last_rollback_at
    paused = last is not None and now - last <= timedelta(days=REPEAT_DAYS)
    if paused and not row.paused_after_rollbacks:
        await notices.add(
            db,
            project.owner_id,
            project_id,
            "paused",
            PAUSED_TITLE.format(name=project.title),
            PAUSED_BODY.format(name=project.title, days=REPEAT_DAYS),
            True,
            settings=settings,
        )
    if paused:
        row.paused_after_rollbacks = True
    row.last_rollback_at = now
    await db.flush()
    return paused


async def improvements_allowed(db: AsyncSession, project_id: str) -> bool:
    """Whether the agent may improve and release by itself (plan 3's triggers read this):
    not when its owner paused self-improvement for the account, its setting is `off`, or it
    was paused after two rollbacks. Watching and rolling back never ask."""
    row = await db.execute(
        select(
            User.self_improvement_paused, AgentAutonomy.mode, AgentAutonomy.paused_after_rollbacks
        )
        .select_from(Project)
        .join(User, User.id == Project.owner_id)
        .outerjoin(AgentAutonomy, AgentAutonomy.project_id == Project.id)
        .where(Project.id == project_id)
    )
    found = row.first()
    if found is None:
        return False
    account_paused, mode, paused = found
    return not account_paused and (mode or "earned") != "off" and not paused
