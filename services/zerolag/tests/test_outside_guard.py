"""Outside access, plan 2: the key guard in front of an employee's MCP and A2A surfaces.

The guard is routed around a tiny echo app on a bare Starlette app that shares the real app's
state (database, settings, rate-limit memory), so REST and the guard count against one limit.
"""

# ruff: noqa: F401, F811

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import update
from starlette.applications import Starlette
from starlette.routing import Route
from test_employees import _employee
from test_memory_jobs import _owner
from test_outside_routes import (
    BAD_KEY,
    NOT_FOUND,
    TOO_FAST,
    _assert_public_headers,
    _auth,
    _base,
    _new_key,
    outside_employee_key,
    settings,
    settings_low_limits,
)

from zerolag.employees.models import Employee
from zerolag.outside import keys
from zerolag.outside import routes as outside_routes
from zerolag.outside.guard import CALLER, KeyGuard, caller, caller_from_scope

TOO_LARGE = "The request body is larger than 1 MB."
SLOW_BODY = "The request body took too long to arrive."
PAUSED = "This AI employee is paused."


class Echo:
    """Answers with the caller's key id (or none) and the body it received, then records the
    call. Every `http.request` message is kept so the replay can be checked."""

    def __init__(self, stream: bool = False) -> None:
        self.calls = 0
        self.messages: list[dict] = []
        self.stream = stream

    async def __call__(self, scope, receive, send) -> None:
        self.calls += 1
        body = b""
        while True:
            message = await receive()
            self.messages.append(message)
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        try:
            key_id = caller().key.id
        except LookupError:
            key_id = None
        out = json.dumps(
            {
                "key_id": key_id,
                "size": len(body),
                "sha": hashlib.sha256(body).hexdigest(),
                "slug": scope["path_params"].get("slug"),
            }
        ).encode()
        headers = [(b"content-type", b"application/json"), (b"cache-control", b"public")]
        if self.stream:
            headers = [(b"content-type", b"text/event-stream")]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        if self.stream:
            await send({"type": "http.response.body", "body": b"data: 1\n\n", "more_body": True})
            await send({"type": "http.response.body", "body": b"data: " + out + b"\n\n"})
        else:
            await send({"type": "http.response.body", "body": out})


@pytest.fixture
def echo() -> Echo:
    return Echo()


@pytest.fixture
def card_echo() -> Echo:
    return Echo()


@pytest.fixture
def stream_echo() -> Echo:
    return Echo(stream=True)


@pytest_asyncio.fixture
async def guarded(app, echo, card_echo, stream_echo) -> AsyncIterator[httpx.AsyncClient]:
    """A client for a bare Starlette app with the real app's state, the guard at
    `/employees/{slug}/echo` (keyed), `/stream` (keyed, streamed answer) and `/card` (no key)."""
    inner = Starlette(
        routes=[
            Route("/employees/{slug}/echo", KeyGuard(echo)),
            Route("/employees/{slug}/stream", KeyGuard(stream_echo)),
            Route("/employees/{slug}/card", KeyGuard(card_echo, require_key=False)),
        ]
    )
    inner.state = app.state
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=inner), base_url="http://test"
    ) as c:
        yield c


@pytest_asyncio.fixture
async def outside_employee(outside_employee_key) -> Employee:
    return outside_employee_key[0]


@pytest_asyncio.fixture
async def two_outside_employees(app, outside_employee_key):
    """((employee, key, plaintext), (another employee, its key, plaintext))."""
    owner = outside_employee_key[0].owner_id
    other = await _employee(app, owner)
    async with app.state.sessionmaker() as db:
        await keys.enable(db, owner, other.project_id, app.state.settings)
        await db.commit()
        other = await keys.owned_employee(db, owner, other.project_id)
    key, plaintext = await _new_key(app, other)
    return outside_employee_key, (other, key, plaintext)


async def test_no_key_is_401_with_detail_and_challenge(guarded, echo, outside_employee):
    url = f"{_base(outside_employee)}/echo"
    for headers in ({}, {"Authorization": "Bearer zle_wrong"}, {"Authorization": "Basic x"}):
        r = await guarded.post(url, content=b"{}", headers=headers)
        assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY})
        assert r.headers["www-authenticate"] == "Bearer"
        _assert_public_headers(r)
    for slug in ("nobody", "Bad_Slug"):
        r = await guarded.post(f"/employees/{slug}/echo", content=b"{}")
        assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND})
        _assert_public_headers(r)
    assert echo.calls == 0


async def test_another_employees_key_is_401(guarded, echo, two_outside_employees):
    (first, _k, _p), (_other, _ok, other_plain) = two_outside_employees
    r = await guarded.post(f"{_base(first)}/echo", content=b"{}", headers=_auth(other_plain))
    assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY})
    assert r.headers["www-authenticate"] == "Bearer"
    assert echo.calls == 0


async def test_a_paused_employee_is_409(app, guarded, echo, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    async with app.state.sessionmaker() as db:
        await db.execute(update(Employee).where(Employee.id == employee.id).values(status="paused"))
        await db.commit()
    r = await guarded.post(f"{_base(employee)}/echo", content=b"{}", headers=_auth(plaintext))
    assert (r.status_code, r.json()) == (409, {"detail": PAUSED})
    _assert_public_headers(r)
    assert echo.calls == 0


async def test_a_body_over_1mb_is_413_before_the_inner_app_runs(
    guarded, echo, outside_employee_key
):
    employee, _key, plaintext = outside_employee_key
    url = f"{_base(employee)}/echo"
    big = b"x" * (2 * 1024 * 1024)
    r = await guarded.post(url, content=big, headers=_auth(plaintext))
    assert (r.status_code, r.json()) == (413, {"detail": TOO_LARGE})
    _assert_public_headers(r)

    async def chunks():  # no Content-Length: counted as it arrives
        for _ in range(3):
            yield b"x" * (512 * 1024)

    r = await guarded.post(url, content=chunks(), headers=_auth(plaintext))
    assert (r.status_code, r.json()) == (413, {"detail": TOO_LARGE})
    # Without a key the body is never read: 401, not 413.
    r = await guarded.post(url, content=big)
    assert r.status_code == 401
    assert echo.calls == 0


async def test_the_minute_limit_is_shared_with_rest(
    client, guarded, echo, settings_low_limits, outside_employee_key
):
    employee, _key, plaintext = outside_employee_key
    h = _auth(plaintext)
    assert (await client.get(f"{_base(employee)}/v1/tasks", headers=h)).status_code == 200
    for _ in range(2):
        r = await guarded.post(f"{_base(employee)}/echo", content=b"{}", headers=h)
        assert r.status_code == 200
    r = await guarded.post(f"{_base(employee)}/echo", content=b"{}", headers=h)
    assert (r.status_code, r.json()) == (429, {"detail": TOO_FAST})
    assert r.headers["retry-after"] == "60"
    _assert_public_headers(r)
    r = await client.get(f"{_base(employee)}/v1/tasks", headers=h)
    assert r.status_code == 429
    assert echo.calls == 2


async def test_the_inner_app_sees_the_caller_and_the_whole_body(
    guarded, echo, stream_echo, outside_employee_key
):
    employee, key, plaintext = outside_employee_key
    h = _auth(plaintext)
    body = b'{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}' * 1000

    async def chunks():
        for i in range(0, len(body), 4096):
            yield body[i : i + 4096]

    r = await guarded.post(f"{_base(employee)}/echo", content=chunks(), headers=h)
    assert r.status_code == 200, r.text
    _assert_public_headers(r)  # the inner app's own cache-control is replaced
    assert r.headers.get_list("cache-control") == ["private, no-store"]
    assert r.json() == {
        "key_id": key.id,
        "size": len(body),
        "sha": hashlib.sha256(body).hexdigest(),
        "slug": employee.slug,
    }
    # Replayed exactly once, as one message with nothing more to come.
    requests = [m for m in echo.messages if m["type"] == "http.request"]
    assert len(requests) == 1 and requests[0]["more_body"] is False
    with pytest.raises(LookupError):
        caller()  # set only for the inner call

    # A streamed answer passes through with the headers added.
    r = await guarded.post(f"{_base(employee)}/stream", content=b"{}", headers=h)
    assert r.status_code == 200
    _assert_public_headers(r)
    assert r.text.startswith("data: 1\n\n") and key.id in r.text


async def test_card_mode_needs_no_key_but_outside_access_on(
    app, guarded, card_echo, outside_employee
):
    url = f"{_base(outside_employee)}/card"
    r = await guarded.get(url)
    assert r.status_code == 200
    _assert_public_headers(r)
    assert r.json()["key_id"] is None and r.json()["size"] == 0
    r = await guarded.post(url, content=b"{}")
    assert r.status_code == 405
    assert r.headers["allow"] == "GET, HEAD"
    _assert_public_headers(r)
    for slug in ("nobody", "Bad_Slug"):
        r = await guarded.get(f"/employees/{slug}/card")
        assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND})
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(Employee).where(Employee.id == outside_employee.id).values(outside_enabled=False)
        )
        await db.commit()
    r = await guarded.get(url)
    assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND})
    _assert_public_headers(r)
    assert card_echo.calls == 1
    # HEAD is let through to the card like GET (access is off now, so it is a 404)
    r = await guarded.head(url)
    assert r.status_code == 404
    assert app.state.outside_hits == {}  # no rate limit in card mode


def _scope(app, slug: str) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "server": ("test", 80),
        "path": f"/employees/{slug}/echo",
        "raw_path": f"/employees/{slug}/echo".encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "app": app,
    }


async def test_the_replay_hands_on_a_disconnect_and_parses_the_slug_from_the_path(
    app, outside_employee_key
):
    employee, key, plaintext = outside_employee_key
    seen: list[dict] = []

    async def inner(scope, receive, send) -> None:
        seen.append({"caller": caller().key.id})
        seen.append({"from_scope": caller_from_scope(scope).key.id})
        seen.append(await receive())
        seen.append(await receive())
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    incoming = [
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.request", "body": b"cd", "more_body": False},
        {"type": "http.disconnect"},
    ]

    async def receive() -> dict:
        return incoming.pop(0)

    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    scope = _scope(app, employee.slug)  # no path_params: the slug comes from the path
    scope["headers"] = [(b"authorization", f"Bearer {plaintext}".encode())]
    await KeyGuard(inner)(scope, receive, send)
    assert seen == [
        {"caller": key.id},
        {"from_scope": key.id},
        {"type": "http.request", "body": b"abcd", "more_body": False},
        {"type": "http.disconnect"},
    ]
    assert sent[0]["status"] == 204
    names = [name for name, _ in sent[0]["headers"]]
    assert b"cache-control" in names and b"x-content-type-options" in names
    assert CALLER.get(None) is None


async def test_a_slow_body_is_refused_with_rests_status(app, outside_employee_key, monkeypatch):
    monkeypatch.setattr(outside_routes, "BODY_TIMEOUT_S", 0.1)
    employee, _key, plaintext = outside_employee_key
    calls = []

    async def inner(scope, receive, send) -> None:
        calls.append(1)

    async def receive() -> dict:
        await asyncio.sleep(5)
        return {"type": "http.disconnect"}

    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    scope = _scope(app, employee.slug)
    scope["headers"] = [(b"authorization", f"Bearer {plaintext}".encode())]
    await KeyGuard(inner)(scope, receive, send)
    assert sent[0]["status"] == 408
    assert json.loads(sent[1]["body"]) == {"detail": SLOW_BODY}
    assert calls == []


async def test_caller_from_scope_creates_the_state_and_keeps_what_is_there(
    app, outside_employee_key
):
    employee, key, plaintext = outside_employee_key
    found = []

    async def inner(scope, receive, send) -> None:
        found.append(caller_from_scope(scope))
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        pass

    for state in (None, {"lifespan": "kept"}):
        scope = _scope(app, employee.slug)
        scope["headers"] = [(b"authorization", f"Bearer {plaintext}".encode())]
        if state is not None:
            scope["state"] = state
        await KeyGuard(inner)(scope, receive, send)
        assert found[-1].key.id == key.id and found[-1].slug == employee.slug
        assert scope["state"]["outside_caller"] is found[-1]
        if state is not None:
            assert scope["state"]["lifespan"] == "kept"
    with pytest.raises(LookupError):
        caller_from_scope({"type": "http"})
    with pytest.raises(LookupError):
        caller_from_scope({"type": "http", "state": {}})


async def test_the_guard_is_default_deny_for_other_scope_types():
    reached: list[str] = []

    async def inner(scope, receive, send) -> None:
        reached.append(scope["type"])

    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    async def receive() -> dict:
        return {"type": "websocket.connect"}

    guard = KeyGuard(inner)
    await guard({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)
    assert reached == ["lifespan"]  # passed through
    await guard({"type": "websocket", "path": "/employees/x/mcp", "headers": []}, receive, send)
    assert reached == ["lifespan"] and sent == [{"type": "websocket.close", "code": 1008}]
    with pytest.raises(RuntimeError):
        await guard({"type": "something-else"}, receive, send)
    assert reached == ["lifespan"]
