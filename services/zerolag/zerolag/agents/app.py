"""One chat or io agent's app, served by Zerolag: the skeleton's `create_app` (app/main.py)
over an `AgentConfig` and an `AgentScope` instead of a rendered package and its own SQLite.

The model and the tool gateway are reached through the clients the caller hands in, whose
base URLs say where (Zerolag's in-process gateway: `<base>/v1/messages` for the model,
`<base>/tools/{name}` for tools); both calls carry the agent's model token. Nothing here
touches the filesystem, and the app has no lifespan work: runs need only the sessionmaker.
"""

from collections.abc import Callable

import httpx2
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from zerolag.agents import api, skills
from zerolag.agents.auth import BearerAuth
from zerolag.agents.caller import CallerMiddleware
from zerolag.agents.config import AgentConfig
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
) -> FastAPI:
    """`agent_key_check(key)` says whether a caller's bearer key is this agent's.
    `public_url` is the base URL the agent card names (else the request's)."""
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

    app = FastAPI(
        title=config.name,
        description=config.job,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runner = runner
    app.state.config = config
    app.state.scope = scope
    app.state.public_url = public_url
    app.include_router(api.router_for(config.template))
    # Task 5 mounts memory and feedback (routers) and MCP (/mcp) and A2A (/a2a) here, with
    # the MCP session manager as the app's lifespan.
    app.add_middleware(CallerMiddleware)  # added first: runs after the key check
    app.add_middleware(BearerAuth, key_check=agent_key_check)
    return app


def _base(client: httpx2.AsyncClient) -> str | None:
    url = str(client.base_url).rstrip("/")
    return url or None
