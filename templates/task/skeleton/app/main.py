"""Builds the agent's app: /health, the tasks API (tasks_api.py, events_api.py), MCP at /mcp and A2A at /a2a."""

import signal
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from fastapi import FastAPI

from . import batch, events_api, tasks_api, workflows  # noqa: F401  (workflows: declared before DBOS launches)
from .a2a import build_a2a
from .auth import BearerAuth
from .caller import CallerMiddleware
from .durable import Durable
from .mcp_server import build_mcp
from .model import Model
from .settings import Settings
from .taskstore import TaskStore
from .tools import ToolAdapter, standalone_context
from .zltools import skills_local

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
        skills=skills_local.load(settings.root),
        skills_root=settings.root,
    )
    store = TaskStore(settings.database_url)
    durable = Durable(settings, store, model=model, tools=tools)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await store.start()
        await durable.launch()
        await durable.recover()  # before serving: redeployed tasks move to this build
        await tasks_api.start_orphans(store, durable, settings)  # stored, never queued
        restore = _drain_on_signals(durable)
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            restore()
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
    app.include_router(tasks_api.router)
    app.include_router(events_api.router)
    mcp, mcp_routes = build_mcp(app.state, spec["name"], spec["job"])
    app.router.routes.extend([*mcp_routes, *build_a2a(app.state, settings)])

    app.add_middleware(CallerMiddleware)  # added first: runs after the key check
    app.add_middleware(BearerAuth, api_key=settings.agent_api_key)
    return app


def _drain_on_signals(durable: Durable) -> Callable[[], None]:
    """Start draining the moment SIGTERM or SIGINT arrives, then hand the signal on (to
    uvicorn). uvicorn waits for open connections before it runs the lifespan's shutdown, so
    without this an open event stream would hold the stop up until the container is
    killed: streams and new tasks check `durable.draining`. Returns what puts the previous
    handlers back. Off the main thread (signals can't be caught there) it does nothing."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    previous: dict[int, Any] = {}

    def handle(sig: int, frame: Any) -> None:
        durable.draining = True
        before = previous.get(sig)
        if callable(before):
            before(sig, frame)
        elif before == signal.SIG_DFL:
            signal.signal(sig, signal.SIG_DFL)
            signal.raise_signal(sig)

    for sig in (signal.SIGTERM, signal.SIGINT):
        previous[sig] = signal.signal(sig, handle)

    def restore() -> None:
        for sig, before in previous.items():
            if signal.getsignal(sig) is handle:
                signal.signal(sig, before)

    return restore
