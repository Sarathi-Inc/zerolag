"""The autonomy row: reads and writes on the caller's session (the caller commits)."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.autonomy.models import AgentAutonomy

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
