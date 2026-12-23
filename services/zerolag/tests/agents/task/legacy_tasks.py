"""A task agent deployed as a container before task agents moved inside Zerolag: its
`tasks.db` is written by the task template's own store (`templates/task/skeleton/app/
taskstore.py`, loaded as a package of its own), so the copy reads exactly what a container
wrote; and a FakeTarget container holds the agent's key, model token and webhook secret in
its environment, its record naming the container."""

import importlib
import importlib.util
import secrets
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from zerolag.agents.scope import AgentScope
from zerolag.agents.task.store import TaskStore
from zerolag.assistant.runtime import seal
from zerolag.generate.models import Build
from zerolag.proxy.tokens import hash_token, issue_token
from zerolag.runtime import agents
from zerolag.runtime.models import AgentRuntime

APP_DIR = Path(__file__).resolve().parents[5] / "templates" / "task" / "skeleton" / "app"
PACKAGE = "zl_task_template_app"
NAME = "zl-deployed-refund-helper"
VOLUME = "zl-data-refund-helper"
TASKS_DB = "/agent/data/tasks.db"
SECRET = "whsec_" + "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"  # the Standard Webhooks test vector
HOOK = "https://hooks.example.com/hook"


def template_store_module() -> Any:
    """The template's `taskstore` module (its package loaded once under a name of its own)."""
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, APP_DIR / "__init__.py", submodule_search_locations=[str(APP_DIR)]
        )
        assert spec is not None and spec.loader is not None
        package = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = package
        spec.loader.exec_module(package)
    return importlib.import_module(f"{PACKAGE}.taskstore")


class TemplateTasks:
    """The container's task database, written through the template's store."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.store = template_store_module().TaskStore(f"sqlite+aiosqlite:///{path}")

    def bytes(self) -> bytes:
        return self.path.read_bytes()

    async def task(
        self,
        status: str = "succeeded",
        *,
        input: Any = "Compare three shops' refund policies.",
        items: list[Any] | None = None,
        webhook_url: str | None = None,
        result: Any = None,
        events: int = 2,
        delivered: int | None = 200,
    ) -> str:
        """A task the container ran up to `status`, with `events` events (plus its final one
        when it ended), a note, a plan, a model turn and, when it ended with a webhook URL,
        one delivery."""
        shape = "batch" if items is not None else "research"
        task, _ = await self.store.create(
            input=None if items is not None else input,
            items=items,
            instruction=None,
            limits={"max_minutes": 30},
            webhook_url=webhook_url,
            idempotency_key=None,
            plan_snapshot={"shape": shape, "prompt": "p", "tools": ["web_search"]},
        )
        await self.store.set_workflow(task.id, task.id, "zerolag-task-1")
        if status == "queued":
            return task.id
        await self.store.set_status(task.id, "running")
        for i in range(events):
            await self.store.append_event(task.id, "note", {"step": i + 1}, key=f"note:{i}")
        await self.store.add_note(task.id, "Shop A refunds in 30 days.", ["https://a.example"])
        await self.store.set_plan(task.id, [{"text": "Read the policies", "status": "done"}])
        await self.store.save_turn(task.id, "turn:1", [{"role": "user", "content": "go"}])
        await self.store.add_usage(
            task.id, tokens_in=120, tokens_out=40, cost_usd=0.01, tool_calls=3, running_s=4.5
        )
        if items is not None:
            await self.store.set_item(task.id, 0, status="succeeded", result={"ok": 1})
        if status == "running":
            return task.id
        await self.finish(task.id, status, result=result, delivered=delivered)
        return task.id

    async def finish(
        self,
        task_id: str,
        status: str = "succeeded",
        *,
        result: Any = None,
        delivered: int | None = 200,
    ) -> None:
        """End a task as the container's workflow does: status, final event and, with a
        webhook URL, its first delivery attempt answered `delivered` (a non-2xx one is to be
        tried again in 30 s; None: not tried yet)."""
        await self.store.set_status(
            task_id, status, result=result if result is not None else {"report": "done"}
        )
        await self.store.append_event(task_id, "status", {"status": status}, key="status:end")
        task = await self.store.get(task_id)
        if task.webhook_url and delivered is not None:
            await self.delivery(task_id, status, 1, delivered)

    async def delivery(self, task_id: str, event: str, attempt: int, code: int | None) -> None:
        retry = code is None or not 200 <= code < 300
        next_at = datetime.now(UTC) + timedelta(seconds=30) if retry else None
        await self.store.add_delivery(task_id, event, f"{task_id}:{event}", attempt, code, next_at)


@asynccontextmanager
async def template_tasks() -> AsyncIterator[TemplateTasks]:
    with tempfile.TemporaryDirectory() as d:
        t = TemplateTasks(Path(d) / "tasks.db")
        await t.store.start()
        try:
            yield t
        finally:
            await t.store.stop()


async def legacy_task_agent(
    app: Any, fake_target: Any, db: bytes | None, *, webhook_secret: str = SECRET
) -> dict[str, Any]:
    """A task agent deployed as a container before plan 2: its record names the container,
    which holds its key, model token (the build's tools and limits) and webhook secret in
    its environment and its tasks in `tasks.db` (`db`; None: no file)."""
    from test_runtime_deploy import login
    from test_runtime_preview import StubTaskAgent, _ready_task_project

    c, owner = await login(app)
    pid, build_id = await _ready_task_project(app, owner)
    key = f"zla_{secrets.token_urlsafe(24)}"
    async with app.state.sessionmaker() as s:
        build = await s.get(Build, build_id)
        task = await agents.task_of(s, build)
        tools = await agents.tools_of(s, build)
        rt = AgentRuntime(project_id=pid, owner_id=owner, slug="refund-helper")
        s.add(rt)
        await s.flush()
        token, row = await issue_token(
            s,
            owner,
            "agent",
            "Deployed agent",
            agent_id=rt.id,
            tools=tools,
            max_tool_calls=agents.tool_call_limit(task),
            long_running=True,
        )
        rt.deployed_build_id = build_id
        rt.deployed_container = NAME
        rt.deployed_status = "running"
        rt.agent_key_hash = hash_token(key)
        rt.agent_key_sealed = seal(key, app.state.settings)
        rt.agent_token_id = row.id
        rt.deployed_at = datetime.now(UTC)
        await s.commit()
    stub = StubTaskAgent()
    fake_target.app_factory = lambda env: stub
    labels = {"zerolag.owner": owner, "zerolag.project": pid, "zerolag.template": "task"}
    env = {"AGENT_API_KEY": key, "MODEL_API_KEY": token, "WEBHOOK_SECRET": webhook_secret}
    await fake_target.run(
        NAME, f"zerolag-agent/refund-helper:{build_id}", env, labels, "deployed",
        {VOLUME: "/agent/data"},
    )  # fmt: skip
    if db is not None:
        put_db(fake_target, db)
    return {
        "c": c, "owner": owner, "pid": pid, "build_id": build_id, "key": key, "token": token,
        "stub": stub,
    }  # fmt: skip


def put_db(fake_target: Any, db: bytes) -> None:
    """The container's (and its volume's) tasks.db is now `db`."""
    fake_target.files.setdefault(NAME, {})[TASKS_DB] = db
    fake_target.volume_files.setdefault(VOLUME, {})[TASKS_DB] = db


def native_store(app: Any, pid: str) -> TaskStore:
    return TaskStore(app.state.sessionmaker, AgentScope(pid, "deployed"))


async def native_runtime(app: Any, pid: str) -> AgentRuntime:
    async with app.state.sessionmaker() as s:
        return await s.scalar(select(AgentRuntime).where(AgentRuntime.project_id == pid))
