"""Retention: unanswered waiting items go after 14 days, closed history after 365 days."""

import logging
from datetime import datetime
from typing import Any

from zerolag.assistant import runtime as jobs
from zerolag.memory import store

log = logging.getLogger(__name__)

TICK = "memory_retention"
DAILY = "17 3 * * *"  # UTC, once a day


async def run(app: Any, now: datetime) -> None:
    settings = app.state.settings
    try:
        async with app.state.sessionmaker() as db:
            n = await store.expire(
                db,
                now,
                waiting_days=settings.memory_waiting_days,
                closed_days=settings.memory_closed_days,
                settings=settings,
            )
            await db.commit()
        if n:
            log.info("memory retention removed %d items", n)
    except Exception:
        log.exception("memory retention failed")


jobs.register_tick(TICK, DAILY, run)
