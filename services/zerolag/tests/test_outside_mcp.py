"""Outside access, plan 2: an AI employee's MCP surface at `/employees/<slug>/mcp`.

The real app, an MCP client over an httpx ASGI transport (as the task template's tests), and
the session manager run by the test (the `client` fixture doesn't run the app's lifespan).
"""

# ruff: noqa: F401, F811

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
import pytest
import pytest_asyncio
from conftest import TEST_DB_URL, side_db
from cryptography.fernet import Fernet
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import Script
from test_memory_jobs import FINAL
from test_outside_routes import (
    BAD_KEY,
    FAST,
    NO_TASK,
    TOO_FAST,
    _assert_public_headers,
    _auth,
    _base,
    _new_key,
    _until,
    outside_employee_key,
    settings_low_limits,
)

from zerolag.assistant import runtime as jobs
from zerolag.config import Settings
from zerolag.outside.intake import BAD_INPUT

TOOLS = ["start_task", "get_task", "cancel_task"]
DBOS_DB = side_db("zerolag_dbos_test_outside_mcp")
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")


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
def settings(settings: Settings, tmp_path) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "dbos_database_url": DBOS_URL.render_as_string(hide_password=False),
            "knowledge_dir": tmp_path / "k",
        }
    )


@pytest_asyncio.fixture
async def running_app(app) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


@pytest_asyncio.fixture
async def mcp_running(app) -> AsyncIterator:
    """The MCP session manager, as the app's lifespan runs it: in a task of its own, since a
    fixture's setup and teardown may run in different tasks (anyio's scopes forbid that)."""
    started, stop = asyncio.Event(), asyncio.Event()

    async def run() -> None:
        async with app.state.outside_mcp.session_manager.run():
            started.set()
            await stop.wait()

    runner = asyncio.create_task(run())
    await started.wait()
    yield app
    stop.set()
    await runner


@asynccontextmanager
async def mcp_session(app, employee, plaintext: str):
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test", headers=_auth(plaintext)
    )
    url = f"http://test{_base(employee)}/mcp"
    async with http, Client(streamable_http_client(url, http_client=http)) as c:
        yield c


@pytest_asyncio.fixture
async def two_keys_one_employee(app, outside_employee_key):
    """(employee, (key, plaintext), (another key, its plaintext))."""
    employee, key, plaintext = outside_employee_key
    other, other_plain = await _new_key(app, employee, "Make")
    return employee, (key, plaintext), (other, other_plain)


async def test_list_tools_shows_the_three_tools(mcp_running, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    async with mcp_session(mcp_running, employee, plaintext) as mcp:
        tools = (await mcp.list_tools()).tools
    assert [t.name for t in tools] == TOOLS
    start = next(t for t in tools if t.name == "start_task")
    assert set(start.input_schema["properties"]) == {"input", "data"}
    assert start.input_schema["required"] == ["input"]


async def test_start_then_get_a_task_over_mcp(
    client, running_app, mcp_running, outside_employee_key
):
    app = running_app
    employee, _key, plaintext = outside_employee_key
    Script(app, [FINAL])
    async with mcp_session(app, employee, plaintext) as mcp:
        started = await mcp.call_tool(
            "start_task", {"input": "Sort the new leads.", "data": {"n": 1}}
        )
        assert not started.is_error, started.content
        task_id = started.structured_content["task_id"]
        assert task_id.startswith("etk_")
        assert started.structured_content["status"] in ("queued", "running", "succeeded")
        url = f"{_base(employee)}/v1/tasks/{task_id}"
        done = await _until(client, url, _auth(plaintext), "succeeded")
        got = await mcp.call_tool("get_task", {"task_id": task_id})
        assert not got.is_error
        assert got.structured_content == done  # the REST view, the same task
        assert got.structured_content["result"] == {"text": "Done.", "data": None}
        again = await mcp.call_tool("cancel_task", {"task_id": task_id})
        assert again.structured_content["status"] == "succeeded"  # ended: nothing changes


async def test_cancel_a_queued_task_over_mcp(mcp_running, outside_employee_key):
    """The job runtime isn't running: the task stays queued, so cancelling ends it."""
    employee, _key, plaintext = outside_employee_key
    async with mcp_session(mcp_running, employee, plaintext) as mcp:
        started = await mcp.call_tool("start_task", {"input": "Sort the new leads."})
        task_id = started.structured_content["task_id"]
        assert started.structured_content["status"] == "queued"
        cancelled = await mcp.call_tool("cancel_task", {"task_id": task_id})
    assert not cancelled.is_error
    assert cancelled.structured_content["id"] == task_id
    assert cancelled.structured_content["status"] == "cancelled"


async def test_another_keys_task_is_a_tool_error_not_found(
    client, mcp_running, two_keys_one_employee
):
    employee, (_key, plaintext), (_other, other_plain) = two_keys_one_employee
    async with mcp_session(mcp_running, employee, plaintext) as mcp:
        mine = (await mcp.call_tool("start_task", {"input": "Mine."})).structured_content
    async with mcp_session(mcp_running, employee, other_plain) as mcp:
        theirs = (await mcp.call_tool("start_task", {"input": "Theirs."})).structured_content
        for tool in ("get_task", "cancel_task"):
            r = await mcp.call_tool(tool, {"task_id": mine["task_id"]})
            assert r.is_error and r.content[0].text.endswith(": " + NO_TASK), tool
        own = await mcp.call_tool("get_task", {"task_id": theirs["task_id"]})
        assert not own.is_error and own.structured_content["id"] == theirs["task_id"]
    # Each key saw only its own: the tool ran as the key that called it.
    listed = (await client.get(f"{_base(employee)}/v1/tasks", headers=_auth(plaintext))).json()
    assert [t["id"] for t in listed["tasks"]] == [mine["task_id"]]
    r = await client.get(f"{_base(employee)}/v1/tasks", headers=_auth(other_plain))
    assert [t["id"] for t in r.json()["tasks"]] == [theirs["task_id"]]
    assert (
        await client.get(
            f"{_base(employee)}/v1/tasks/{mine['task_id']}", headers=_auth(other_plain)
        )
    ).status_code == 404


async def test_bad_input_is_a_tool_error_with_rests_sentence(mcp_running, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    async with mcp_session(mcp_running, employee, plaintext) as mcp:
        for args in ({"input": "  "}, {"input": "x" * 8001}):
            r = await mcp.call_tool("start_task", args)
            assert r.is_error and r.content[0].text.endswith(": " + BAD_INPUT), args


async def test_an_unexpected_failure_is_a_plain_tool_error(
    mcp_running, outside_employee_key, monkeypatch, caplog
):
    from zerolag.outside import intake

    async def broken(*_args, **_kw):
        raise RuntimeError("secret detail zle_abc")

    monkeypatch.setattr(intake, "own_task", broken)
    employee, _key, plaintext = outside_employee_key
    async with mcp_session(mcp_running, employee, plaintext) as mcp:
        r = await mcp.call_tool("get_task", {"task_id": "etk_x"})
    assert r.is_error and r.content[0].text.endswith(": Something went wrong. Try again.")
    assert "RuntimeError" in caplog.text and "secret detail" not in caplog.text


async def test_mcp_tasks_obey_the_hourly_limit_with_rest(
    app, client, mcp_running, settings_low_limits, outside_employee_key
):
    # Only the hourly limit is low here: an MCP session makes several requests.
    app.state.settings = app.state.settings.model_copy(update={"outside_requests_per_minute": 60})
    employee, _key, plaintext = outside_employee_key
    r = await client.post(
        f"{_base(employee)}/v1/tasks", json={"input": "One over REST."}, headers=_auth(plaintext)
    )
    assert r.status_code == 202
    async with mcp_session(app, employee, plaintext) as mcp:
        ok = await mcp.call_tool("start_task", {"input": "One over MCP."})
        assert not ok.is_error
        refused = await mcp.call_tool("start_task", {"input": "One too many."})
    assert refused.is_error and refused.content[0].text.endswith(": " + TOO_FAST)
    r = await client.post(
        f"{_base(employee)}/v1/tasks", json={"input": "And REST."}, headers=_auth(plaintext)
    )
    assert (r.status_code, r.json()) == (429, {"detail": TOO_FAST})


async def test_no_key_never_reaches_the_tool_list(client, mcp_running, outside_employee_key):
    employee, _key, _plaintext = outside_employee_key
    url = f"{_base(employee)}/mcp"
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    accept = {"Accept": "application/json, text/event-stream"}
    for bearer in (None, "Bearer zle_wrong"):
        headers = accept | ({"Authorization": bearer} if bearer else {})
        r = await client.post(url, json=body, headers=headers)
        assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY})
        assert "start_task" not in r.text
        _assert_public_headers(r)


async def test_the_bare_path_answers_without_a_redirect(client, mcp_running, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
    headers = _auth(plaintext) | {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }
    r = await client.post(f"{_base(employee)}/mcp", json=body, headers=headers)
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    r = await client.post(f"{_base(employee)}/mcp/", json=body, headers=headers)
    assert r.status_code == 404  # REST's catch-all, never the MCP server


async def test_any_method_meets_the_guard_then_the_transport(
    client, mcp_running, outside_employee_key
):
    employee, _key, plaintext = outside_employee_key
    url = f"{_base(employee)}/mcp"
    r = await client.put(url, json={})
    assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY})
    _assert_public_headers(r)
    r = await client.put(url, json={}, headers=_auth(plaintext))
    assert r.status_code == 405  # the transport's own answer, past the guard
    _assert_public_headers(r)


async def test_the_lifespan_runs_the_session_manager(app, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    async with app.router.lifespan_context(app), mcp_session(app, employee, plaintext) as mcp:
        tools = (await mcp.list_tools()).tools
    assert [t.name for t in tools] == TOOLS
