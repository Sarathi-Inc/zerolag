"""The audit log of a personal token's calls (`token_events`): what was called, on which
agent, and how it ended. Never the call's arguments, result or any secret. A token's events
are kept 90 days; recording one drops that token's older ones."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.outside.models import PersonalToken, TokenEvent

KEEP = timedelta(days=90)


async def record(
    db: AsyncSession,
    token: PersonalToken,
    call: str,
    outcome: str,
    status: int,
    project_id: str | None = None,
) -> None:
    """Adds the event and deletes this token's events older than `KEEP`. The caller commits."""
    await db.execute(
        delete(TokenEvent).where(
            TokenEvent.token_id == token.id, TokenEvent.created_at < datetime.now(UTC) - KEEP
        )
    )
    db.add(
        TokenEvent(
            token_id=token.id,
            owner_id=token.owner_id,
            call=call,
            outcome=outcome,
            status=status,
            project_id=project_id,
        )
    )
