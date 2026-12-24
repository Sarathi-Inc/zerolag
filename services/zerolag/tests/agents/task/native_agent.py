"""`make_native_task_agent`: a task agent inside Zerolag for tests, in-process on the `running`
app's DBOS (the template's `agent(...)` helper in `tests/test_research.py`).

It makes a project and a build id whose `AgentConfig` (template `task`) sits in the config
cache, so `durable.task_ctx` resolves it as it would a real build; points the native model
and tool clients at a fake model and a fake tool gateway; and gives the scope its model
token: a check scope's through `register_check`, a deployed one's sealed on its
`AgentRuntime`. Tasks then run exactly as in production: `durable.start` the research
workflow, whose steps resolve everything from the task's row.
"""

import asyncio
import copy
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2

from agents.fakes import MODEL_TOKEN, MODEL_URL, TOOLS, TOOLS_URL, FakeGateway, FakeModel
from agents.task.conftest import make_project
from zerolag.agents.config import AgentConfig
from zerolag.agents.scope import AgentScope
from zerolag.agents.task import durable
from zerolag.agents.task import settings as task_settings
from zerolag.agents.task.store import TERMINAL, TaskStore

RESEARCH = "agents.task.research_task"
PROMPT = "You research questions about online shops and write short, sourced reports.\n"


@dataclass
class NativeTaskAgent:
    app: Any
    model: FakeModel
    gateway: FakeGateway
    store: TaskStore
    config: AgentConfig
    scope: AgentScope

    async def start(
        self,
        input: Any = "Compare three shops' refund policies.",
        limits: dict[str, Any] | None = None,
        tools: list[str] | None = None,
        before: Callable[[str], Awaitable[None]] | None = None,
        webhook_url: str | None = None,
    ) -> str:
        """Create a research task and start its workflow. `before(task_id)` runs between
        the two: as if an earlier run of its steps had got that far, then crashed."""
        lowered = self.config.task.limits.lowered(limits)
        snapshot = task_settings.plan_snapshot(self.config, lowered)
        if tools is not None:
            snapshot["tools"] = tools
        task, _ = await self.store.create(
            input=input,
            items=None,
            instruction=None,
            limits={},
            webhook_url=webhook_url,
            idempotency_key=None,
            plan_snapshot=snapshot,
        )
        ctx = await durable.task_ctx(self.app, task.id)
        if before is not None:
            await before(task.id)
        await durable.start(self.app, ctx, task.id, RESEARCH)
        return task.id

    async def finished(self, task_id: str, timeout: float = 20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = await self.store.get(task_id)
            # the final `status` event is written just after the status itself
            if task.status in TERMINAL and await self.store.event_seq(task_id, "status:end"):
                return task
            await asyncio.sleep(0.05)
        raise AssertionError("the task didn't finish")

    async def events(self, task_id: str):
        return await self.store.events_after(task_id, 0)

    def offered(self, request_index: int) -> list[str]:
        return [t["name"] for t in self.model.requests[request_index]["body"].get("tools", [])]


def agent_config(
    tools: list[dict[str, Any]],
    *,
    task: dict[str, Any] | None = None,
    output: dict[str, Any] | None = None,
    skills: dict[str, str] | None = None,
    skill_index: tuple[dict, ...] = (),
) -> AgentConfig:
    """A task agent's config, as `config.from_files` reads it from agent.yaml."""
    out = output or {}
    spec = task_settings.task_spec(
        {"model": "anthropic/claude-haiku-5-5", "task": task or {}, "output": out}
    )
    json_out = out.get("format") == "json"
    return AgentConfig(
        template="task",  # type: ignore[arg-type]
        name="Shop researcher",
        model="anthropic/claude-haiku-5-5",
        prompt=PROMPT,
        tool_specs=tuple(copy.deepcopy(tools)),
        output_format="json" if json_out else "text",
        output_schema=out.get("schema") if json_out else None,
        memory=None,
        skills=skills or {},
        plan_version=1,
        skill_index=skill_index,
        task=spec,
    )


@asynccontextmanager
async def make_native_task_agent(
    app: Any,
    replies: list[Any],
    *,
    tools: list[dict[str, Any]] | None = None,
    gateway: FakeGateway | None = None,
    env: str = "check",
    task: dict[str, Any] | None = None,
    output: dict[str, Any] | None = None,
    webhook_secret: str | None = None,
    config: AgentConfig | None = None,
) -> AsyncIterator[NativeTaskAgent]:
    """`config` replaces the one made from `tools`, `task` and `output` (a rendered
    package read with `config.from_files`, say)."""
    fake = FakeModel(replies=list(replies))
    gw = gateway or FakeGateway()
    project_id, owner_id = await make_project(app)
    build_id = f"bld_{uuid.uuid4().hex[:12]}"
    if config is None:
        config = agent_config(TOOLS if tools is None else tools, task=task, output=output)
    app.state.__dict__.setdefault("agent_configs", {})[build_id] = config
    model_http = httpx2.AsyncClient(
        transport=httpx2.MockTransport(fake.handler), base_url=MODEL_URL
    )
    tools_http = httpx2.AsyncClient(transport=httpx2.MockTransport(gw.handler), base_url=TOOLS_URL)
    before = (app.state.native_model_http, app.state.native_tools_http)
    app.state.native_model_http, app.state.native_tools_http = model_http, tools_http
    if env == "check":
        scope = AgentScope(project_id, "check", f"chk_{uuid.uuid4().hex[:8]}")
        durable.register_check(
            app, scope, durable.CheckSecrets(model_token=MODEL_TOKEN, webhook_secret=webhook_secret)
        )
    else:
        scope = AgentScope(project_id, "deployed")
        await _deployed(app, project_id, owner_id, webhook_secret)
    store = TaskStore(app.state.sessionmaker, scope, build_id)
    try:
        yield NativeTaskAgent(app, fake, gw, store, config, scope)
    finally:
        app.state.native_model_http, app.state.native_tools_http = before
        durable.forget_check(app, scope)
        await model_http.aclose()
        await tools_http.aclose()


async def _deployed(
    app: Any, project_id: str, owner_id: str, webhook_secret: str | None = None
) -> None:
    from zerolag.assistant.runtime import seal
    from zerolag.runtime.models import AgentRuntime

    async with app.state.sessionmaker.begin() as db:
        db.add(
            AgentRuntime(
                project_id=project_id,
                owner_id=owner_id,
                slug=f"shop-{uuid.uuid4().hex[:8]}",
                deployed_status="running",
                agent_token_sealed=seal(MODEL_TOKEN, app.state.settings),
                webhook_secret_sealed=(
                    seal(webhook_secret, app.state.settings) if webhook_secret else None
                ),
            )
        )
