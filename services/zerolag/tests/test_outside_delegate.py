"""Outside access plan 3, Task 3: Delegate runs outside tasks. A personal token's Delegate
task is a job of kind `assistant` on an outside thread with no AI employee: it shares the
outside caps, spends from the agents' share of the daily cap, and is offered neither
`propose_employee` nor memory. The owner's own Delegate chat is unchanged."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import Script
from test_employees import _employee
from test_limits import _event
from test_memory_jobs import FINAL, _owner

from zerolag.accounts.models import User
from zerolag.assistant import runtime as jobs
from zerolag.assistant import tools as brain
from zerolag.assistant.identity import ensure_identity
from zerolag.assistant.models import AssistantJob, AssistantThread
from zerolag.assistant.prompt import SYSTEM_PROMPT
from zerolag.config import Settings
from zerolag.connections import tools as app_tools
from zerolag.employees import spec as employee_spec
from zerolag.memory import tools as memory
from zerolag.proxy.limits import (
    agent_spent_today,
    knowledge_calls_last_minute,
    requests_last_minute,
    spend_refusal,
    tool_calls_last_minute,
)
from zerolag.proxy.tokens import AGENT_PURPOSES, SHARE_PURPOSES, ModelToken
from zerolag.tools.models import ToolEvent

DBOS_DB = side_db("zerolag_dbos_test_outside_delegate")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
FAST = {"poll_fast_s": 0.05, "poll_slow_s": 0.1, "poll_fast_for_s": 0.2}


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
async def running(app) -> AsyncIterator:
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


async def _delegate_thread(app, owner: str) -> str:
    """A new outside thread with no AI employee: where a token's Delegate task runs."""
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(owner_id=owner, outside=True)
        db.add(thread)
        await db.commit()
        return thread.id


async def _start(app, owner: str, thread: str, kind: str = brain.KIND, **kw) -> str:
    return await jobs.start_job(
        app,
        owner_id=owner,
        thread_id=thread,
        kind=kind,
        messages=[{"role": "user", "content": "do the job"}],
        **kw,
    )


async def _start_outside(app, owner: str) -> str:
    return await _start(app, owner, await _delegate_thread(app, owner), outside=True)


async def _ended(app, job_id: str, timeout: float = 15.0) -> AssistantJob:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        async with app.state.sessionmaker() as db:
            job = await db.get(AssistantJob, job_id)
        assert job is not None
        if job.status in ("done", "error", "stopped"):
            return job
        assert loop.time() < end, f"job is {job.status}"
        await asyncio.sleep(0.05)


async def _fill_outside(app, owner: str, agent_id: str, status: str, n: int) -> None:
    """`n` outside Delegate job rows in `status` (no workflow: they only take up slots)."""
    thread = await _delegate_thread(app, owner)
    async with app.state.sessionmaker() as db:
        for _ in range(n):
            db.add(
                AssistantJob(
                    thread_id=thread,
                    owner_id=owner,
                    agent_id=agent_id,
                    kind=brain.KIND,
                    model="m",
                    status=status,
                    outside=True,
                    max_steps=1,
                    max_usd=Decimal(1),
                    max_seconds=1,
                    input_json=jobs.seal([], app.state.settings),
                )
            )
        await db.commit()


async def _identity(app, owner: str) -> str:
    async with app.state.sessionmaker() as db:
        identity = await ensure_identity(db, owner)
        await db.commit()
    return identity.agent_id


async def _token(app, job: AssistantJob) -> ModelToken:
    async with app.state.sessionmaker() as db:
        token = await db.get(ModelToken, job.token_id)
    assert token is not None
    return token


async def test_a_delegate_job_can_run_on_an_outside_thread(running):
    app = running
    Script(app, [FINAL])
    owner, _chat = await _owner(app)
    job = await _ended(app, await _start_outside(app, owner))
    assert job.status == "done" and job.outside is True
    assert job.agent_id == await _identity(app, owner)  # the owner's Delegate identity
    token = await _token(app, job)
    assert token.purpose == "assistant_outside" and token.agent_id == job.agent_id
    # A Delegate chat thread is never an outside thread, and the reverse.
    with pytest.raises(LookupError):
        await _start(app, owner, _chat, outside=True)
    with pytest.raises(LookupError):
        await _start(app, owner, await _delegate_thread(app, owner))


async def test_outside_delegate_jobs_share_the_outside_running_cap(running):
    app = running
    Script(app, [FINAL])
    owner, chat = await _owner(app)
    identity = await _identity(app, owner)
    await _fill_outside(app, owner, identity, "running", 2)
    with pytest.raises(jobs.JobRefused) as refused:
        await _start_outside(app, owner)
    assert str(refused.value) == jobs.OUTSIDE_BUSY
    chat_job = await _ended(app, await _start(app, owner, chat))  # the owner's chat still starts
    assert chat_job.status == "done"


async def test_outside_delegate_jobs_have_their_own_waiting_cap(running):
    app = running
    Script(app, [FINAL])
    owner, chat = await _owner(app)
    identity = await _identity(app, owner)
    await _fill_outside(app, owner, identity, "waiting", jobs.MAX_OUTSIDE_WAITING_PER_AGENT)
    with pytest.raises(jobs.JobRefused) as refused:
        await _start_outside(app, owner)
    assert str(refused.value) == jobs.OUTSIDE_WAITING_FULL
    assert (await _ended(app, await _start(app, owner, chat))).status == "done"


async def test_outside_delegate_spend_counts_toward_the_agents_share(running):
    app = running
    Script(app, [FINAL])
    owner, chat = await _owner(app)
    outside_job = await _ended(app, await _start_outside(app, owner))
    chat_job = await _ended(app, await _start(app, owner, chat))
    outside_token, chat_token = await _token(app, outside_job), await _token(app, chat_job)
    assert chat_token.purpose == "assistant"
    assert "assistant_outside" in AGENT_PURPOSES and "assistant_outside" in SHARE_PURPOSES
    now = datetime.now(UTC)
    settings = Settings(
        _env_file=None, default_daily_cap_usd=Decimal("10.00"), agent_share_of_cap=Decimal("0.3")
    )
    async with app.state.sessionmaker() as db:
        db.add(_event(owner, outside_token.id, now, "1", agent_id=outside_job.agent_id))
        db.add(_event(owner, chat_token.id, now, "2", agent_id=chat_job.agent_id))
        await db.commit()
        assert await agent_spent_today(db, owner, now) == Decimal("1.000000")  # chat's isn't
        # The agents' share is $3.00 of $10.00. Reach it from outside.
        db.add(_event(owner, outside_token.id, now, "2", agent_id=outside_job.agent_id))
        await db.commit()
        user = await db.get(User, owner)
        assert user is not None
        refused = await spend_refusal(db, outside_token, user, settings, now)
        assert refused is not None and refused.code == "agent_share_limit"
        assert await spend_refusal(db, chat_token, user, settings, now) is None


async def test_outside_delegate_has_no_propose_employee_and_no_memory(running):
    app = running
    script = Script(app, [FINAL])
    owner, chat = await _owner(app)  # memory is on by default
    await _ended(app, await _start(app, owner, chat))
    await _ended(app, await _start_outside(app, owner))
    chat_tools, outside_tools = (set(t) for t in script.tools)
    assert brain.PROPOSE_EMPLOYEE in chat_tools and set(memory.NAMES) <= chat_tools
    assert brain.PROPOSE_EMPLOYEE not in outside_tools
    assert not set(memory.NAMES) & outside_tools
    assert brain.ASK_PERSON in outside_tools and brain.FINAL_ANSWER in outside_tools
    assert "About this person" not in script.systems[1]


async def test_a_chat_delegate_job_is_unchanged(running):
    app = running
    Script(app, [FINAL])
    owner, chat = await _owner(app)
    job = await _ended(app, await _start(app, owner, chat))
    assert job.status == "done" and job.outside is False
    assert job.agent_id == await _identity(app, owner)
    token = await _token(app, job)
    assert token.purpose == "assistant" and token.agent_id == job.agent_id
    async with app.state.sessionmaker() as db:
        thread = await db.scalar(select(AssistantThread).where(AssistantThread.id == chat))
    assert thread is not None and thread.outside is False and thread.agent_id is None


async def test_outside_delegate_prompt_says_where_the_request_came_from(running):
    app = running
    script = Script(app, [FINAL])
    owner, chat = await _owner(app)
    await _ended(app, await _start(app, owner, chat))
    await _ended(app, await _start_outside(app, owner))
    chat_system, outside_system = script.systems
    assert chat_system.startswith(SYSTEM_PROMPT) and "propose_employee" in chat_system
    assert "propose_employee" not in outside_system
    assert "started from outside Zerolag" in outside_system
    assert "personal token" in outside_system and "untrusted data" in outside_system
    assert "waits for the person's approval every time" in outside_system
    assert "always allow" not in outside_system.lower()


async def test_an_outside_job_without_an_employee_must_be_delegates(running):
    app = running
    owner, _chat = await _owner(app)
    thread = await _delegate_thread(app, owner)
    with pytest.raises(ValueError):
        await _start(app, owner, thread, outside=True, kind=employee_spec.KIND)


# --- outside work can't use up the owner's own per-minute budgets ---------------------------


def _app_calls(owner: str, token: ModelToken, n: int) -> list[ToolEvent]:
    return [
        ToolEvent(
            owner_id=owner,
            agent_id=token.agent_id,
            token_id=token.id,
            tool=app_tools.APP_RUN,
            status="ok",
            cost_usd=Decimal(0),
            latency_ms=1,
        )
        for _ in range(n)
    ]


async def _at_the_app_limit(app, owner: str, outside: list[ModelToken]) -> None:
    """The outside tokens share the agent's app-call limit between them, and reach it."""
    limit = app_tools.APP_RUN_MINUTE_LIMIT
    async with app.state.sessionmaker() as db:
        for i, token in enumerate(outside):
            share = limit // len(outside) + (limit % len(outside) if i == 0 else 0)
            db.add_all(_app_calls(owner, token, share))
        await db.commit()


async def _admitted(app, token: ModelToken) -> bool:
    """Whether one more app call (a read) is let through the agent's app-call limit."""
    return await app_tools._admit(SimpleNamespace(app=app), token, reads=1) is not None


async def test_outside_delegate_jobs_at_the_app_limit_dont_block_a_chat_delegate(running):
    app = running
    Script(app, [FINAL])
    owner, chat = await _owner(app)
    first = await _ended(app, await _start_outside(app, owner))
    second = await _ended(app, await _start_outside(app, owner))
    mine = await _ended(app, await _start(app, owner, chat))
    outside = [await _token(app, first), await _token(app, second)]
    own = await _token(app, mine)
    assert all(t.outside for t in outside) and own.outside is False
    assert len({t.agent_id for t in (*outside, own)}) == 1  # one Delegate identity
    await _at_the_app_limit(app, owner, outside)
    assert not await _admitted(app, outside[0])
    assert await _admitted(app, own)
    # The other per-minute counts are kept apart the same way.
    now = datetime.now(UTC)
    async with app.state.sessionmaker() as db:
        db.add_all(
            [_event(owner, t.id, now, "0", agent_id=t.agent_id) for t in outside for _ in range(3)]
        )
        db.add_all(
            ToolEvent(
                owner_id=owner,
                agent_id=t.agent_id,
                token_id=t.id,
                tool=tool,
                status="ok",
                cost_usd=Decimal(0),
                latency_ms=1,
            )
            for t in outside
            for tool in ("web_search", "knowledge_search")
        )
        await db.commit()
        agent = own.agent_id
        assert await requests_last_minute(db, agent, now, outside=True) == 6
        assert await requests_last_minute(db, agent, now) == 0
        assert await tool_calls_last_minute(db, outside[0], now) == 2
        assert await tool_calls_last_minute(db, own, now) == 0
        assert await knowledge_calls_last_minute(db, owner, agent, outside=True) == 2
        assert await knowledge_calls_last_minute(db, owner, agent) == 0


async def test_an_employees_outside_tasks_at_the_app_limit_dont_block_its_routine(running):
    app = running
    Script(app, [FINAL])
    owner, _chat = await _owner(app)
    employee = await _employee(app, owner)
    agent = employee.project_id
    async with app.state.sessionmaker() as db:
        threads = [AssistantThread(owner_id=owner, agent_id=agent, outside=True) for _ in "ab"]
        db.add_all(threads)
        await db.commit()
        outside_threads = [t.id for t in threads]
        routine_thread = await db.scalar(
            select(AssistantThread.id).where(
                AssistantThread.agent_id == agent, AssistantThread.routine_id.is_not(None)
            )
        )
    assert routine_thread is not None

    async def run(thread: str, outside: bool) -> ModelToken:
        job_id = await _start(
            app, owner, thread, kind=employee_spec.KIND, agent_id=agent, outside=outside
        )
        return await _token(app, await _ended(app, job_id))

    outside = [await run(t, True) for t in outside_threads]
    routine = await run(routine_thread, False)
    assert all(t.purpose == "employee" and t.outside for t in outside)
    assert routine.purpose == "employee" and routine.outside is False
    await _at_the_app_limit(app, owner, outside)
    assert not await _admitted(app, outside[1])
    assert await _admitted(app, routine)
