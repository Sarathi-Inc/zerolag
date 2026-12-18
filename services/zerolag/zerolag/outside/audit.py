"""The audit log of a personal token's calls (`token_events`): what was called, on which
agent, and how it ended. Never the call's arguments, result or any secret. A token's events
are kept 90 days; recording one drops that token's older ones.

A use token's calls to its agent (`use_agent`, from the proxy) can come many a second, so they
are coalesced: the calls that ended `done` in one UTC minute, for one (token, call, agent), are
one row, at the minute's first call, whose `detail` counts them ("30 calls"; a lone call's
`detail` stays None). Refusals and failures always get their own row."""

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.outside.models import PersonalToken, TokenEvent

log = logging.getLogger(__name__)
KEEP = timedelta(days=90)
DETAIL_MAX = 200
_COUNT = re.compile(r"(\d+) calls")


def _now() -> datetime:
    return datetime.now(UTC)


def calls_in(detail: str | None) -> int:
    """How many calls a coalesced row stands for: its "{n} calls" detail, else one."""
    found = _COUNT.fullmatch(detail or "")
    return int(found.group(1)) if found else 1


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
    now = _now()
    await db.execute(
        delete(TokenEvent).where(
            TokenEvent.token_id == token.id, TokenEvent.created_at < now - KEEP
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
            created_at=now,
        )
    )


async def _counted(
    db: AsyncSession, token: PersonalToken, call: str, project_id: str | None
) -> bool:
    """Counts one more `done` call on this minute's row for (token, call, agent), if there is
    one; False when there isn't. The row is locked (`FOR UPDATE`), so racing calls queue on it
    and each counts once; two first calls racing in a new minute may each add a row, which
    only splits that minute's count in two. The caller commits."""
    now = _now()
    minute = now.replace(second=0, microsecond=0)
    row = await db.scalar(
        select(TokenEvent)
        .where(
            TokenEvent.token_id == token.id,
            TokenEvent.call == call,
            TokenEvent.project_id.is_not_distinct_from(project_id),
            TokenEvent.outcome == "done",
            TokenEvent.created_at >= minute,
            TokenEvent.created_at < minute + timedelta(minutes=1),
        )
        .order_by(TokenEvent.created_at.desc(), TokenEvent.id.desc())
        .limit(1)
        .with_for_update()
    )
    if row is None or (row.detail is not None and _COUNT.fullmatch(row.detail) is None):
        return False
    row.detail = f"{calls_in(row.detail) + 1} calls"
    return True


async def record_call(
    app: Any,
    token: PersonalToken,
    call: str,
    outcome: str,
    status: int,
    project_id: str | None = None,
    detail: str | None = None,
    coalesce: bool = False,
) -> None:
    """`record` in its own session, committed before the caller answers. A lost event never
    undoes the call: a failure to record is logged (its type only) and dropped. With
    `coalesce`, a `done` call (without a detail) is counted on this minute's row when there is
    one (the module's docstring)."""
    try:
        async with app.state.sessionmaker() as db:
            if not (
                coalesce
                and outcome == "done"
                and detail is None
                and await _counted(db, token, call, project_id)
            ):
                await record(db, token, call, outcome, status, project_id, detail)
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        log.error("a token call could not be recorded: %s", type(exc).__name__)
