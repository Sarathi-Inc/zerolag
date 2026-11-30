"""Builds the agent's app. Skeleton: /health only; the task API arrives in later steps."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import workflows  # noqa: F401  (declares the workflows before DBOS launches)
from .auth import BearerAuth
from .durable import Durable
from .settings import Settings
from .taskstore import TaskStore

__all__ = ["Settings", "create_app"]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    spec = settings.spec
    store = TaskStore(settings.database_url)
    durable = Durable(settings, store)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await store.start()
        await durable.launch()
        await durable.recover()  # before serving: redeployed tasks move to this build
        try:
            yield
        finally:
            await durable.shutdown(settings.grace_s)  # running steps finish first
            await store.stop()

    app = FastAPI(
        title=spec["name"],
        description=spec["job"],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.store = store
    app.state.durable = durable

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.add_middleware(BearerAuth, api_key=settings.agent_api_key)
    return app
