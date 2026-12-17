"""Outside access plan 3, Task 5: Zerolag's own MCP server at `/mcp`, for the owner's AI tools
holding a personal token. The real app, an MCP client over an httpx ASGI transport, and the
session manager run by the test (as `test_outside_mcp.py`)."""

# ruff: noqa: F401, F811

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx2
import pytest
import pytest_asyncio
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import update
from test_assistant_brain import Script, use
from test_employees import _employee, _plan
from test_memory_jobs import FINAL, _owner
from test_outside_routes import BAD_KEY, NO_TASK, _assert_public_headers, _auth, _base
from test_outside_tasks import _task, _until, gate, running_app, settings

from zerolag.employees.models import Employee
from zerolag.outside import keys, tokens
from zerolag.outside.intake import TOO_FAST_TOKEN
from zerolag.outside.models import PersonalToken

BAD_TOKEN = "That token isn't valid."
NOT_FOUND = "That AI employee wasn't found."
NO_DELEGATE = "This token can't ask Delegate."
TWO_NAMED = "Two AI employees have that name. Use its slug."
EMPLOYEE_TOOLS = ["list_employees", "ask_employee", "get_task", "cancel_task"]
ALL_TOOLS = [*EMPLOYEE_TOOLS, "ask_delegate", "reply"]
ASK = use("ask_person", {"question": "Which month should I use?"})
RPC = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


@pytest_asyncio.fixture
async def running(running_app) -> AsyncIterator:
    """The job runtime and `/mcp`'s session manager, as the app's lifespan runs it: in a task
    of its own (a fixture's setup and teardown may run in different tasks)."""
    app = running_app
    started, stop = asyncio.Event(), asyncio.Event()

    async def run() -> None:
        async with app.state.account_mcp.session_manager.run():
            started.set()
            await stop.wait()

    runner = asyncio.create_task(run())
    ready = asyncio.create_task(started.wait())
    await asyncio.wait({runner, ready}, return_when=asyncio.FIRST_COMPLETED)
    if runner.done():  # it failed to start: its error, not a hang
        ready.cancel()
        runner.result()
    yield app
    stop.set()
    await runner


@asynccontextmanager
async def session(app, plaintext: str):
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test", headers=_auth(plaintext)
    )
    async with http, Client(streamable_http_client("http://test/mcp", http_client=http)) as c:
        yield c


async def _token(app, owner: str, *, ids=None, delegate=False, name="Claude Code"):
    """(token row, plaintext): all the owner's employees, or `ids`."""
    async with app.state.sessionmaker() as db:
        token, plaintext = await tokens.create(
            db,
            owner,
            name=name,
            permissions=["use", "delegate"] if delegate else ["use"],
            all_agents=ids is None,
            project_ids=[(await db.get(Employee, i)).project_id for i in (ids or [])],
            daily_cap_usd=Decimal("10.00"),
            confirm_risky=True,
            expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.commit()
    return token, plaintext


def _named(name: str, goal: str = "Keep the inbox short") -> dict:
    plan = _plan()
    return _plan(role={**plan["role"], "name": name, "goals": [goal]})


async def _turn_on(app, employee: Employee) -> Employee:
    async with app.state.sessionmaker() as db:
        await keys.enable(db, employee.owner_id, employee.project_id, app.state.settings)
        await db.commit()
        return await keys.owned_employee(db, employee.owner_id, employee.project_id)


async def _set(app, model, row_id: str, **values) -> None:
    async with app.state.sessionmaker() as db:
        await db.execute(update(model).where(model.id == row_id).values(**values))
        await db.commit()


def _error(result) -> str:
    assert result.is_error, result.content
    return result.content[0].text


async def _until_view(mcp, task_id: str, *statuses: str, timeout: float = 15.0) -> dict:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        got = await mcp.call_tool("get_task", {"task_id": task_id})
        assert not got.is_error, got.content
        if got.structured_content["status"] in statuses:
            return got.structured_content
        assert loop.time() < end, got.structured_content["status"]
        await asyncio.sleep(0.05)


async def test_list_employees_shows_only_the_tokens_scope(running):
    app = running
    owner, _ = await _owner(app)
    sales = await _turn_on(app, await _employee(app, owner, _named("Sales helper", "x" * 200)))
    books = await _employee(app, owner, _named("Bookkeeper", "Keep the books tidy"))
    await _employee(app, owner, _named("Out of reach"))
    stranger, _ = await _owner(app, "someone@example.com")
    await _employee(app, stranger, _named("Not yours"))
    await _set(app, Employee, books.id, status="paused")
    _token_row, plaintext = await _token(app, owner, ids=[sales.id, books.id])
    async with session(app, plaintext) as mcp:
        r = await mcp.call_tool("list_employees", {})
    assert not r.is_error, r.content
    assert r.structured_content["result"] == [
        {"name": "Sales helper", "slug": sales.slug, "role": "x" * 200, "status": "active"},
        {"name": "Bookkeeper", "slug": None, "role": "Keep the books tidy", "status": "paused"},
    ]
    _token_row, every = await _token(app, owner, name="All")
    async with session(app, every) as mcp:
        r = await mcp.call_tool("list_employees", {})
    names = [e["name"] for e in r.structured_content["result"]]
    assert names == ["Sales helper", "Bookkeeper", "Out of reach"]


async def test_one_bad_plan_does_not_break_list_employees(running):
    from sqlalchemy import update

    from zerolag.builder.models import PrdVersion

    app = running
    owner, _ = await _owner(app)
    good = await _employee(app, owner, _named("Good one"))
    bad = await _employee(app, owner, _named("Broken plan"))
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(PrdVersion)
            .where(PrdVersion.project_id == bad.project_id)
            .values(data={"employee": {"role": "not a role"}})
        )
        await db.commit()
    _row, plaintext = await _token(app, owner)
    async with session(app, plaintext) as mcp:
        r = await mcp.call_tool("list_employees", {})
    assert not r.is_error, r.content
    roles = {e["name"]: e["role"] for e in r.structured_content["result"]}
    assert roles == {"Good one": "Keep the inbox short", "Broken plan": ""}
    assert good.id


async def test_ask_employee_by_slug_or_name_then_get_task(running):
    app = running
    owner, _ = await _owner(app)
    sales = await _turn_on(app, await _employee(app, owner, _named("Sales helper")))
    books = await _employee(app, owner, _named("Bookkeeper"))  # outside access never on
    token, plaintext = await _token(app, owner)
    Script(app, [FINAL])
    async with session(app, plaintext) as mcp:
        by_slug = await mcp.call_tool(
            "ask_employee", {"employee": sales.slug, "input": "Sort the leads.", "data": {"n": 1}}
        )
        assert not by_slug.is_error, by_slug.content
        by_name = await mcp.call_tool(
            "ask_employee", {"employee": "  bookKEEPER ", "input": "Tidy the books."}
        )
        assert not by_name.is_error, by_name.content
        for started, employee in ((by_slug, sales), (by_name, books)):
            task_id = started.structured_content["task_id"]
            assert task_id.startswith("etk_")
            row = await _task(app, task_id)
            assert (row.employee_id, row.token_id, row.idempotency_key) == (
                employee.id,
                token.id,
                None,
            )
            done = await _until_view(mcp, task_id, "succeeded")
            assert done["result"] == {"text": "Done.", "data": None}
            assert done["question"] is None
            again = await mcp.call_tool("cancel_task", {"task_id": task_id})
            assert again.structured_content["status"] == "succeeded"  # ended: nothing changes
        # Two employees with one name: the slug tells them apart.
        await _employee(app, owner, _named("Sales Helper"))
        r = await mcp.call_tool("ask_employee", {"employee": "sales helper", "input": "Hi."})
        assert _error(r).endswith(": " + TWO_NAMED)
        r = await mcp.call_tool("ask_employee", {"employee": sales.slug, "input": "Hi."})
        assert not r.is_error, r.content
        # Another token's task isn't this one's.
        _other, other_plain = await _token(app, owner, name="Cursor")
    async with session(app, other_plain) as mcp:
        for tool in ("get_task", "cancel_task"):
            r = await mcp.call_tool(tool, {"task_id": by_slug.structured_content["task_id"]})
            assert _error(r).endswith(": " + NO_TASK), tool


async def test_an_employee_outside_the_scope_is_not_found(running):
    app = running
    owner, _ = await _owner(app)
    mine = await _employee(app, owner, _named("Sales helper"))
    other = await _turn_on(app, await _employee(app, owner, _named("Bookkeeper")))
    stranger, _ = await _owner(app, "someone@example.com")
    theirs = await _turn_on(app, await _employee(app, stranger, _named("Recruiter")))
    _token_row, plaintext = await _token(app, owner, ids=[mine.id])
    async with session(app, plaintext) as mcp:
        for wanted in ("Bookkeeper", other.slug, "Recruiter", theirs.slug, "Nobody", " "):
            r = await mcp.call_tool("ask_employee", {"employee": wanted, "input": "Hi."})
            assert _error(r).endswith(": " + NOT_FOUND), wanted
        listed = (await mcp.call_tool("list_employees", {})).structured_content["result"]
    assert [e["name"] for e in listed] == ["Sales helper"]


async def test_delegate_tools_only_with_the_switch(running):
    app = running
    owner, _ = await _owner(app)
    await _employee(app, owner)
    _without, plain = await _token(app, owner)
    async with session(app, plain) as mcp:
        assert [t.name for t in (await mcp.list_tools()).tools] == EMPLOYEE_TOOLS
        r = await mcp.call_tool("ask_delegate", {"input": "Plan my week."})
        assert _error(r).endswith(": " + NO_DELEGATE)
        r = await mcp.call_tool("reply", {"task_id": "etk_x", "answer": "March."})
        assert _error(r).endswith(": " + NO_DELEGATE)
    _with, plain = await _token(app, owner, delegate=True, name="Cursor")
    async with session(app, plain) as mcp:
        tools = (await mcp.list_tools()).tools
    assert [t.name for t in tools] == ALL_TOOLS
    ask = next(t for t in tools if t.name == "ask_employee")
    assert set(ask.input_schema["properties"]) == {"employee", "input", "data"}
    assert ask.input_schema["required"] == ["employee", "input"]


async def test_ask_delegate_then_reply_to_its_question(running):
    app = running
    owner, _ = await _owner(app)
    token, plaintext = await _token(app, owner, ids=[], delegate=True)
    Script(app, [ASK], [FINAL])
    async with session(app, plaintext) as mcp:
        started = await mcp.call_tool("ask_delegate", {"input": "Book the usual report."})
        assert not started.is_error, started.content
        asked_id = started.structured_content["task_id"]
        asked = await _until_view(mcp, asked_id, "succeeded")
        assert asked["question"] == "Which month should I use?" and asked["result"] is None
        row = await _task(app, asked_id)
        assert row.employee_id is None and row.token_id == token.id
        replied = await mcp.call_tool("reply", {"task_id": asked_id, "answer": "March, please."})
        assert not replied.is_error, replied.content
        again_id = replied.structured_content["task_id"]
        assert again_id != asked_id
        done = await _until_view(mcp, again_id, "succeeded")
        assert done["result"] == {"text": "Done.", "data": None} and done["question"] is None
        assert (await _task(app, again_id)).thread_id == row.thread_id
        r = await mcp.call_tool("reply", {"task_id": asked_id, "answer": "April."})
        assert _error(r).endswith(": That task isn't waiting for a reply.")


async def test_an_expired_token_is_401_and_its_task_carries_on(running, client):
    app = running
    owner, _ = await _owner(app)
    employee = await _employee(app, owner, _named("Sales helper"))
    token, plaintext = await _token(app, owner)
    opened = gate(app, [FINAL])
    async with session(app, plaintext) as mcp:
        started = await mcp.call_tool(
            "ask_employee", {"employee": "Sales helper", "input": "Sort the leads."}
        )
    task_id = started.structured_content["task_id"]
    await _until(app, task_id, "running")
    await _set(app, PersonalToken, token.id, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    r = await client.post("/mcp", json=LIST, headers=RPC | _auth(plaintext))
    assert (r.status_code, r.json()) == (401, {"detail": BAD_TOKEN})
    assert "list_employees" not in r.text
    _assert_public_headers(r)
    opened.set()
    done = await _until(app, task_id, "succeeded")
    assert done.employee_id == employee.id and done.thread_id is not None


async def test_keys_and_tokens_dont_open_each_others_surfaces(running, client):
    app = running
    owner, _ = await _owner(app)
    employee = await _turn_on(app, await _employee(app, owner))
    async with app.state.sessionmaker() as db:
        _key, key_plain = await keys.create_key(db, owner, employee.project_id, "Zapier")
        await db.commit()
    _token_row, token_plain = await _token(app, owner)
    for bearer in (None, key_plain, "zlp_wrong"):
        headers = RPC | (_auth(bearer) if bearer else {})
        r = await client.post("/mcp", json=LIST, headers=headers)
        assert (r.status_code, r.json()) == (401, {"detail": BAD_TOKEN}), bearer
        _assert_public_headers(r)
    for path in ("/mcp", "/v1/tasks"):
        r = await client.post(_base(employee) + path, json=LIST, headers=RPC | _auth(token_plain))
        assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY}), path
    # The token's own way in: the exact path, any method past the guard to the transport.
    r = await client.post("/mcp", json=LIST, headers=RPC | _auth(token_plain))
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    r = await client.put("/mcp", json={}, headers=_auth(token_plain))
    assert r.status_code == 405
    r = await client.post("/mcp/", json=LIST, headers=RPC | _auth(token_plain))
    assert r.status_code != 200  # never the MCP server


async def test_the_minute_limit_counts_by_token(running, client):
    app = running
    app.state.settings = app.state.settings.model_copy(update={"outside_requests_per_minute": 2})
    owner, _ = await _owner(app)
    _one, one = await _token(app, owner, ids=[], delegate=True)
    _two, two = await _token(app, owner, ids=[], delegate=True, name="Cursor")
    for _ in range(2):
        r = await client.post("/mcp", json=LIST, headers=RPC | _auth(one))
        assert r.status_code == 200
    r = await client.post("/mcp", json=LIST, headers=RPC | _auth(one))
    assert (r.status_code, r.json()) == (429, {"detail": TOO_FAST_TOKEN})
    assert int(r.headers["Retry-After"]) > 0
    r = await client.post("/mcp", json=LIST, headers=RPC | _auth(two))
    assert r.status_code == 200


async def test_the_lifespan_runs_the_session_manager(app):
    owner, _ = await _owner(app)
    _token_row, plaintext = await _token(app, owner)
    async with app.router.lifespan_context(app), session(app, plaintext) as mcp:
        tools = (await mcp.list_tools()).tools
    assert [t.name for t in tools] == EMPLOYEE_TOOLS
