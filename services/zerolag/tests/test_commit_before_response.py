"""A request's writes are committed before its response is sent.

Each test runs a follow-up request at the moment the first response is about to go out,
the earliest a client could act on it. The wrapper holds the response's messages until the
body is complete, runs the probe, then sends them. If the request's commit ran after the
response, the follow-up would still see the old state.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable

import httpx
from sqlalchemy import func, select
from test_builder_loop import PW, Script, _msg, prd_input, text, tool
from test_proxy import _body, _message

from zerolag.accounts.models import LoginSession

Probe = Callable[[bytes], Awaitable[object]]


class ProbeOnResponse:
    """ASGI wrapper: before a response to `method path` is sent, run `probe(body)`."""

    def __init__(self, app) -> None:
        self.app = app
        self.armed: tuple[str, str, Probe] | None = None
        self.result: object = None

    def arm(self, method: str, path: str, probe: Probe) -> None:
        self.armed, self.result = (method, path, probe), None

    async def __call__(self, scope, receive, send):
        armed = self.armed
        if not armed or (scope.get("method"), scope.get("path")) != armed[:2]:
            return await self.app(scope, receive, send)
        self.armed = None
        held: list[dict] = []

        async def hold(message):
            held.append(message)
            if message["type"] != "http.response.body" or message.get("more_body"):
                return
            body = b"".join(m.get("body", b"") for m in held[1:])
            try:
                # A probe blocked by the request's still-open transaction times out.
                self.result = await asyncio.wait_for(armed[2](body), 5)
            except TimeoutError:
                self.result = "timed out"
            for m in held:
                await send(m)

        await self.app(scope, receive, hold)


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _signed_up(probed: ProbeOnResponse) -> httpx.AsyncClient:
    c = _client(probed)
    r = await c.post("/api/auth/signup", json={"email": "a@example.com", "password": PW})
    assert r.status_code == 201
    return c


async def _gateway_status(app, token: str) -> int:
    async with _client(app) as raw:
        r = await raw.post("/gateway/v1/messages", json=_body(), headers={"x-api-key": token})
        return r.status_code


def _as(app, c: httpx.AsyncClient) -> httpx.AsyncClient:
    """A second client on the bare app with `c`'s cookies."""
    raw = _client(app)
    raw.cookies.update(dict(c.cookies))
    return raw


async def test_revoked_token_is_refused_immediately(app, upstream_mock):
    upstream_mock.handler = lambda request: httpx.Response(200, json=_message())
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)
    try:
        made = (await c.post("/api/model-tokens", json={"name": "t"})).json()
        url = f"/api/model-tokens/{made['id']}"
        probed.arm("DELETE", url, lambda _: _gateway_status(app, made["token"]))
        assert (await c.delete(url)).status_code == 204
        assert probed.result == 401
    finally:
        await c.aclose()


async def test_new_token_works_immediately(app, upstream_mock):
    upstream_mock.handler = lambda request: httpx.Response(200, json=_message())
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)
    try:
        probed.arm(
            "POST",
            "/api/model-tokens",
            lambda body: _gateway_status(app, json.loads(body)["token"]),
        )
        assert (await c.post("/api/model-tokens", json={"name": "t"})).status_code == 201
        assert probed.result == 200
    finally:
        await c.aclose()


async def test_logged_out_cookie_is_refused_immediately(app):
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def me(_: bytes) -> int:
        async with _as(app, c) as raw:
            return (await raw.get("/api/auth/me")).status_code

    try:
        probed.arm("POST", "/api/auth/logout", me)
        assert (await c.post("/api/auth/logout", json={})).status_code == 204
        assert probed.result == 401
    finally:
        await c.aclose()


async def test_first_message_title_is_listed_immediately(app, upstream_mock):
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def titles(_: bytes) -> list[str]:
        async with _as(app, c) as raw:
            return [p["title"] for p in (await raw.get("/api/projects")).json()]

    try:
        d = (await c.post("/api/projects", json={})).json()
        assert d["title"] == "New agent"
        upstream_mock.handler = lambda request: httpx.Response(
            200, json=_msg([text("Thanks!")], "end_turn")
        )
        url = f"/api/projects/{d['id']}/messages"
        probed.arm("POST", url, titles)
        r = await c.post(url, json={"text": "A cafe FAQ bot"})
        assert r.status_code == 200
        assert probed.result == ["A cafe FAQ bot"]
    finally:
        await c.aclose()


async def test_signup_session_is_stored_before_reply(app):
    probed = ProbeOnResponse(app)
    c = _client(probed)

    async def sessions(_: bytes) -> int:
        async with app.state.sessionmaker() as s:
            return await s.scalar(select(func.count()).select_from(LoginSession))

    try:
        probed.arm("POST", "/api/auth/signup", sessions)
        r = await c.post("/api/auth/signup", json={"email": "b@example.com", "password": PW})
        assert r.status_code == 201
        assert probed.result == 1
    finally:
        await c.aclose()


async def test_approval_is_visible_immediately(app, upstream_mock):
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def status(_: bytes) -> str:
        async with _as(app, c) as raw:
            return (await raw.get(f"/api/projects/{d['id']}")).json()["status"]

    try:
        Script(upstream_mock, _msg([tool("submit_prd", prd_input())]))
        d = (await c.post("/api/projects", json={"prompt": "An FAQ bot"})).json()
        assert d["status"] == "prd"
        url = f"/api/projects/{d['id']}/approve"
        probed.arm("POST", url, status)
        assert (await c.post(url, json={})).status_code == 200
        assert probed.result == "building"  # approving starts the build (Plan 3)
    finally:
        await c.aclose()


async def test_employee_pause_is_visible_immediately(app):
    from test_route_sweep import _make_employee

    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def status(_: bytes) -> str:
        async with _as(app, c) as raw:
            return (await raw.get(f"/api/employees/{employee_id}")).json()["status"]

    try:
        employee_id, _routine_id = await _make_employee(_as(app, c))
        url = f"/api/employees/{employee_id}/pause"
        probed.arm("POST", url, status)
        assert (await c.post(url, json={})).status_code == 200
        assert probed.result == "paused"
    finally:
        await c.aclose()


async def test_employee_new_conversation_is_visible_immediately(app):
    from test_route_sweep import _make_employee

    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def thread_id(_: bytes) -> str:
        async with _as(app, c) as raw:
            return (await raw.get(f"/api/employees/{employee_id}/thread")).json()["id"]

    try:
        employee_id, _routine_id = await _make_employee(_as(app, c))
        url = f"/api/employees/{employee_id}/thread/new"
        probed.arm("POST", url, thread_id)
        r = await c.post(url, json={})
        assert r.status_code == 201
        assert probed.result == r.json()["id"]
    finally:
        await c.aclose()


async def test_revert_is_visible_immediately(app):
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def current(_: bytes) -> int:
        async with _as(app, c) as raw:
            return (await raw.get(f"/api/projects/{pid}/changes")).json()["current"]

    try:
        me = (await c.get("/api/auth/me")).json()["id"]
        pid = await _versions_for(app, me)
        url = f"/api/projects/{pid}/changes/revert"
        probed.arm("POST", url, current)
        assert (await c.post(url, json={"version": 1})).status_code == 200
        assert probed.result == 1
    finally:
        await c.aclose()


async def _versions_for(app, owner_id: str) -> str:
    from test_generate_build import _project
    from test_versions import _finish_build, _new_build

    pid = await _project(app, owner_id, status="ready")
    for _ in range(2):
        await _finish_build(app, pid, await _new_build(app, pid, owner_id, 1), "ready")
    return pid


async def test_saved_case_writes_are_visible_immediately(app):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from test_generate_build import _project

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def listed(_: bytes) -> int:
        async with _as(app, c) as raw:
            return len((await raw.get(f"/api/projects/{pid}/cases")).json()["cases"])

    case = {"example": 0, "input": "hi", "checks": [{"kind": "contains", "value": "x"}]}
    try:
        me = (await c.get("/api/auth/me")).json()["id"]
        pid = await _project(app, me, status="ready")
        url = f"/api/projects/{pid}/cases"
        probed.arm("POST", url, listed)
        r = await c.post(url, json={"case": case})
        assert r.status_code == 201
        assert probed.result == 1
        item = f"{url}/{r.json()['id']}"
        probed.arm("PUT", item, listed)
        edited = {**case, "input": "hello"}
        assert (await c.put(item, json={"case": edited})).status_code == 200
        assert probed.result == 1
        probed.arm("DELETE", item, listed)
        assert (await c.delete(item)).status_code == 204
        assert probed.result == 0
    finally:
        await c.aclose()


async def test_started_case_run_is_visible_immediately(app):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from sqlalchemy import func, select

    from zerolag.versions import runs
    from zerolag.versions.models import CaseRun

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def rows(_: bytes) -> int:
        async with app.state.sessionmaker() as s:
            return await s.scalar(select(func.count()).select_from(CaseRun)) or 0

    try:
        me = (await c.get("/api/auth/me")).json()["id"]
        pid = await _versions_for(app, me)
        url = f"/api/projects/{pid}/cases/runs"
        probed.arm("POST", url, rows)
        r = await c.post(url, json={"version": 1})
        assert r.status_code == 202, r.text
        assert probed.result == 1
        await runs.wait_idle()
    finally:
        await c.aclose()


async def test_feedback_item_is_visible_immediately(app, monkeypatch):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from sqlalchemy import func, select
    from test_generate_build import _project

    from zerolag.feedback.models import FeedbackItem
    from zerolag.runtime import activity

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )

    async def session(app, project_id, person_id):
        return activity._Source("test", "c", "k", [])

    async def none(app, project_id):
        return None

    async def read(app, src, path, params=None):
        run = {"id": "run_1", "created_at": "2026-12-01T10:00:00+00:00", "status": "succeeded"}
        return 200, run

    monkeypatch.setattr(activity, "_test_session", session)
    monkeypatch.setattr(activity, "deployed_source", none)
    monkeypatch.setattr(activity, "_read", read)
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def rows(_: bytes) -> int:
        async with app.state.sessionmaker() as s:
            return await s.scalar(select(func.count()).select_from(FeedbackItem)) or 0

    try:
        me = (await c.get("/api/auth/me")).json()["id"]
        pid = await _project(app, me, status="ready")
        url = f"/api/projects/{pid}/feedback"
        probed.arm("POST", url, rows)
        r = await c.post(url, json={"runId": "run_1", "rating": "up", "from": "test"})
        assert r.status_code == 201, r.text
        assert probed.result == 1
    finally:
        await c.aclose()


async def test_feedback_dismiss_is_visible_immediately(app):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from sqlalchemy import select
    from test_generate_build import _project

    from zerolag.feedback import store
    from zerolag.feedback.models import FeedbackItem

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def status(_: bytes) -> str:
        async with app.state.sessionmaker() as s:
            return await s.scalar(select(FeedbackItem.status)) or ""

    try:
        me = (await c.get("/api/auth/me")).json()["id"]
        pid = await _project(app, me, status="ready")
        async with app.state.sessionmaker() as s:
            item = FeedbackItem(
                project_id=pid, owner_id=me, source="owner", origin="test", run_id="r1",
                rating="down",
                content_ciphertext=store.seal_content({"correction": None}, app.state.settings),
            )  # fmt: skip
            s.add(item)
            await s.commit()
            iid = item.id
        url = f"/api/projects/{pid}/feedback/{iid}/dismiss"
        probed.arm("POST", url, status)
        r = await c.post(url, json={"reason": "No."})
        assert r.status_code == 200, r.text
        assert probed.result == "dismissed"
    finally:
        await c.aclose()


async def test_outside_task_writes_are_visible_immediately(app):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from test_employees import _employee
    from test_memory_jobs import _owner

    from zerolag.outside import keys

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    owner, _ = await _owner(app)
    employee = await _employee(app, owner)
    async with app.state.sessionmaker() as db:
        employee = await keys.enable(db, owner, employee.project_id, app.state.settings)
        _key, plaintext = await keys.create_key(db, owner, employee.project_id, "Zapier")
        await db.commit()
    base = f"/employees/{employee.slug}/v1/tasks"
    headers = {"Authorization": f"Bearer {plaintext}"}
    probed = ProbeOnResponse(app)
    c = _client(probed)

    async def task_status(body: bytes) -> object:
        async with _client(app) as raw:
            r = await raw.get(f"{base}/{json.loads(body)['id']}", headers=headers)
            return r.json().get("status")

    try:
        probed.arm("POST", base, task_status)
        r = await c.post(base, json={"input": "Sort the leads."}, headers=headers)
        assert r.status_code == 202, r.text
        assert probed.result == "queued"  # the job runtime isn't running here
        url = f"{base}/{r.json()['id']}/cancel"
        probed.arm("POST", url, task_status)
        assert (await c.post(url, headers=headers)).status_code == 200
        assert probed.result == "cancelled"
    finally:
        await c.aclose()


async def test_personal_token_writes_are_visible_immediately(app):
    """A new personal token works as the response goes out; a revoked one is refused."""
    from datetime import UTC, datetime

    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    from zerolag.outside import tokens
    from zerolag.outside.keys import OutsideRefused

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)
    plaintext = ""

    async def status(body: bytes) -> object:
        bearer = json.loads(body)["plaintext"] if body else plaintext
        async with app.state.sessionmaker() as db:
            try:
                await tokens.authenticate(db, bearer, datetime.now(UTC))
            except OutsideRefused as e:
                return e.status
            return 200

    try:
        probed.arm("POST", "/api/personal-tokens", status)
        made = {"name": "Laptop", "permissions": ["use"], "all_agents": True}
        r = await c.post("/api/personal-tokens", json=made)
        assert r.status_code == 201, r.text
        assert probed.result == 200
        plaintext = r.json()["plaintext"]
        url = f"/api/personal-tokens/{r.json()['token']['id']}"
        probed.arm("DELETE", url, status)
        assert (await c.delete(url)).status_code == 204
        assert probed.result == 401
    finally:
        await c.aclose()


async def test_v1_call_event_and_last_use_are_committed_before_the_answer(app):
    """A `/v1` call's audit event (and the token's last use) are visible as its answer goes
    out, for a done call and a refused one alike."""
    from test_memory_jobs import _owner
    from test_personal_tokens import _make

    from zerolag.outside.models import PersonalToken, TokenEvent
    from zerolag.public_api import core

    owner_id, _ = await _owner(app)
    token, plaintext = await _make(app, owner_id)
    probed = ProbeOnResponse(app)
    c = _client(probed)

    async def seen(_: bytes) -> object:
        async with app.state.sessionmaker() as db:
            used = (await db.get(PersonalToken, token.id)).last_used_at is not None
            events = await db.scalars(
                select(TokenEvent.outcome)
                .where(TokenEvent.token_id == token.id)
                .order_by(TokenEvent.created_at, TokenEvent.id)
            )
            return used, list(events)

    headers = {"Authorization": f"Bearer {plaintext}"}
    try:
        probed.arm("GET", "/v1/me", seen)
        assert (await c.get("/v1/me", headers=headers)).status_code == 200
        assert probed.result == (True, ["done"])
        core.CALLS[("GET", "/v1/me")] = core.Call("whoami", "admin")
        try:
            probed.arm("GET", "/v1/me", seen)
            assert (await c.get("/v1/me", headers=headers)).status_code == 403
        finally:
            core.CALLS[("GET", "/v1/me")] = core.Call("whoami", "any")
        assert probed.result == (True, ["done", "refused"])
    finally:
        await c.aclose()


async def _outside_employee(app):
    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from test_employees import _employee
    from test_memory_jobs import _owner

    from zerolag.outside import keys

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    owner, _ = await _owner(app)
    employee = await _employee(app, owner)
    async with app.state.sessionmaker() as db:
        employee = await keys.enable(db, owner, employee.project_id, app.state.settings)
        _key, plaintext = await keys.create_key(db, owner, employee.project_id, "Zapier")
        await db.commit()
    return employee, plaintext


async def _listed_tasks(app, employee, plaintext: str) -> list[dict]:
    async with _client(app) as raw:
        r = await raw.get(
            f"/employees/{employee.slug}/v1/tasks", headers={"Authorization": f"Bearer {plaintext}"}
        )
        return r.json()["tasks"]


async def test_a2a_send_message_is_visible_immediately(app):
    employee, plaintext = await _outside_employee(app)
    headers = {"Authorization": f"Bearer {plaintext}"}
    path = f"/employees/{employee.slug}/a2a"
    probed = ProbeOnResponse(app)
    c = _client(probed)

    async def listed(_body: bytes) -> object:
        return [t["status"] for t in await _listed_tasks(app, employee, plaintext)]

    try:
        probed.arm("POST", path, listed)
        message = {"messageId": "m-1", "role": "user", "parts": [{"kind": "text", "text": "Go."}]}
        r = await c.post(
            path,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "message/send",
                "params": {"message": message},
            },
            headers=headers,
        )
        assert r.status_code == 200, r.text
        assert r.json()["result"]["id"].startswith("etk_")
        assert probed.result == ["queued"]  # the job runtime isn't running here
    finally:
        await c.aclose()


async def test_mcp_start_task_is_visible_immediately(app):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    employee, plaintext = await _outside_employee(app)
    seen: list[object] = []

    class AfterToolCall:
        """Before the response to a `start_task` call goes out, list the tasks on a second session."""

        async def __call__(self, scope, receive, send):
            if scope.get("method") != "POST" or not scope.get("path", "").endswith("/mcp"):
                return await app(scope, receive, send)
            chunks: list[bytes] = []

            async def watch():
                message = await receive()
                if message["type"] == "http.request":
                    chunks.append(message.get("body", b""))
                return message

            held: list[dict] = []

            async def hold(message):
                held.append(message)
                if message["type"] != "http.response.body" or message.get("more_body"):
                    return
                if b"start_task" in b"".join(chunks):
                    try:
                        found = await asyncio.wait_for(_listed_tasks(app, employee, plaintext), 5)
                        seen.append([t["status"] for t in found])
                    except TimeoutError:
                        seen.append("timed out")
                for m in held:
                    await send(m)

            await app(scope, watch, hold)

    started, stop = asyncio.Event(), asyncio.Event()

    async def run() -> None:
        async with app.state.outside_mcp.session_manager.run():
            started.set()
            await stop.wait()

    runner = asyncio.create_task(run())
    await started.wait()
    try:
        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=AfterToolCall()),
            base_url="http://test",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        url = f"http://test/employees/{employee.slug}/mcp"
        async with http, Client(streamable_http_client(url, http_client=http)) as mcp:
            result = await mcp.call_tool("start_task", {"input": "Sort the leads."})
            assert not result.is_error, result.content
    finally:
        stop.set()
        await runner
    assert seen == [["queued"]]


async def test_created_skill_is_listed_immediately(app):
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def listed(_: bytes) -> list[str]:
        async with _as(app, c) as raw:
            return [s["name"] for s in (await raw.get("/api/skills")).json()]

    try:
        probed.arm("POST", "/api/skills", listed)
        r = await c.post(
            "/api/skills", json={"name": "my-skill", "description": "d", "body": "b", "files": {}}
        )
        assert r.status_code == 201
        assert probed.result == ["my-skill"]
    finally:
        await c.aclose()


async def test_native_agent_run_is_visible_immediately(app, upstream_mock):
    """A chat agent running inside Zerolag, reached through the public proxy: its run is
    listed the moment the answer goes out."""
    from agents.native_helpers import _close_native, deploy_native  # noqa: F401
    from cryptography.fernet import Fernet
    from pydantic import SecretStr
    from test_generate_runner import Upstream

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    Upstream(upstream_mock)
    agent = await deploy_native(app)
    probed = ProbeOnResponse(app)
    c = _client(probed)

    async def listed_runs(body: bytes) -> object:
        async with _client(app) as raw:
            r = await raw.get(agent.runs, headers=agent.auth)
            return [run["id"] for run in r.json()["runs"]], json.loads(body)["run_id"]

    try:
        probed.arm("POST", agent.runs, listed_runs)
        r = await c.post(agent.runs, json={"input": "I want my money back"}, headers=agent.auth)
        assert r.status_code == 200, r.text
        assert probed.result == ([r.json()["run_id"]], r.json()["run_id"])
    finally:
        await c.aclose()


async def test_admin_agent_move_run_is_visible_immediately(app, fake_target):
    from agents.legacy_agents import legacy_agent, runs_db
    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    from zerolag.accounts.models import User

    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )
    a = await legacy_agent(app, fake_target, runs_db())
    async with app.state.sessionmaker() as db:
        (await db.scalar(select(User).where(User.id == a["owner"]))).is_admin = True
        await db.commit()
    probed = ProbeOnResponse(app)
    c = _as(probed, a["c"])

    async def run_row(_: bytes) -> str:
        async with _as(app, a["c"]) as raw:
            return (await raw.get("/api/admin/agent-moves")).json()["run"]["kind"]

    try:
        url = "/api/admin/agent-moves/move"
        probed.arm("POST", url, run_row)
        assert (await c.post(url, json={})).status_code == 202
        assert probed.result == "move"
    finally:
        await c.aclose()
        await a["c"].aclose()
