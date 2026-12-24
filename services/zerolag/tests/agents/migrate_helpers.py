"""Waiting for a move run and reading what it did."""

import asyncio
import time

from sqlalchemy import select

from zerolag.agents.models import AgentMove, AgentMoveRun


async def finished(app, run_id: str, timeout: float = 30.0) -> AgentMoveRun:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        async with app.state.sessionmaker() as db:
            run = await db.get(AgentMoveRun, run_id)
            if run.status != "running":
                return run
        await asyncio.sleep(0.05)
    raise AssertionError("the move run never finished")


async def moves_of(app, run_id: str) -> list[AgentMove]:
    async with app.state.sessionmaker() as db:
        rows = await db.scalars(
            select(AgentMove).where(AgentMove.run_id == run_id).order_by(AgentMove.started_at)
        )
        return list(rows)
