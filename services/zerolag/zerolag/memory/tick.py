"""Memory ticks: retention (unanswered waiting items go after 14 days, closed history after 365
days) and the history index (new chat messages, every five minutes)."""

import logging
from datetime import datetime
from typing import Any

from zerolag.assistant import runtime as jobs
from zerolag.memory import history, store

log = logging.getLogger(__name__)

TICK = "memory_retention"
DAILY = "17 3 * * *"  # UTC, once a day
HISTORY_TICK = "memory_history_index"
EVERY_FIVE_MINUTES = "*/5 * * * *"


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


async def index_history(app: Any, now: datetime) -> None:
    try:
        n = await history.index_batch(app, limit=app.state.settings.history_index_batch)
        if n:
            log.info("history index added %d messages", n)
    except Exception:
        log.exception("history index failed")


jobs.register_tick(HISTORY_TICK, EVERY_FIVE_MINUTES, index_history)
