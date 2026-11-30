"""Builds the agent's app: /health and the tasks API (tasks_api.py, events_api.py)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from fastapi import FastAPI

from . import batch, events_api, tasks_api, workflows  # noqa: F401  (workflows: declared before DBOS launches)
from .auth import BearerAuth
from .durable import Durable
from .model import Model
from .settings import Settings
from .taskstore import TaskStore
from .tools import ToolAdapter, standalone_context

__all__ = ["Settings", "create_app"]


def create_app(
    settings: Settings | None = None,
    *,
    http_client: httpx2.AsyncClient | None = None,
    tools_http: httpx2.AsyncClient | None = None,
    local_tools: dict[str, Any] | None = None,
) -> FastAPI:
    """`http_client` is handed to the Anthropic SDK (tests and embedders route model calls
    with it); `tools_http` carries the tool gateway calls (default: `http_client`, else a
    client of the agent's own). `local_tools` overrides how tools reach the network when
    they run in the agent itself (`http`, `public_http`, `resolver`: tests)."""
    settings = settings or Settings.from_env()
    spec = settings.spec
    # No SDK retries: app/retry.py is the only retry layer (it backs off and counts attempts).
    model = Model(
        settings.model,
        settings.model_api_key,
        settings.model_base_url,
        http_client,
        max_retries=0,
    )
    local = None
    if settings.zerolag_tools_url is None:  # standalone: the tools run here
        local = standalone_context(
            search_provider=settings.search_provider,
            searxng_url=settings.searxng_url,
            tavily_api_key=settings.tavily_api_key,
            **(local_tools or {}),
        )
    tools = ToolAdapter(
        settings.tools,
        tools_url=settings.zerolag_tools_url,
        api_key=settings.model_api_key,
        http=tools_http or http_client,
        local=local,
    )
    store = TaskStore(settings.database_url)
    durable = Durable(settings, store, model=model, tools=tools)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await store.start()
        await durable.launch()
        await durable.recover()  # before serving: redeployed tasks move to this build
        await tasks_api.start_orphans(store, durable, settings)  # stored, never queued
        try:
            yield
        finally:
            await durable.shutdown(settings.grace_s)  # running steps finish first
            await store.stop()
            await model.close()
            await tools.close()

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

    app.state.queue_cap = tasks_api.QUEUE_CAP
    app.state.webhook_resolver = None  # the OS resolver
    app.include_router(tasks_api.router)
    app.include_router(events_api.router)

    app.add_middleware(BearerAuth, api_key=settings.agent_api_key)
    return app
