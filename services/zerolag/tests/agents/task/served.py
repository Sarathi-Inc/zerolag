"""`served`: a task agent's app inside Zerolag (`create_agent_app` for a `task` build), served
by uvicorn on the test's event loop so SSE and A2A streams really stream (the template's
`tests/test_tasks_api.py` `served`). The app runs on the `running` app's DBOS, with a fake
model and tool gateway (`make_native_task_agent`) and the admission tick running fast.

Until Task 8's streaming transport lands these tests call the agent app directly, not
through the native router.
"""

import asyncio
import hmac
import socket
import time
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import uvicorn

from agents.fakes import AGENT_KEY, MODEL_TOKEN
from agents.task.native_agent import make_native_task_agent
from zerolag.agents.app import create_agent_app
from zerolag.agents.task import admission, messages, service, workflows
from zerolag.assistant import runtime as jobs

SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
AUTH = {"Authorization": f"Bearer {AGENT_KEY}"}
PUBLIC = "93.184.216.34"
BATCH = {"shape": "batch", "item_concurrency": 2}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _key_check(given: str) -> bool:
    return hmac.compare_digest(given.encode(), AGENT_KEY.encode())


class Served:
    def __init__(self, host: Any, a: Any, agent_app: Any, client: httpx2.AsyncClient) -> None:
        self.host, self.a, self.app, self.client = host, a, agent_app, client
        self.store, self.model, self.gateway = a.store, a.model, a.gateway
        self.messages = messages
        self.state: service.TaskAgent = agent_app.state.task_agent

    async def create(self, body, headers=None, expect=202):
        r = await self.client.post("/v1/tasks", json=body, headers=headers or {})
        assert r.status_code == expect, r.text
        return r.json()

    async def get(self, task_id):
        r = await self.client.get(f"/v1/tasks/{task_id}")
        assert r.status_code == 200, r.text
        return r.json()

    async def done(self, task_id, timeout=20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = await self.get(task_id)
            if "result" in task and await self.store.event_seq(task_id, "status:end"):
                return task
            await asyncio.sleep(0.05)
        raise AssertionError("the task didn't finish")


@asynccontextmanager
async def served(
    host: Any,
    replies=(),
    *,
    task: dict[str, Any] | None = None,
    webhook_secret: str | None = SECRET,
    config: Any = None,
    public_url: str | None = None,
    **kw: Any,
):
    """`host` is the `running` app. `task` is agent.yaml's task section; `config` a whole
    AgentConfig (else `native_agent.agent_config`'s)."""
    before = workflows.webhook_resolver
    workflows.webhook_resolver = lambda h: [PUBLIC]
    async with make_native_task_agent(
        host, list(replies), task=task, webhook_secret=webhook_secret, config=config, **kw
    ) as a:
        agent_app = create_agent_app(
            a.config,
            a.scope,
            host=host,
            sessionmaker=host.state.sessionmaker,
            model_http=host.state.native_model_http,
            tools_http=host.state.native_tools_http,
            model_token=MODEL_TOKEN,
            agent_key_check=_key_check,
            build_id=a.store.build_id,
            public_url=public_url,
        )
        ticking = asyncio.create_task(admission.run_admission(host, interval_s=0.1))
        port = free_port()
        server = uvicorn.Server(
            uvicorn.Config(
                agent_app, host="127.0.0.1", port=port, lifespan="off", log_level="error"
            )
        )
        try:
            async with agent_app.router.lifespan_context(agent_app):
                serving = asyncio.create_task(server.serve())
                while not server.started:
                    await asyncio.sleep(0.01)
                try:
                    async with httpx2.AsyncClient(
                        base_url=f"http://127.0.0.1:{port}", headers=AUTH, timeout=20
                    ) as client:
                        yield Served(host, a, agent_app, client)
                finally:
                    server.should_exit = True
                    await serving
        finally:
            ticking.cancel()
            await asyncio.gather(ticking, return_exceptions=True)
            service.set_draining(host, False)
            workflows.webhook_resolver = before


async def bare_task(store, shape="research"):
    """A task no workflow runs: it holds a workflow id DBOS doesn't know, so admission never
    starts it (as the template's tests stored one without queueing it)."""
    task, _ = await store.create(
        input="q" if shape == "research" else None,
        items=None if shape == "research" else ["x", "y"],
        instruction=None,
        limits={},
        webhook_url=None,
        idempotency_key=None,
        plan_snapshot={"shape": shape},
    )
    await store.set_workflow(task.id, f"{task.id}:bare", jobs.APP_VERSION)
    return await store.get(task.id)
