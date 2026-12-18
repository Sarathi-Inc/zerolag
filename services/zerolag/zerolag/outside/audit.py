"""The audit log of a personal token's calls (`token_events`): what was called, on which
agent, and how it ended. Never the call's arguments, result or any secret. A token's events
are kept 90 days; recording one drops that token's older ones."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.outside.models import PersonalToken, TokenEvent

log = logging.getLogger(__name__)
KEEP = timedelta(days=90)
DETAIL_MAX = 200


async def record(
    db: AsyncSession,
    token: PersonalToken,
    call: str,
    outcome: str,
    status: int,
    project_id: str | None = None,
    detail: str | None = None,
) -> None:
    """Adds the event and deletes this token's events older than `KEEP`. The caller commits.
    `detail` (cut to DETAIL_MAX) names who decided an approval in the token's app."""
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
            detail=detail[:DETAIL_MAX] if detail else None,
        )
    )


async def record_call(
    app: Any,
    token: PersonalToken,
    call: str,
    outcome: str,
    status: int,
    project_id: str | None = None,
    detail: str | None = None,
) -> None:
    """`record` in its own session, committed before the caller answers. A lost event never
    undoes the call: a failure to record is logged (its type only) and dropped."""
    try:
        async with app.state.sessionmaker() as db:
            await record(db, token, call, outcome, status, project_id, detail)
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        log.error("a token call could not be recorded: %s", type(exc).__name__)
