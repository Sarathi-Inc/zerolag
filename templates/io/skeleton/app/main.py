"""Builds the agent's app: REST, with run history."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from fastapi import FastAPI

from .api import router
from .auth import BearerAuth
from .model import Model
from .runs import Runner
from .settings import Settings

__all__ = ["Settings", "create_app"]


def create_app(
    settings: Settings | None = None, *, http_client: httpx2.AsyncClient | None = None
) -> FastAPI:
    """`http_client` is handed to the Anthropic SDK (tests and embedders route model calls
    with it). Run the app's lifespan before serving: it creates the run tables."""
    settings = settings or Settings.from_env()
    model = Model(settings.model, settings.model_api_key, settings.model_base_url, http_client)
    runner = Runner(
        settings.database_url, model, settings.prompt, settings.spec.get("output") or {}
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await runner.start()
        try:
            yield
        finally:
            await runner.stop()
            await model.close()

    app = FastAPI(title=settings.spec["name"], description=settings.spec["job"], lifespan=lifespan)
    app.state.runner = runner
    app.state.settings = settings
    app.include_router(router)
    app.add_middleware(BearerAuth, api_key=settings.agent_api_key)
    return app
