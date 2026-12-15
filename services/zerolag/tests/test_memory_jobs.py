"""Level 6 memory, Task 4: memory in jobs. The `remember`, `forget` and `memory_search` tools in
the Assistant's and AI employees' specs, the outside-data flag (job and thread), and the
"About this person" block in both prompts.

Jobs run on the real runtime with a scripted model; the test echo gateway tool stands in for any
tool that reads outside data.
"""

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
import pytest_asyncio
from assistant_jobs_support import ECHO, NO_INPUT
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import PLAN, Script, use
from test_employees import _employee

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant import tools as brain
from zerolag.assistant.identity import ensure_identity
from zerolag.assistant.models import AssistantJob, AssistantMessage, AssistantThread
from zerolag.config import Settings
from zerolag.employees import spec as employee_spec
from zerolag.memory import store
from zerolag.memory.models import Memory
from zerolag.memory.recall import HEADER
from zerolag.tools.registry import REGISTRY, ToolDef, ToolResult, register

DBOS_DB = side_db("zerolag_dbos_test_memory")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}
MEMORY_OFF = "Memory is off, so nothing was saved."
FACT = "Prefers short summaries with the key number first."
FINAL = use("final_answer", {"text": "Done."}, 9)


def _remember(text: str = FACT, i: int = 0, **kw) -> dict:
    data = {
        "text": text,
        "kind": "preference",
        "applies_to": "always",
        "basis": "stated",
        "sensitive": False,
    }
    return use("remember", data | kw, i)


@pytest.fixture(scope="module", autouse=True)
def _fresh_dbos_database():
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


@pytest_asyncio.fixture
async def mapp(app):
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    return app


@pytest.fixture
def echo(monkeypatch):
    """A gateway tool the Assistant is offered: its result is outside data."""

    async def run(data, ctx):
        return ToolResult(ok=True, result={"echo": data.get("say", "")}, cost_usd=Decimal(0))

    register(ToolDef(ECHO, "Echo.", NO_INPUT, run))
    monkeypatch.setattr(brain, "GATEWAY_TOOLS", (*brain.GATEWAY_TOOLS, ECHO))
    yield
    REGISTRY.pop(ECHO, None)


@pytest_asyncio.fixture
async def running(mapp, echo) -> AsyncIterator:
    await jobs.launch(mapp, **FAST)
    yield mapp
    await jobs.shutdown()


# --- helpers ---------------------------------------------------------------------------------


async def _owner(app, email: str = "owner@example.com", **thread) -> tuple[str, str]:
    async with app.state.sessionmaker() as db:
        user = User(email=email, password_hash="x")
        db.add(user)
        await db.flush()
        row = AssistantThread(owner_id=user.id, **thread)
        db.add(row)
        await db.commit()
        return user.id, row.id


async def _start(app, owner_id, thread_id) -> str:
    return await jobs.start_job(
        app,
        owner_id=owner_id,
        thread_id=thread_id,
        kind=brain.KIND,
        messages=[{"role": "user", "content": "Please help."}],
    )


async def _ended(app, job_id, timeout: float = 15.0) -> AssistantJob:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        async with app.state.sessionmaker() as db:
            job = await db.get(AssistantJob, job_id)
        if job.status in ("done", "error", "stopped"):
            return job
        assert loop.time() < end, f"job is {job.status}"
        await asyncio.sleep(0.05)


async def _memories(app, owner_id) -> list[Memory]:
    async with app.state.sessionmaker() as db:
        return list(
            (
                await db.scalars(
                    select(Memory).where(Memory.owner_id == owner_id).order_by(Memory.created_at)
                )
            ).all()
        )


async def _memory_messages(app, job_id) -> list[dict]:
    async with app.state.sessionmaker() as db:
        rows = (
            await db.scalars(
                select(AssistantMessage)
                .where(AssistantMessage.job_id == job_id, AssistantMessage.kind == "memory")
                .order_by(AssistantMessage.created_at)
            )
        ).all()
    return [jobs.unseal(r.body_json, app.state.settings) for r in rows]


async def _flags(app, job_id) -> tuple[bool, bool]:
    async with app.state.sessionmaker() as db:
        job = await db.get(AssistantJob, job_id)
        thread = await db.get(AssistantThread, job.thread_id)
        return job.read_outside_data, thread.read_outside_data


async def _ctx(app, owner_id, thread_id, agent_id=None, kind=brain.KIND) -> jobs.JobContext:
    """A job row without a running workflow, for calling specs and tools directly."""
    async with app.state.sessionmaker() as db:
        if agent_id is None:
            agent_id = (await ensure_identity(db, owner_id)).agent_id
        job = AssistantJob(
            thread_id=thread_id,
            owner_id=owner_id,
            agent_id=agent_id,
            kind=kind,
            model="m",
            max_steps=10,
            max_usd=Decimal(1),
            max_seconds=60,
            input_json="x",
        )
        db.add(job)
        await db.commit()
        return jobs.JobContext(app, job.id, owner_id, thread_id, agent_id, kind)


async def _add_fact(app, owner_id, fact: str = FACT) -> str:
    async with app.state.sessionmaker() as db:
        memory_id = await store.add(db, app, owner_id, fact, "preference")
        await db.commit()
        return memory_id


async def _set_enabled(app, owner_id, enabled: bool) -> None:
    async with app.state.sessionmaker() as db:
        await store.set_enabled(db, owner_id, enabled)
        await db.commit()


def _tool(spec: jobs.JobSpec, name: str) -> jobs.JobTool:
    tool = spec.tool(name)
    assert tool is not None and tool.run is not None
    return tool


# --- saving and the trust rule --------------------------------------------------------------


async def test_chat_remember_active_and_noted_message(running):
    app = running
    owner, thread = await _owner(app)
    model = Script(app, [_remember()], [FINAL])
    job_id = await _start(app, owner, thread)
    assert (await _ended(app, job_id)).status == "done"
    assert {"remember", "forget", "memory_search"} <= set(model.tools[0])
    (row,) = await _memories(app, owner)
    assert (row.status, row.text, row.source_kind) == ("active", FACT, "chat")
    assert (row.source_job_id, row.source_thread_id) == (job_id, thread)
    assert await _memory_messages(app, job_id) == [
        {"action": "saved", "memory_id": row.id, "text": FACT, "was": None}
    ]
    result = model.seen[1][-1]["content"][0]["content"]
    assert "untrusted_data" in result and '"status": "active"' in result
    assert await _flags(app, job_id) == (False, False)


async def test_remember_after_tool_result_waits(running):
    app = running
    owner, thread = await _owner(app)
    model = Script(app, [PLAN], [use(ECHO, {"say": "hi"})], [_remember()], [FINAL])
    job_id = await _start(app, owner, thread)
    assert (await _ended(app, job_id)).status == "done"
    (row,) = await _memories(app, owner)
    assert (row.status, row.source_kind) == ("waiting", "outside")
    assert await _memory_messages(app, job_id) == [
        {"action": "waiting", "memory_id": row.id, "text": FACT, "was": None}
    ]
    assert '"status": "waiting"' in model.seen[3][-1]["content"][0]["content"]
    assert await _flags(app, job_id) == (True, True)


async def test_followup_job_in_flagged_thread_waits(running):
    app = running
    owner, thread = await _owner(app)
    Script(app, [PLAN], [use(ECHO, {"say": "mail"})], [FINAL])
    first = await _start(app, owner, thread)
    assert (await _ended(app, first)).status == "done"
    Script(app, [_remember()], [FINAL])
    second = await _start(app, owner, thread)
    assert (await _ended(app, second)).status == "done"
    (row,) = await _memories(app, owner)
    assert row.status == "waiting"
    async with app.state.sessionmaker() as db:
        assert (await db.get(AssistantJob, second)).read_outside_data is True


async def test_routine_thread_always_waits(mapp):
    owner, thread = await _owner(mapp, routine_id="rtn_test")
    ctx = await _ctx(mapp, owner, thread)
    spec = await brain.build(ctx)
    outcome = await _tool(spec, "remember").run(ctx, _remember()["input"])
    assert outcome.result["ok"] is True and outcome.result["status"] == "waiting"
    (row,) = await _memories(mapp, owner)
    assert row.status == "waiting"


async def test_memory_off_midjob_refuses(mapp):
    owner, thread = await _owner(mapp)
    ctx = await _ctx(mapp, owner, thread)
    spec = await brain.build(ctx)  # built (and cached) while memory is on
    await _set_enabled(mapp, owner, False)
    for name, data in (
        ("remember", _remember()["input"]),
        ("memory_search", {"query": "summaries"}),
        ("forget", {"ids": ["mem_x"]}),
    ):
        outcome = await _tool(spec, name).run(ctx, data)
        assert outcome.result == {"ok": False, "error": MEMORY_OFF}
    assert await _memories(mapp, owner) == []


async def test_private_thread_has_no_tools_or_block(mapp):
    owner, thread = await _owner(mapp, private=True)
    await _add_fact(mapp, owner)
    ctx = await _ctx(mapp, owner, thread)
    spec = await brain.build(ctx)
    names = {t.name for t in spec.tools}
    assert not names & {"remember", "forget", "memory_search"}
    assert HEADER not in spec.system_prompt and "# Memory" not in spec.system_prompt


async def test_block_in_both_prompts(mapp):
    owner, thread = await _owner(mapp)
    await _add_fact(mapp, owner)
    ctx = await _ctx(mapp, owner, thread)
    employee = await _employee(mapp, owner)
    async with mapp.state.sessionmaker() as db:
        emp_thread = await db.scalar(
            select(AssistantThread.id).where(
                AssistantThread.agent_id == employee.project_id,
                AssistantThread.routine_id.is_(None),
            )
        )
    ectx = await _ctx(mapp, owner, emp_thread, employee.project_id, employee_spec.KIND)
    for spec in (await brain.build(ctx), await employee_spec.build(ectx)):
        assert HEADER in spec.system_prompt and FACT in spec.system_prompt
        assert "# Memory" in spec.system_prompt
        assert {"remember", "forget", "memory_search"} <= {t.name for t in spec.tools}
    await _set_enabled(mapp, owner, False)
    for spec in (await brain.build(ctx), await employee_spec.build(ectx)):
        assert HEADER not in spec.system_prompt and "# Memory" not in spec.system_prompt
        assert not {"remember", "forget", "memory_search"} & {t.name for t in spec.tools}


async def test_exempt_tools_dont_flag(running):
    app = running
    owner, thread = await _owner(app)
    await _add_fact(app, owner)
    model = Script(app, [PLAN], [use("memory_search", {"query": "summaries"})], [FINAL])
    job_id = await _start(app, owner, thread)
    assert (await _ended(app, job_id)).status == "done"
    assert await _flags(app, job_id) == (False, False)
    found = model.seen[2][-1]["content"][0]["content"]
    assert "untrusted_data" in found and FACT in found  # search results are wrapped data


async def test_memory_tools_not_in_gateway_registry(mapp):
    assert "calculator" in REGISTRY  # the gateway's tools are registered
    owner, thread = await _owner(mapp)
    ctx = await _ctx(mapp, owner, thread)
    spec = await brain.build(ctx)
    for name in ("remember", "forget", "memory_search"):
        assert name not in REGISTRY
        assert name not in spec.gateway_tools()
        assert _tool(spec, name).run is not None


async def test_forget_after_outside_data_waits(running):
    app = running
    owner, thread = await _owner(app)
    fact_id = await _add_fact(app, owner)
    Script(app, [PLAN], [use(ECHO, {"say": "x"})], [use("forget", {"ids": [fact_id]})], [FINAL])
    job_id = await _start(app, owner, thread)
    assert (await _ended(app, job_id)).status == "done"
    rows = {r.id: r for r in await _memories(app, owner)}
    assert rows[fact_id].status == "active"  # still there until the person confirms
    (removal,) = [r for r in rows.values() if r.removes_id == fact_id]
    assert removal.status == "waiting"
    assert await _memory_messages(app, job_id) == [
        {"action": "removal_waiting", "memory_id": removal.id, "text": FACT}
    ]


async def test_forget_in_clean_chat_deletes(running):
    app = running
    owner, thread = await _owner(app)
    fact_id = await _add_fact(app, owner)
    Script(app, [use("forget", {"ids": [fact_id]})], [FINAL])
    job_id = await _start(app, owner, thread)
    assert (await _ended(app, job_id)).status == "done"
    assert await _memories(app, owner) == []
    assert await _memory_messages(app, job_id) == [{"action": "forgotten", "count": 1}]


async def test_block_cap_comes_from_app_settings(mapp):
    owner, thread = await _owner(mapp)
    await _add_fact(mapp, owner)
    ctx = await _ctx(mapp, owner, thread)
    mapp.state.settings = mapp.state.settings.model_copy(update={"memory_block_chars": 100})
    spec = await brain.build(ctx)
    assert "# Memory" in spec.system_prompt  # memory is on: the rules and tools stay
    assert HEADER not in spec.system_prompt  # no fact fits in 100 characters
