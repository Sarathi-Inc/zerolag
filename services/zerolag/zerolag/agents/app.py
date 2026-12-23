"""One agent's app, served by Zerolag: the skeleton's `create_app` (app/main.py) over an
`AgentConfig` and an `AgentScope` instead of a rendered package and its own SQLite. A task
agent's app (`template == "task"`) is the task template's: its tasks API, events, MCP and A2A
(`agents.task`), its tasks run on the Zerolag app's (`host`) DBOS.

The model and the tool gateway are reached through the clients the caller hands in, whose
base URLs say where (Zerolag's in-process gateway: `<base>/v1/messages` for the model,
`<base>/tools/{name}` for tools); both calls carry the agent's model token. Nothing here
touches the filesystem. Run the app's lifespan before serving: it runs the MCP session
manager (which can run once per app); runs need only the sessionmaker.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx2
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zerolag.agents import api, feedback, memory, skills
from zerolag.agents.a2a import RunSlot, build_a2a
from zerolag.agents.auth import BearerAuth
from zerolag.agents.caller import CallerMiddleware
from zerolag.agents.config import AgentConfig
from zerolag.agents.mcp_server import build_mcp
from zerolag.agents.model import Model
from zerolag.agents.runs import Runner
from zerolag.agents.scope import AgentScope
from zerolag.agents.store import Store
from zerolag.agents.tools import ToolAdapter

__all__ = ["create_agent_app"]


def create_agent_app(
    config: AgentConfig,
    scope: AgentScope,
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    model_http: httpx2.AsyncClient,
    tools_http: httpx2.AsyncClient,
    model_token: str,
    agent_key_check: Callable[[str], bool],
    build_id: str | None,
    public_url: str | None = None,
    run_slot: RunSlot | None = None,
    host: FastAPI | None = None,
) -> FastAPI:
    """`agent_key_check(key)` says whether a caller's bearer key is this agent's.
    `public_url` is the base URL the agent card names (else the request's). `run_slot`
    takes a slot of the router's run ceilings for each A2A message's run, held until the run
    ends (the SDK may run it after the HTTP answer); None: A2A runs aren't counted here.
    `host` is the Zerolag app whose DBOS runs a task agent's tasks (required for one; its
    model and tool calls go through `host`'s in-process clients, as every task step's do)."""
    if config.template == "task":
        if host is None:
            raise ValueError("A task agent's app needs the Zerolag app that runs its tasks.")
        return _task_app(config, scope, sessionmaker, agent_key_check, build_id, public_url, host)
    model_url = _base(model_http)
    if model_url is None:
        raise ValueError("The agent's model client must point at Zerolag's model gateway.")
    model = Model(config.model, model_token, model_url, model_http)
    tools = ToolAdapter(
        list(config.tool_specs),
        tools_url=_base(tools_http),
        api_key=model_token,
        http=tools_http,
        skills=skills.index(config.skill_index),
        skill_files=config.skills,
    )
    runner = Runner(config, Store(sessionmaker, scope, build_id), model, tools)
    mcp, mcp_routes = build_mcp(runner, config.name, config.job)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield

    app = FastAPI(
        title=config.name,
        description=config.job,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runner = runner
    app.state.config = config
    app.state.scope = scope
    app.state.public_url = public_url
    app.include_router(api.router_for(config.template))
    app.include_router(feedback.router())
    if runner.chat:
        app.include_router(memory.router())
    app.router.routes.extend([*mcp_routes, *build_a2a(runner, config, public_url, run_slot)])
    app.add_middleware(CallerMiddleware)  # added first: runs after the key check
    app.add_middleware(BearerAuth, key_check=agent_key_check)
    return app


def _task_app(
    config: AgentConfig,
    scope: AgentScope,
    sessionmaker: async_sessionmaker[AsyncSession],
    agent_key_check: Callable[[str], bool],
    build_id: str | None,
    public_url: str | None,
    host: FastAPI,
) -> FastAPI:
    """The task template's `create_app` (app/main.py) without its own DBOS, store or model:
    the tasks live in Zerolag's tables in this scope, stamped with `build_id`, and run as the
    host's workflows (`agents.task.durable`)."""
    from zerolag.agents.task import api as task_api
    from zerolag.agents.task import events_api
    from zerolag.agents.task.a2a import build_a2a as build_task_a2a
    from zerolag.agents.task.mcp_server import build_mcp as build_task_mcp
    from zerolag.agents.task.service import TaskAgent
    from zerolag.agents.task.store import TaskStore

    state = TaskAgent(host, config, scope, TaskStore(sessionmaker, scope, build_id), public_url)
    mcp, mcp_routes = build_task_mcp(state, config.name, config.job)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield

    app = FastAPI(
        title=config.name,
        description=config.job,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.task_agent = state
    app.state.config = config
    app.state.scope = scope
    app.state.public_url = public_url
    app.include_router(task_api.router)
    app.include_router(events_api.router)
    app.router.routes.extend([*mcp_routes, *build_task_a2a(state)])
    app.add_middleware(CallerMiddleware)  # added first: runs after the key check
    app.add_middleware(BearerAuth, key_check=agent_key_check)
    return app


def _base(client: httpx2.AsyncClient) -> str | None:
    url = str(client.base_url).rstrip("/")
    return url or None
