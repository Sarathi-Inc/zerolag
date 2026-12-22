"""`make_native_agent`: a chat or io agent served by Zerolag's own agent app, in-process.

Each agent is rendered with `generate.templates.render`, read with `AgentConfig.from_files`
and served by `create_agent_app` in a fresh `check` scope of a real project. The model and
the tool gateway are the fakes in `fakes.py` (`httpx2.MockTransport`), so the shape of what
a test sees matches `templates/conftest.py`'s `make_agent`.
"""

import copy
import dataclasses
import hmac
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx2
import pytest

from agents.fakes import (
    AGENT_KEY,
    MODEL_TOKEN,
    MODEL_URL,
    PRD,
    PROMPT,
    TOOLS_URL,
    FakeGateway,
    FakeModel,
    Reply,
    a2a_message,
)
from zerolag.accounts.models import User
from zerolag.agents import config as agent_config
from zerolag.agents.app import create_agent_app
from zerolag.agents.scope import AgentScope
from zerolag.builder.models import Project
from zerolag.builder.prd import PrdView
from zerolag.generate.templates import render
from zerolag.skills.library import SkillDoc

BUILD_ID = "build_test"


@dataclass
class NativeAgent:
    app: Any
    client: httpx2.AsyncClient
    model: FakeModel
    scope: AgentScope
    config: agent_config.AgentConfig
    gateway: FakeGateway = field(default_factory=FakeGateway)
    auth: dict[str, str] = field(default_factory=lambda: {"Authorization": f"Bearer {AGENT_KEY}"})

    @asynccontextmanager
    async def mcp(self) -> AsyncIterator[Any]:
        """An MCP client session over streamable HTTP against the app."""
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app),
            base_url="http://agent.test",
            headers=self.auth,
        )
        async with (
            http,
            Client(streamable_http_client("http://agent.test/mcp", http_client=http)) as c,
        ):
            yield c

    async def a2a(self, text: str, context_id: str | None = None) -> dict[str, Any]:
        r = await self.client.post("/a2a", json=a2a_message(text, context_id), headers=self.auth)
        return r.json()

    async def runs(self) -> list[dict[str, Any]]:
        return (await self.client.get("/v1/runs", headers=self.auth)).json()["runs"]

    def break_model(self) -> None:
        """Make the next model calls raise an unexpected error (not a ModelError)."""

        async def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("kaboom")

        self.app.state.runner.model.complete = boom


async def _project(app: Any) -> str:
    async with app.state.sessionmaker() as db:
        user = User(email=f"o-{uuid.uuid4().hex[:8]}@x.io", password_hash="x")
        db.add(user)
        await db.flush()
        project = Project(owner_id=user.id, title="t", prompt="p")
        db.add(project)
        await db.commit()
        return project.id


def _key_check(given: str) -> bool:
    return hmac.compare_digest(given.encode(), AGENT_KEY.encode())


@pytest.fixture
def template_name() -> str:
    """The template under test; a module parametrises it over chat and io."""
    return "chat"


@pytest.fixture
def make_native_agent(app: Any, template_name: str) -> Callable[..., Any]:
    @asynccontextmanager
    async def _make(
        template: str | None = None,
        replies: list[Reply] | None = None,
        prd: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        gateway: FakeGateway | None = None,
        skills: list[dict[str, Any]] | None = None,
        memory: dict[str, Any] | None = None,
        public_url: str | None = None,
    ) -> AsyncIterator[NativeAgent]:
        """`tools` are the tool specs offered verbatim (as agent.yaml lists them); `prd`
        overrides plan fields. An output schema is set on the config as given, so a test can
        use one the plan would refuse (the agent must still fail its runs safely)."""
        data = copy.deepcopy(PRD)
        data["template"] = template or template_name
        data.update(prd or {})
        schema = data.pop("outputSchema", None)
        if memory is not None:
            data["memory"] = memory
        docs = [
            SkillDoc(
                name=s["name"],
                description=s["description"],
                version=s["version"],
                body=s["body"],
                files=dict(s.get("files") or {}),
                source="own",
            )
            for s in skills or []
        ]
        files = render(PrdView.model_validate(data), {"prompt.md": PROMPT}, skills=docs)
        config = agent_config.from_files(files)
        config = dataclasses.replace(
            config,
            tool_specs=tuple(tools or ()),
            output_schema=schema if config.output_format == "json" else None,
        )
        scope = AgentScope(await _project(app), "check", uuid.uuid4().hex)
        fake = FakeModel(replies=list(replies or []))
        gw = gateway or FakeGateway()
        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(fake.handler), base_url=MODEL_URL
            ) as model_http,
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(gw.handler), base_url=TOOLS_URL
            ) as tools_http,
        ):
            agent_app = create_agent_app(
                config,
                scope,
                sessionmaker=app.state.sessionmaker,
                model_http=model_http,
                tools_http=tools_http,
                model_token=MODEL_TOKEN,
                agent_key_check=_key_check,
                build_id=BUILD_ID,
                public_url=public_url,
            )
            async with (
                agent_app.router.lifespan_context(agent_app),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=agent_app), base_url="http://agent.test"
                ) as client,
            ):
                yield NativeAgent(
                    app=agent_app,
                    client=client,
                    model=fake,
                    scope=scope,
                    config=config,
                    gateway=gw,
                )

    return _make
