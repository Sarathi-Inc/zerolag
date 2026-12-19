"""Build from your own AI tool, plan 4, Task 1: the employee-task and Delegate calls of `/mcp`
on `/v1` too, each the same function on both surfaces: `GET /v1/employees`, `POST
/v1/employees/{employee}/tasks`, `GET /v1/tasks/{id}`, `POST /v1/tasks/{id}/cancel`, `POST
/v1/delegate` and `POST /v1/tasks/{id}/reply`."""

# ruff: noqa: F401, F811

from test_account_mcp import (
    ASK,
    _events,
    _named,
    _set,
    _token,
    _turn_on,
    _until_view,
    running,
    session,
)
from test_assistant_brain import Script
from test_employees import _employee
from test_memory_jobs import FINAL, _owner
from test_outside_routes import NO_TASK, _auth
from test_outside_tasks import _task, _until, gate, running_app, settings
from test_personal_tokens import _make as _make_token

from zerolag.outside.intake import BAD_DATA, BAD_INPUT, UNKNOWN_FIELD
from zerolag.outside.models import EmployeeTask, PersonalToken
from zerolag.outside.tasks import BAD_REPLY
from zerolag.public_api import core, routes_use

NOT_FOUND = "That AI employee wasn't found."
TWO_NAMED = "Two AI employees have that name. Use its slug."
USE_OR_DELEGATE = "This token needs the use or delegate permission for that."
CALLS = {
    ("GET", "/v1/employees"): core.Call("list_employees", "use"),
    ("POST", "/v1/employees/{employee}/tasks"): core.Call("ask_employee", "use"),
    ("GET", "/v1/tasks/{task_id}"): core.Call("get_task", ("use", "delegate")),
    ("POST", "/v1/tasks/{task_id}/cancel"): core.Call("cancel_task", ("use", "delegate")),
    ("POST", "/v1/delegate"): core.Call("ask_delegate", "delegate"),
    ("POST", "/v1/tasks/{task_id}/reply"): core.Call("reply", "delegate"),
}


def _needs(permission: str) -> dict:
    return {"detail": f"This token needs the {permission} permission for that."}


async def _poll(client, plain: str, task_id: str, *statuses: str) -> dict:
    import asyncio

    loop = asyncio.get_running_loop()
    end = loop.time() + 15.0
    while True:
        r = await client.get(f"/v1/tasks/{task_id}", headers=_auth(plain))
        assert r.status_code == 200, r.text
        if r.json()["status"] in statuses:
            return r.json()
        assert loop.time() < end, r.json()["status"]
        await asyncio.sleep(0.05)


def test_the_calls_are_declared_with_the_mcp_tools_permissions():
    from zerolag.outside import account_mcp

    for key, declared in CALLS.items():
        found = core.CALLS[key]
        assert (found.name, found.permission) == (declared.name, declared.permission), key
        assert account_mcp.TOOL_PERMISSIONS[declared.name] == declared.permission, key


async def test_list_employees_matches_mcp(running, client):
    app = running
    owner, _ = await _owner(app)
    sales = await _turn_on(app, await _employee(app, owner, _named("Sales helper")))
    books = await _employee(app, owner, _named("Bookkeeper", "Keep the books tidy"))
    await _employee(app, owner, _named("Out of reach"))
    stranger, _ = await _owner(app, "someone@example.com")
    await _employee(app, stranger, _named("Not yours"))
    token, plain = await _token(app, owner, ids=[sales.id, books.id])
    r = await client.get("/v1/employees", headers=_auth(plain))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "employees": [
            {
                "name": "Sales helper",
                "slug": sales.slug,
                "role": "Keep the inbox short",
                "status": "active",
            },
            {"name": "Bookkeeper", "slug": None, "role": "Keep the books tidy", "status": "active"},
        ]
    }
    async with session(app, plain) as mcp:
        got = await mcp.call_tool("list_employees", {})
    assert got.structured_content["result"] == r.json()["employees"]
    events = [(e.call, e.outcome, e.status) for e in await _events(app, token.id)]
    assert events[0] == ("list_employees", "done", 200)


async def test_ask_employee_then_get_and_cancel_on_v1(running, client):
    app = running
    owner, _ = await _owner(app)
    sales = await _turn_on(app, await _employee(app, owner, _named("Sales helper")))
    books = await _employee(app, owner, _named("Bookkeeper"))
    token, plain = await _token(app, owner)
    Script(app, [FINAL])
    h = _auth(plain)
    body = {"input": "Sort the leads.", "data": {"n": 1}}
    by_slug = await client.post(f"/v1/employees/{sales.slug}/tasks", json=body, headers=h)
    assert by_slug.status_code == 202, by_slug.text
    by_name = await client.post(
        "/v1/employees/%20bookKEEPER%20/tasks", json={"input": "Tidy the books."}, headers=h
    )
    assert by_name.status_code == 202, by_name.text
    for started, employee in ((by_slug, sales), (by_name, books)):
        assert set(started.json()) == {"task_id", "status"}
        task_id = started.json()["task_id"]
        row = await _task(app, task_id)
        assert (row.employee_id, row.token_id) == (employee.id, token.id)
        done = await _poll(client, plain, task_id, "succeeded")
        assert done["result"] == {"text": "Done.", "data": None}
        assert "approval" in done
        again = await client.post(f"/v1/tasks/{task_id}/cancel", headers=h)
        assert again.status_code == 200 and again.json()["status"] == "succeeded"
    events = [(e.call, e.outcome, e.status, e.project_id) for e in await _events(app, token.id)]
    assert ("ask_employee", "done", 202, sales.project_id) in events
    assert ("ask_employee", "done", 202, books.project_id) in events
    assert any(e[:2] == ("get_task", "done") for e in events)
    assert any(e[:2] == ("cancel_task", "done") for e in events)
    # Two employees with one name: the slug tells them apart.
    await _employee(app, owner, _named("Sales Helper"))
    r = await client.post("/v1/employees/sales%20helper/tasks", json={"input": "Hi."}, headers=h)
    assert (r.status_code, r.json()) == (409, {"detail": TWO_NAMED})
    # A body the MCP tool couldn't send is refused.
    for body, status, sentence in (
        ({"input": "Hi.", "limits": {"max_steps": 1}}, 400, UNKNOWN_FIELD),
        ({"input": ""}, 422, BAD_INPUT),
        ({"input": "Hi.", "data": [1]}, 422, BAD_DATA),
        (["Hi."], 422, routes_use.BAD_TASK),
    ):
        r = await client.post(f"/v1/employees/{sales.slug}/tasks", json=body, headers=h)
        assert (r.status_code, r.json()) == (status, {"detail": sentence}), body


async def test_an_employee_out_of_reach_is_not_found(running, client):
    app = running
    owner, _ = await _owner(app)
    mine = await _employee(app, owner, _named("Sales helper"))
    other = await _turn_on(app, await _employee(app, owner, _named("Bookkeeper")))
    stranger, _ = await _owner(app, "someone@example.com")
    theirs = await _turn_on(app, await _employee(app, stranger, _named("Recruiter")))
    token, plain = await _token(app, owner, ids=[mine.id])
    for wanted in ("Bookkeeper", other.slug, "Recruiter", theirs.slug, "Nobody"):
        r = await client.post(
            f"/v1/employees/{wanted}/tasks", json={"input": "Hi."}, headers=_auth(plain)
        )
        assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND}), wanted
    listed = (await client.get("/v1/employees", headers=_auth(plain))).json()["employees"]
    assert [e["name"] for e in listed] == ["Sales helper"]
    events = [(e.call, e.outcome, e.status) for e in await _events(app, token.id)]
    assert events[0] == ("ask_employee", "refused", 404)


async def test_a_task_started_on_one_surface_is_read_on_the_other(running, client):
    app = running
    owner, _ = await _owner(app)
    await _employee(app, owner, _named("Sales helper"))
    _token_row, plain = await _token(app, owner)
    Script(app, [FINAL], [FINAL])
    on_v1 = await client.post(
        "/v1/employees/Sales%20helper/tasks", json={"input": "Sort."}, headers=_auth(plain)
    )
    assert on_v1.status_code == 202, on_v1.text
    async with session(app, plain) as mcp:
        on_mcp = await mcp.call_tool("ask_employee", {"employee": "Sales helper", "input": "Go."})
        assert not on_mcp.is_error, on_mcp.content
        mcp_done = await _until_view(mcp, on_v1.json()["task_id"], "succeeded")
        v1_task = on_mcp.structured_content["task_id"]
        v1_done = await _poll(client, plain, v1_task, "succeeded")
        assert v1_done == await _until_view(mcp, v1_task, "succeeded")
    r = await client.get(f"/v1/tasks/{on_v1.json()['task_id']}", headers=_auth(plain))
    assert r.json() == mcp_done


async def test_another_tokens_task_is_not_found(running, client):
    app = running
    owner, _ = await _owner(app)
    await _employee(app, owner, _named("Sales helper"))
    _row, plain = await _token(app, owner, delegate=True)
    opened = gate(app, [FINAL])
    started = await client.post(
        "/v1/employees/Sales%20helper/tasks", json={"input": "Sort."}, headers=_auth(plain)
    )
    task_id = started.json()["task_id"]
    _other, other_plain = await _token(app, owner, name="Cursor", delegate=True)
    for method, path, body in (
        ("GET", f"/v1/tasks/{task_id}", None),
        ("POST", f"/v1/tasks/{task_id}/cancel", None),
        ("POST", f"/v1/tasks/{task_id}/reply", {"answer": "March."}),
    ):
        r = await client.request(method, path, json=body, headers=_auth(other_plain))
        assert (r.status_code, r.json()) == (404, {"detail": NO_TASK}), path
    assert (await _task(app, task_id)).status != "cancelled"
    opened.set()
    await _until(app, task_id, "succeeded")


async def test_ask_delegate_then_reply_on_v1(running, client):
    app = running
    owner, _ = await _owner(app)
    token, plain = await _token(app, owner, ids=[], delegate=True)
    Script(app, [ASK], [FINAL])
    h = _auth(plain)
    started = await client.post("/v1/delegate", json={"input": "Book the usual report."}, headers=h)
    assert started.status_code == 202, started.text
    asked_id = started.json()["task_id"]
    asked = await _poll(client, plain, asked_id, "succeeded")
    assert asked["question"] == "Which month should I use?" and asked["result"] is None
    row = await _task(app, asked_id)
    assert row.employee_id is None and row.token_id == token.id
    replied = await client.post(
        f"/v1/tasks/{asked_id}/reply", json={"answer": "March, please."}, headers=h
    )
    assert replied.status_code == 202, replied.text
    again_id = replied.json()["task_id"]
    assert again_id != asked_id
    done = await _poll(client, plain, again_id, "succeeded")
    assert done["result"] == {"text": "Done.", "data": None}
    r = await client.post(f"/v1/tasks/{asked_id}/reply", json={"answer": "April."}, headers=h)
    assert (r.status_code, r.json()) == (409, {"detail": "That task isn't waiting for a reply."})
    for body, status, sentence in (
        ({}, 422, BAD_REPLY),
        ({"answer": ""}, 422, BAD_REPLY),
        ({"answer": "x", "more": 1}, 400, UNKNOWN_FIELD),
        (["x"], 422, routes_use.BAD_REPLY),
    ):
        r = await client.post(f"/v1/tasks/{again_id}/reply", json=body, headers=h)
        assert (r.status_code, r.json()) == (status, {"detail": sentence}), body
    for body, status, sentence in (
        ({}, 422, BAD_INPUT),
        ({"input": "Hi.", "data": {}}, 400, UNKNOWN_FIELD),
        ("Hi.", 422, routes_use.BAD_DELEGATE),
    ):
        r = await client.post("/v1/delegate", json=body, headers=h)
        assert (r.status_code, r.json()) == (status, {"detail": sentence}), body
    events = [(e.call, e.outcome, e.status) for e in await _events(app, token.id)]
    assert events[0] == ("ask_delegate", "done", 202)
    assert ("reply", "done", 202) in events


async def test_each_call_needs_its_permission(running, client):
    app = running
    owner, _ = await _owner(app)
    reader, plain = await _make_token(app, owner, permissions=["read"])
    h = _auth(plain)
    for method, path, body, sentence in (
        ("GET", "/v1/employees", None, _needs("use")),
        ("POST", "/v1/employees/x/tasks", {"input": "Hi."}, _needs("use")),
        ("GET", "/v1/tasks/etk_x", None, {"detail": USE_OR_DELEGATE}),
        ("POST", "/v1/tasks/etk_x/cancel", None, {"detail": USE_OR_DELEGATE}),
        ("POST", "/v1/delegate", {"input": "Hi."}, _needs("delegate")),
        ("POST", "/v1/tasks/etk_x/reply", {"answer": "Hi."}, _needs("delegate")),
    ):
        r = await client.request(method, path, json=body, headers=h)
        assert (r.status_code, r.json()) == (403, sentence), path
    events = [(e.call, e.outcome, e.status) for e in await _events(app, reader.id)]
    assert events == [
        (name, "refused", 403)
        for name in (
            "list_employees",
            "ask_employee",
            "get_task",
            "cancel_task",
            "ask_delegate",
            "reply",
        )
    ]


async def test_without_use_an_employee_task_is_not_found(running, client):
    app = running
    owner, _ = await _owner(app)
    await _employee(app, owner, _named("Sales helper"))
    token, plain = await _token(app, owner, delegate=True)
    opened = gate(app, [FINAL])
    started = await client.post(
        "/v1/employees/Sales%20helper/tasks", json={"input": "Sort."}, headers=_auth(plain)
    )
    task_id = started.json()["task_id"]
    await _set(app, PersonalToken, token.id, permissions=["delegate"])
    for method, path in (("GET", f"/v1/tasks/{task_id}"), ("POST", f"/v1/tasks/{task_id}/cancel")):
        r = await client.request(method, path, headers=_auth(plain))
        assert (r.status_code, r.json()) == (404, {"detail": NO_TASK}), path
    assert (await _task(app, task_id)).status != "cancelled"
    opened.set()
    await _until(app, task_id, "succeeded")


async def _tasks(app, token_id: str) -> int:
    from sqlalchemy import func, select

    async with app.state.sessionmaker() as db:
        return await db.scalar(
            select(func.count()).select_from(EmployeeTask).where(EmployeeTask.token_id == token_id)
        )


async def _wait_for_reply(app, task_id: str) -> None:
    """An ended employee task left asking a question, as `_sync` stores one."""
    from zerolag.assistant import runtime as jobs

    question = jobs.seal({"text": "Which month should I use?"}, app.state.settings)
    await _set(app, EmployeeTask, task_id, question_json=question)


async def test_without_use_a_reply_to_an_employee_task_is_not_found(running, client):
    """`reply` needs only `delegate`: it must not reach an employee's task without `use`."""
    app = running
    owner, _ = await _owner(app)
    await _employee(app, owner, _named("Sales helper"))
    token, plain = await _token(app, owner, delegate=True)
    Script(app, [FINAL])
    started = await client.post(
        "/v1/employees/Sales%20helper/tasks", json={"input": "Sort."}, headers=_auth(plain)
    )
    task_id = started.json()["task_id"]
    await _poll(client, plain, task_id, "succeeded")
    await _wait_for_reply(app, task_id)
    await _set(app, PersonalToken, token.id, permissions=["delegate"])
    r = await client.post(
        f"/v1/tasks/{task_id}/reply", json={"answer": "March."}, headers=_auth(plain)
    )
    assert (r.status_code, r.json()) == (404, {"detail": NO_TASK})
    assert await _tasks(app, token.id) == 1  # no task for the employee was made
    events = [(e.call, e.outcome, e.status) for e in await _events(app, token.id)]
    assert events[-1] == ("reply", "refused", 404)
