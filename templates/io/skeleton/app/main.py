"""Builds the agent's app: REST with run history, MCP at /mcp and A2A at /a2a."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from fastapi import FastAPI

from .a2a import build_a2a
from .api import router
from .auth import BearerAuth
from .caller import CallerMiddleware
from .mcp_server import build_mcp
from .model import Model
from .runs import Runner
from .settings import Settings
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
    they run in the agent itself (`http`, `public_http`, `resolver`: tests). Run the app's
    lifespan before serving: it creates the run tables and starts the MCP session manager."""
    settings = settings or Settings.from_env()
    _log_runs()
    model = Model(settings.model, settings.model_api_key, settings.model_base_url, http_client)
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
    runner = Runner(settings, model, tools)

    spec = settings.spec
    mcp, mcp_routes = build_mcp(runner, spec["name"], spec["job"])

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await runner.start()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            await runner.stop()
            await model.close()
            await tools.close()

    app = FastAPI(
        title=spec["name"],
        description=spec["job"],
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runner = runner
    app.state.settings = settings
    app.include_router(router)
    app.router.routes.extend([*mcp_routes, *build_a2a(runner, settings)])
    app.add_middleware(CallerMiddleware)  # added first: runs after the key check
    app.add_middleware(BearerAuth, api_key=settings.agent_api_key)
    return app


def _log_runs() -> None:
    """Print the one-JSON-line-per-run log to stderr (next to uvicorn's own logs)."""
    log = logging.getLogger("agent")
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
