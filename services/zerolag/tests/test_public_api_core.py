"""Build from your own AI tool, plan 1 task 4: the `/v1` skeleton. Every route is a declared
call (token, owner, minute limit, permission, audit); anything else is a 404 sentence."""

# ruff: noqa: F401

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select, update
from starlette.requests import Request
from test_account_mcp import LIST, RPC
from test_limits import _event
from test_memory_jobs import _owner
from test_outside_routes import _assert_public_headers, _auth
from test_outside_tasks import _outside
from test_personal_tokens import _make
from test_route_sweep import _walk, settings

from zerolag.accounts.models import User
from zerolag.builder.models import Project
from zerolag.outside import keys, permissions
from zerolag.outside.intake import TOO_FAST_TOKEN
from zerolag.outside.keys import OutsideRefused
from zerolag.outside.models import TokenEvent
from zerolag.proxy import tokens as model_tokens
from zerolag.public_api import core, views

BAD_TOKEN = "That token isn't valid."
NOT_OURS = "That isn't part of Zerolag's API."
NOT_FOUND_AGENT = "That agent wasn't found."
CATCH_ALL = "/v1/{path:path}"


def _v1_routes(app) -> list[tuple[str, str]]:
    out = []
    for route in _walk(app.routes):
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None) or set()
        if path.startswith("/v1/") and path != CATCH_ALL:
            out += [(m, path) for m in sorted(methods - {"HEAD", "OPTIONS"})]
    return out


async def _events(app, token_id: str) -> list[TokenEvent]:
    async with app.state.sessionmaker() as db:
        return list(
            await db.scalars(
                select(TokenEvent)
                .where(TokenEvent.token_id == token_id)
                .order_by(TokenEvent.created_at, TokenEvent.id)
            )
        )


async def _project(app, owner_id: str, title: str) -> str:
    async with app.state.sessionmaker() as db:
        project = Project(owner_id=owner_id, title=title, prompt="")
        db.add(project)
        await db.commit()
        return project.id


def test_every_v1_route_is_a_registered_call(app):
    routes = _v1_routes(app)
    assert ("GET", "/v1/me") in routes and ("GET", "/v1/capabilities") in routes
    for key in routes:
        assert key in core.CALLS, f"{key} is not declared through core.call"
        permission = core.CALLS[key].permission
        if isinstance(permission, tuple):  # any one of them will do
            assert permission and set(permission) <= set(permissions.PERMISSIONS), key
        else:
            assert permission in (*permissions.PERMISSIONS, "any"), key
    assert core.CALLS[("GET", "/v1/me")] == core.Call("whoami", "any")
    assert core.CALLS[("GET", "/v1/capabilities")].permission == "any"


async def test_unknown_path_is_404_sentence(app, client):
    _owner_id, _ = await _owner(app)
    _token, plain = await _make(app, _owner_id)
    for method, url in (
        ("GET", "/v1/nope"),
        ("GET", "/v1"),
        ("POST", "/v1/me"),  # a known path, another method
        ("DELETE", "/v1/agents/prj_x/secrets"),
    ):
        r = await client.request(method, url, headers=_auth(plain))
        assert (r.status_code, r.json()) == (404, {"detail": NOT_OURS}), (method, url)
        _assert_public_headers(r)
    r = await client.get("/v1/nope")  # no token: still not part of the API
    assert (r.status_code, r.json()) == (404, {"detail": NOT_OURS})


async def test_no_token_401(client):
    for headers in ({}, {"Authorization": "Bearer zlp_nope"}, {"X-Api-Key": "x"}):
        r = await client.get("/v1/me", headers=headers)
        assert (r.status_code, r.json()) == (401, {"detail": BAD_TOKEN}), headers
        assert r.headers["www-authenticate"]


async def test_employee_key_on_v1_is_401(app, client):
    employee, _key = await _outside(app)
    async with app.state.sessionmaker() as db:
        _row, plain = await keys.create_key(db, employee.owner_id, employee.project_id, "x")
        await db.commit()
    assert plain.startswith("zle_")
    r = await client.get("/v1/me", headers=_auth(plain))
    assert (r.status_code, r.json()) == (401, {"detail": BAD_TOKEN})


async def test_disabled_owner_401(app, client):
    owner_id, _ = await _owner(app)
    _token, plain = await _make(app, owner_id)
    assert (await client.get("/v1/me", headers=_auth(plain))).status_code == 200
    async with app.state.sessionmaker() as db:
        await db.execute(
            update(User).where(User.id == owner_id).values(disabled_at=datetime.now(UTC))
        )
        await db.commit()
    r = await client.get("/v1/me", headers=_auth(plain))
    assert (r.status_code, r.json()) == (401, {"detail": BAD_TOKEN})


@pytest_asyncio.fixture
async def mcp_running(app) -> AsyncIterator:
    """`/mcp`'s session manager, run by the test as the lifespan would."""
    started, stop = asyncio.Event(), asyncio.Event()

    async def run() -> None:
        async with app.state.account_mcp.session_manager.run():
            started.set()
            await stop.wait()

    runner = asyncio.create_task(run())
    await started.wait()
    yield app
    stop.set()
    await runner


async def test_minute_limit_shared_with_mcp(mcp_running, client):
    app = mcp_running
    assert app.state.settings.outside_requests_per_minute == 60
    owner_id, _ = await _owner(app)
    _token, plain = await _make(app, owner_id)
    for _ in range(59):
        r = await client.post("/mcp", json=LIST, headers=RPC | _auth(plain))
        assert r.status_code == 200, r.text
    assert (await client.get("/v1/me", headers=_auth(plain))).status_code == 200
    r = await client.get("/v1/me", headers=_auth(plain))
    assert (r.status_code, r.json()) == (429, {"detail": TOO_FAST_TOKEN})
    assert int(r.headers["Retry-After"]) > 0
    _assert_public_headers(r)


async def test_permission_refusal_names_it(app, client, monkeypatch):
    owner_id, _ = await _owner(app)
    _token, plain = await _make(app, owner_id)  # use (+ read)
    monkeypatch.setitem(core.CALLS, ("GET", "/v1/me"), core.Call("whoami", "read:sensitive"))
    r = await client.get("/v1/me", headers=_auth(plain))
    assert (r.status_code, r.json()) == (
        403,
        {"detail": "This token needs the read:sensitive permission for that."},
    )
    _assert_public_headers(r)


async def test_me_shows_reach_and_spend(app, client):
    owner_id, _ = await _owner(app)
    one = await _project(app, owner_id, "Inbox sorter")
    await _project(app, owner_id, "Other")
    token, plain = await _make(
        app, owner_id, all_agents=False, project_ids=[one], daily_cap_usd=Decimal("4.5")
    )
    async with app.state.sessionmaker() as db:
        _, mt = await model_tokens.issue_token(
            db, owner_id, "assistant_outside", "t", agent_id="agt_1", personal_token_id=token.id
        )
        db.add(_event(owner_id, mt.id, datetime.now(UTC), "0.25"))
        await db.commit()
    r = await client.get("/v1/me", headers=_auth(plain))
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {
        "name",
        "permissions",
        "reach",
        "daily_cap_usd",
        "spent_today_usd",
        "left_today_usd",
        "confirm_risky",
        "expires_at",
    }
    assert body["name"] == "Laptop"
    assert body["permissions"] == ["read", "use"]
    assert body["reach"] == {"all": False, "agents": [{"id": one, "name": "Inbox sorter"}]}
    assert body["daily_cap_usd"] == "4.50"
    assert Decimal(body["spent_today_usd"]) == Decimal("0.25")
    assert body["left_today_usd"] == "4.25"
    assert body["confirm_risky"] is True
    assert body["expires_at"].endswith("Z")
    _assert_public_headers(r)


async def test_me_shows_the_cap_that_applies(app, client):
    """The owner's cap is lower than the token's: that one applies, and what is left never
    goes below zero."""
    owner_id, _ = await _owner(app)
    token, plain = await _make(app, owner_id, daily_cap_usd=Decimal("10.00"))
    async with app.state.sessionmaker() as db:
        await db.execute(update(User).where(User.id == owner_id).values(daily_cap_usd=2))
        _, mt = await model_tokens.issue_token(
            db, owner_id, "assistant_outside", "t", agent_id="agt_1", personal_token_id=token.id
        )
        db.add(_event(owner_id, mt.id, datetime.now(UTC), "2.5"))
        await db.commit()
    body = (await client.get("/v1/me", headers=_auth(plain))).json()
    assert (body["daily_cap_usd"], body["left_today_usd"]) == ("2.00", "0.00")
    assert Decimal(body["spent_today_usd"]) == Decimal("2.5")


async def test_capabilities_match_studio(app, client):
    owner_id, _ = await _owner(app)
    _token, plain = await _make(app, owner_id)
    r = await client.get("/v1/capabilities", headers=_auth(plain))
    assert r.status_code == 200
    assert r.json() == (await client.get("/api/capabilities")).json()


async def test_events_recorded_for_done_and_refused(app, client, monkeypatch):
    owner_id, _ = await _owner(app)
    token, plain = await _make(app, owner_id)
    assert (await client.get("/v1/me", headers=_auth(plain))).status_code == 200
    assert (await client.get("/v1/capabilities", headers=_auth(plain))).status_code == 200
    monkeypatch.setitem(core.CALLS, ("GET", "/v1/me"), core.Call("whoami", "admin"))
    assert (await client.get("/v1/me", headers=_auth(plain))).status_code == 403
    await client.get("/v1/nope", headers=_auth(plain))  # not a call: nothing recorded
    events = await _events(app, token.id)
    assert [(e.call, e.outcome, e.status) for e in events] == [
        ("whoami", "done", 200),
        ("capabilities", "done", 200),
        ("whoami", "refused", 403),
    ]


async def test_a_failing_call_is_500_sentence_and_failed(app, client, monkeypatch):
    owner_id, _ = await _owner(app)
    token, plain = await _make(app, owner_id)

    def boom(*_a, **_k):
        raise RuntimeError("secret internals")

    from zerolag.public_api import routes_meta

    monkeypatch.setattr(routes_meta, "capabilities", boom)
    r = await client.get("/v1/capabilities", headers=_auth(plain))
    assert (r.status_code, r.json()) == (
        500,
        {"detail": "Something went wrong. Try again in a minute."},
    )
    _assert_public_headers(r)
    [event] = await _events(app, token.id)
    assert (event.call, event.outcome, event.status) == ("capabilities", "failed", 500)


async def test_an_audit_write_failing_is_the_500_sentence(app, client, monkeypatch):
    """The call worked but its event couldn't be written: the caller gets the sentence with
    the public headers, never a bare error."""
    from zerolag.outside import audit

    owner_id, _ = await _owner(app)
    _token, plain = await _make(app, owner_id)
    real = audit.record

    async def broken(db, token, call, outcome, *a, **k):
        if outcome == "done":
            raise RuntimeError("secret internals")
        return await real(db, token, call, outcome, *a, **k)

    monkeypatch.setattr(audit, "record", broken)
    r = await client.get("/v1/me", headers=_auth(plain))
    assert (r.status_code, r.json()) == (
        500,
        {"detail": "Something went wrong. Try again in a minute."},
    )
    assert "secret" not in r.text
    _assert_public_headers(r)


async def test_security_headers_on_v1(app, client):
    owner_id, _ = await _owner(app)
    _token, plain = await _make(app, owner_id)
    for url, headers in (
        ("/v1/me", _auth(plain)),
        ("/v1/capabilities", _auth(plain)),
        ("/v1/me", {}),
        ("/v1/nope", {}),
    ):
        _assert_public_headers(await client.get(url, headers=headers))


async def test_the_event_is_committed_before_the_response(app, client):
    owner_id, _ = await _owner(app)
    token, plain = await _make(app, owner_id)
    assert (await client.get("/v1/me", headers=_auth(plain))).status_code == 200
    # A fresh session sees the event and the last use with no wait.
    assert [e.call for e in await _events(app, token.id)] == ["whoami"]


def _ctx(app, db, token, owner) -> core.Ctx:
    scope = {"type": "http", "method": "GET", "path": "/v1/x", "headers": [], "app": app}
    return core.Ctx(request=Request(scope), db=db, token=token, owner=owner)


async def test_agent_is_the_owners_own_in_reach(app):
    owner_id, _ = await _owner(app)
    other_id, _ = await _owner(app, "other@example.com")
    mine = await _project(app, owner_id, "Mine")
    outside = await _project(app, owner_id, "Not in reach")
    theirs = await _project(app, other_id, "Theirs")
    token, _plain = await _make(app, owner_id, all_agents=False, project_ids=[mine])
    async with app.state.sessionmaker() as db:
        owner = await db.get(User, owner_id)
        ctx = _ctx(app, db, token, owner)
        access = await core.agent(ctx, mine, "owner")
        assert (access.project.id, access.role, access.user.id) == (mine, "owner", owner_id)
        assert access.owner.id == owner_id and access.scope.owner_id == owner_id
        assert ctx.request.state.v1_project_id == mine
        for pid in (outside, theirs, "prj_unknown"):
            ctx = _ctx(app, db, token, owner)
            with pytest.raises(OutsideRefused) as e:
                await core.agent(ctx, pid, "use")
            assert (e.value.status, e.value.sentence) == (404, NOT_FOUND_AGENT)
            assert getattr(ctx.request.state, "v1_project_id", None) is None


def test_views():
    assert views.untrusted({"a": 1}) == {"untrusted": True, "data": {"a": 1}}
    assert views.project({"a": 1, "b": 2, "c": 3}, ("a", "c")) == {"a": 1, "c": 3}


async def test_a_v1_parameter_error_is_a_sentence(app):
    from fastapi.exceptions import RequestValidationError

    errors = [{"type": "int_parsing", "loc": ("query", "limit"), "msg": "x", "input": "a"}]
    for path, sentence in (("/v1/agents", True), ("/api/projects", False)):
        scope = {"type": "http", "method": "GET", "path": path, "headers": [], "app": app}
        r = await core.on_invalid(Request(scope), RequestValidationError(errors))
        assert r.status_code == 422
        if sentence:
            assert r.body == b'{"detail":"That request isn\'t valid. Check its parameters."}'
            assert r.headers["cache-control"] == "private, no-store"
        else:
            assert b'"loc"' in r.body  # FastAPI's own answer elsewhere
