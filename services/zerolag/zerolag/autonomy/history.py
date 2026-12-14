"""Deploy history: which version of an agent was live at any moment.

A deployed agent gets an event when a deploy of a different version finishes (a key
rotation redeploys the same version and writes none); an AI employee gets one whenever the
version its jobs use changes (activation, a new plan version, an approval, a revert). Runs are
matched to the latest event at or before they started."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.autonomy.models import DeployEvent


async def record_live(
    db: AsyncSession,
    project_id: str,
    owner_id: str,
    version_number: int,
    build_id: str | None,
    actor: str,
    *,
    rollback: bool = False,
) -> DeployEvent:
    """Note that `version_number` is live from now; `rollback` for the agent's own rollback
    (never watched). The caller commits."""
    event = DeployEvent(
        project_id=project_id,
        owner_id=owner_id,
        version_number=version_number,
        build_id=build_id,
        actor=actor,
        rollback=rollback,
    )
    db.add(event)
    await db.flush()
    return event


async def last_event(db: AsyncSession, project_id: str) -> DeployEvent | None:
    return await db.scalar(
        select(DeployEvent)
        .where(DeployEvent.project_id == project_id)
        .order_by(DeployEvent.at.desc(), DeployEvent.id.desc())
        .limit(1)
    )


async def version_at(db: AsyncSession, project_id: str, when: datetime) -> int | None:
    """The version live at `when` (the latest event at or before it); None before the first."""
    return await db.scalar(
        select(DeployEvent.version_number)
        .where(DeployEvent.project_id == project_id, DeployEvent.at <= when)
        .order_by(DeployEvent.at.desc(), DeployEvent.id.desc())
        .limit(1)
    )
