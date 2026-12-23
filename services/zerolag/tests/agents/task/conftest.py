"""Task agents on Zerolag's DBOS: a private DBOS system database per test module, a
`running` app (DBOS launched in-process) and helpers to make projects and tasks."""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from agents.task import durable_support  # noqa: F401  (registers the test workflows)
from agents.task.durable_support import PROBE
from zerolag.accounts.models import User
from zerolag.agents.scope import AgentScope
from zerolag.agents.task.store import TaskStore
from zerolag.assistant import runtime as jobs
from zerolag.builder.models import Project
from zerolag.config import Settings

DBOS_DB = side_db("zerolag_dbos_tasks_test")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
WAITING = ("PENDING", "ENQUEUED")


@pytest.fixture(scope="module")
def _fresh_dbos_database():
    """A clean DBOS system database for the module (DBOS creates it on launch)."""

    async def drop() -> None:
        admin = make_url(TEST_DB_URL).set(database="postgres")
        engine = create_async_engine(admin, isolation_level="AUTOCOMMIT")
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{DBOS_DB}" WITH (FORCE)'))
        await engine.dispose()

    asyncio.run(drop())


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "dbos_database_url": DBOS_URL.render_as_string(hide_password=False),
        }
    )


async def cancel_everything() -> None:
    """Cancel every unfinished workflow, so the next launch (another test) resumes none."""
    from dbos import DBOS

    for w in await DBOS.list_workflows_async(
        status=list(WAITING), load_input=False, load_output=False
    ):
        await DBOS.cancel_workflow_async(w.workflow_id)


@pytest_asyncio.fixture
async def running(app, _fresh_dbos_database) -> AsyncIterator:
    PROBE.reset()
    await jobs.launch(app)
    try:
        yield app
    finally:
        if jobs.running(app):
            await cancel_everything()
            await jobs.shutdown()


async def make_project(app, owner_id: str | None = None) -> tuple[str, str]:
    """A project (and its owner, new unless given): (project_id, owner_id)."""
    async with app.state.sessionmaker() as db:
        if owner_id is None:
            user = User(email=f"o-{uuid.uuid4().hex[:8]}@x.io", password_hash="x")
            db.add(user)
            await db.flush()
            owner_id = user.id
        project = Project(owner_id=owner_id, title="t", prompt="p")
        db.add(project)
        await db.commit()
        return project.id, owner_id


def store_for(app, project_id: str, env: str = "deployed", session: str = "") -> TaskStore:
    return TaskStore(app.state.sessionmaker, AgentScope(project_id, env, session))  # type: ignore[arg-type]


async def new_task(
    store: TaskStore,
    input=None,
    *,
    items=None,
    webhook_url=None,
    shape: str | None = None,
    **snapshot,
):
    task, _ = await store.create(
        input=input,
        items=items,
        instruction=None,
        limits={},
        webhook_url=webhook_url,
        idempotency_key=None,
        plan_snapshot={"shape": shape or ("batch" if items is not None else "research")} | snapshot,
    )
    return task


async def wait_for(check, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := await check():
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def finished(store: TaskStore, task_id: str, timeout: float = 20.0):
    async def check():
        task = await store.get(task_id)
        return task if task.status in ("succeeded", "interrupted", "failed") else None

    return await wait_for(check, timeout)


async def steps_of(store: TaskStore, task_id: str) -> list[int]:
    events = await store.events_after(task_id, 0)
    return [e.data["step"] for e in events if e.type == "note" and "step" in e.data]
