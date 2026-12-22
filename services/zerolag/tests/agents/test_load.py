"""At the ceiling of agent runs, the rest of Zerolag keeps answering."""

# ruff: noqa: F401

import asyncio
import time

from agents.native_helpers import (
    _close_native,
    deploy_native,
    public_client,
    settings,
    use_fake_model,
)
from agents.test_router import ASK, TOO_MANY, HeldModel, _until


async def test_api_stays_responsive_at_ceiling(app):
    ceiling = app.state.settings.agent_runs_max
    per_owner = app.state.settings.agent_runs_per_owner_max
    assert (ceiling, per_owner) == (50, 10)
    model = HeldModel()
    use_fake_model(app, model)
    # Five owners at their own ceiling of 10 fill the global one; a sixth is turned away.
    deployed = [await deploy_native(app) for _ in range(ceiling // per_owner + 1)]
    async with public_client(app) as pub:
        held = [
            asyncio.create_task(pub.post(a.runs, json=ASK, headers=a.auth))
            for a in deployed[:-1]
            for _ in range(per_owner)
        ]
        await _until(lambda: model.waiting == ceiling, timeout=30)

        started = time.monotonic()
        health = await asyncio.wait_for(pub.get("/health"), timeout=1)
        assert health.status_code == 200 and time.monotonic() - started < 1

        last = deployed[-1]
        r = await asyncio.wait_for(pub.post(last.runs, json=ASK, headers=last.auth), timeout=5)
        assert (r.status_code, r.json()) == (429, TOO_MANY)

        model.release.set()
        results = await asyncio.gather(*held)
    assert [r.status_code for r in results] == [200] * ceiling
