"""The /api/connections routes, with the FakeProvider (no live Composio calls)."""

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select
from test_builder_loop import PW
from test_commit_before_response import ProbeOnResponse, _as, _signed_up

from zerolag.accounts.models import User
from zerolag.assistant.models import AssistantThread
from zerolag.builder.models import Project
from zerolag.connections.composio import ComposioError
from zerolag.connections.fake import FakeProvider
from zerolag.connections.models import AgentAppPermission, Connection
from zerolag.connections.provider import AppInfo
from zerolag.connections.routes import read_state, sign_state
from zerolag.employees.models import Employee

JSON = {"Content-Type": "application/json"}


@pytest.fixture
def fake(app) -> FakeProvider:
    f = FakeProvider()
    f.apps = [AppInfo(f"app{i:02}", f"App {i:02}") for i in range(30)] + [
        AppInfo("gmail", "Gmail", logo_url="https://logos.example/gmail.svg", categories=["email"])
    ]
    app.state.connection_providers = {"composio": f}
    return f


@pytest.fixture(autouse=True)
def secret_key(app, monkeypatch: pytest.MonkeyPatch) -> None:
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("ZEROLAG_SECRET_KEY", key)
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(key)}
    )


def _http(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _user(app, email: str) -> httpx.AsyncClient:
    c = _http(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c


async def _row(app, id: str) -> Connection | None:
    async with app.state.sessionmaker() as s:
        return await s.get(Connection, id)


async def test_not_configured(app):
    app.state.connection_providers = {}
    c = await _user(app, "a@example.com")
    try:
        r = await c.get("/api/connections")
        assert r.json() == {"configured": False, "connections": []}
        r = await c.get("/api/connections/catalog")
        assert r.json()["configured"] is False and r.json()["apps"] == []
        r = await c.post("/api/connections/composio", json={"app": "gmail"})
        assert r.status_code == 404
        assert r.json()["detail"] == "App connections aren't set up on this Zerolag."
    finally:
        await c.aclose()


async def test_catalogue_search_and_cursor(app, fake):
    c = await _user(app, "a@example.com")
    try:
        first = (await c.get("/api/connections/catalog", params={"limit": 10})).json()
        assert first["configured"] and len(first["apps"]) == 10 and first["next_cursor"] == "10"
        second = (
            await c.get("/api/connections/catalog", params={"limit": 10, "cursor": "10"})
        ).json()
        assert second["apps"][0]["slug"] == "app10"
        last = (
            await c.get("/api/connections/catalog", params={"limit": 10, "cursor": "30"})
        ).json()
        assert [a["slug"] for a in last["apps"]] == ["gmail"] and last["next_cursor"] is None
        hit = (await c.get("/api/connections/catalog", params={"query": "gma"})).json()
        assert [a["slug"] for a in hit["apps"]] == ["gmail"]
        assert hit["apps"][0]["categories"] == ["email"]
    finally:
        await c.aclose()


async def test_catalogue_error_is_a_plain_sentence(app, fake):
    async def boom(*a, **k):
        raise ComposioError("Composio didn't answer. Try again.")

    fake.list_apps = boom
    c = await _user(app, "a@example.com")
    try:
        r = await c.get("/api/connections/catalog")
        assert r.status_code == 502 and r.json()["detail"] == "Composio didn't answer. Try again."
    finally:
        await c.aclose()


async def test_connect_then_callback_refreshes_status(app, fake):
    c = await _user(app, "a@example.com")
    try:
        r = await c.post("/api/connections/composio", json={"app": "gmail"})
        assert r.status_code == 200
        cid = r.json()["id"]
        assert r.json()["redirect_url"].startswith("https://fake.test/auth/gmail/")
        listed = (await c.get("/api/connections")).json()
        assert listed["configured"] is True
        assert [(x["id"], x["status"], x["label"]) for x in listed["connections"]] == [
            (cid, "pending", "Gmail")
        ]
        fake.statuses[cid] = "active"
        state = sign_state(_FakeReq(app), cid)
        cb = await c.get("/api/connections/callback", params={"state": state})
        assert cb.status_code == 303 and cb.headers["location"] == "/connections?connected=gmail"
        assert (await _row(app, cid)).status == "active"
    finally:
        await c.aclose()


async def test_callback_returns_through_studio(app, fake, monkeypatch):
    """Composio sends the browser back via Studio, which forwards /api to the API, so the
    relative redirect afterwards lands on Studio's Connections page."""
    seen: list[str] = []
    real = fake.connect

    async def spy(owner_id, slug, redirect_url):
        seen.append(redirect_url)
        return await real(owner_id, slug, redirect_url)

    monkeypatch.setattr(fake, "connect", spy)
    monkeypatch.setattr(app.state.settings, "studio_base_url", "https://studio.example")
    c = await _user(app, "studio@example.com")
    try:
        r = await c.post("/api/connections/composio", json={"app": "gmail"})
        assert r.status_code == 200
        assert seen and seen[0].startswith("https://studio.example/api/connections/callback?state=")
    finally:
        await c.aclose()


class _FakeReq:
    def __init__(self, app) -> None:
        self.app = app


async def test_callback_abandoned_attempt_redirects_failed(app, fake):
    c = await _user(app, "a@example.com")
    try:
        cid = (await c.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        fake.statuses[cid] = "error"
        cb = await c.get(
            "/api/connections/callback", params={"state": sign_state(_FakeReq(app), cid)}
        )
        assert cb.headers["location"] == "/connections?failed=gmail"
    finally:
        await c.aclose()


async def test_callback_state_tampering_and_other_owner(app, fake):
    a = await _user(app, "a@example.com")
    b = await _user(app, "b@example.com")
    try:
        cid = (await a.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        fake.statuses[cid] = "active"
        good = sign_state(_FakeReq(app), cid)
        # a forged signature, an unsigned id and junk refresh nothing
        for bad in (cid + ".0" * 16, cid, "", "x.y", good[:-1] + ("0" if good[-1] != "0" else "1")):
            r = await a.get("/api/connections/callback", params={"state": bad})
            assert r.headers["location"] == "/connections?failed=connection", bad
        # a validly signed state used by another signed-in owner refreshes nothing
        r = await b.get("/api/connections/callback", params={"state": good})
        assert r.headers["location"] == "/connections?failed=connection"
        assert (await _row(app, cid)).status == "pending"
        # signed out: back to the Connections page with the plain notice, not a raw 401
        async with _http(app) as anon:
            r = await anon.get("/api/connections/callback", params={"state": good})
            assert r.status_code == 303
            assert r.headers["location"] == "/connections?failed=connection"
    finally:
        await a.aclose()
        await b.aclose()


async def test_owner_scoping(app, fake):
    a = await _user(app, "a@example.com")
    b = await _user(app, "b@example.com")
    try:
        cid = (await a.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        assert (await b.get("/api/connections")).json()["connections"] == []
        assert (await b.post(f"/api/connections/{cid}/refresh", json={})).status_code == 404
        assert (await b.delete(f"/api/connections/{cid}")).status_code == 404
        assert fake.disconnected == []
        assert await _row(app, cid) is not None
    finally:
        await a.aclose()
        await b.aclose()


async def test_refresh_and_disconnect(app, fake):
    c = await _user(app, "a@example.com")
    try:
        cid = (await c.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        fake.statuses[cid] = "expired"
        r = await c.post(f"/api/connections/{cid}/refresh", json={})
        assert r.status_code == 200 and r.json()["status"] == "expired"
        assert (await c.delete(f"/api/connections/{cid}")).status_code == 204
        assert fake.disconnected == [cid]
        assert await _row(app, cid) is None
    finally:
        await c.aclose()


async def test_reconnect_replaces_the_dead_entry(app, fake):
    c = await _user(app, "a@example.com")
    try:
        old = (await c.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        fake.statuses[old] = "expired"
        await c.post(f"/api/connections/{old}/refresh", json={})
        new = (await c.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        fake.statuses[new] = "active"
        await c.post(f"/api/connections/{new}/refresh", json={})
        ids = [x["id"] for x in (await c.get("/api/connections")).json()["connections"]]
        assert ids == [new]
    finally:
        await c.aclose()


async def test_connect_refuses_an_app_not_in_the_catalogue(app, fake):
    c = await _user(app, "a@example.com")
    try:
        r = await c.post("/api/connections/composio", json={"app": "not-a-real-app"})
        assert r.status_code == 400 and r.json()["detail"] == "That app isn't in the catalogue."
        assert (await c.get("/api/connections")).json()["connections"] == []
    finally:
        await c.aclose()


async def test_reconnect_disconnects_and_clears_old_attempts(app, fake):
    c = await _user(app, "a@example.com")
    try:
        dead = (await c.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        fake.statuses[dead] = "expired"
        await c.post(f"/api/connections/{dead}/refresh", json={})
        abandoned = (await c.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        new = (await c.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        fake.statuses[new] = "active"
        await c.post(f"/api/connections/{new}/refresh", json={})
        ids = [x["id"] for x in (await c.get("/api/connections")).json()["connections"]]
        assert ids == [new]
        assert sorted(fake.disconnected) == sorted([dead, abandoned])
    finally:
        await c.aclose()


async def test_custom_slugs_are_namespaced_and_deduped(app, fake):
    c = await _user(app, "a@example.com")
    try:
        body = {"kind": "mcp", "label": "Gmail", "url": "https://mcp.example.com/mcp"}
        ids = [(await c.post("/api/connections/custom", json=body)).json()["id"] for _ in range(2)]
        apps = [(await _row(app, i)).app for i in ids]
        assert apps == ["custom-gmail", "custom-gmail-2"]
    finally:
        await c.aclose()


async def test_callback_state_key_is_the_server_key_never_composio(app, monkeypatch):
    class Req:
        pass

    req = Req()
    req.app = app
    app.state.settings = app.state.settings.model_copy(
        update={"zerolag_secret_key": SecretStr(""), "composio_api_key": SecretStr("ck_1")}
    )
    app.state.callback_state_key = None
    state = sign_state(req, "con_1")
    # signed with a random per-process key, so the Composio key can't forge it
    import hashlib
    import hmac

    forged = hmac.new(b"ck_1", b"zl-connections-state:con_1", hashlib.sha256).hexdigest()[:32]
    assert state != f"con_1.{forged}"
    assert read_state(req, state) == "con_1"
    assert read_state(req, f"con_1.{forged}") is None
    app.state.callback_state_key = "another-process"
    assert read_state(req, state) is None


async def test_custom_connections_never_return_secrets(app):
    c = await _user(app, "a@example.com")
    try:
        r = await c.post(
            "/api/connections/custom",
            json={
                "kind": "http",
                "label": "Billing API",
                "base_url": "https://api.example.com/v1",
                "auth_header": "X-Key",
                "auth_prefix": "",
                "secret": "sk-very-secret",
            },
        )
        assert r.status_code == 201
        body = r.json()
        assert body["has_secret"] is True and body["status"] == "active"
        assert "sk-very-secret" not in r.text
        m = await c.post(
            "/api/connections/custom",
            json={"kind": "mcp", "label": "Docs", "url": "https://mcp.example.com/mcp"},
        )
        assert m.status_code == 201 and m.json()["has_secret"] is False
        listed = await c.get("/api/connections")
        assert "sk-very-secret" not in listed.text and "secret_ciphertext" not in listed.text
        assert {x["provider"] for x in listed.json()["connections"]} == {"http", "mcp"}
        async with app.state.sessionmaker() as s:
            row = await s.scalar(select(Connection).where(Connection.id == body["id"]))
        assert row.secret_ciphertext and "sk-very-secret" not in row.secret_ciphertext
        assert row.config["auth_prefix"] == ""
    finally:
        await c.aclose()


async def test_custom_refuses_private_addresses_in_plain_words(app):
    c = await _user(app, "a@example.com")
    try:
        for body in (
            {"kind": "http", "label": "x", "base_url": "http://127.0.0.1:9000"},
            {"kind": "mcp", "label": "x", "url": "https://localhost/mcp"},
            {"kind": "http", "label": "x"},
        ):
            r = await c.post("/api/connections/custom", json=body)
            assert r.status_code == 400
            assert "127.0.0.1" not in r.text and "localhost" not in r.text
        assert (await c.get("/api/connections")).json()["connections"] == []
    finally:
        await c.aclose()


async def test_custom_secret_without_server_key_is_a_plain_sentence(app, monkeypatch):
    monkeypatch.setenv("ZEROLAG_SECRET_KEY", "")
    app.state.settings = app.state.settings.model_copy(update={"zerolag_secret_key": SecretStr("")})
    c = await _user(app, "a@example.com")
    try:
        r = await c.post(
            "/api/connections/custom",
            json={
                "kind": "http",
                "label": "x",
                "base_url": "https://api.example.com",
                "secret": "k",
            },
        )
        assert r.status_code == 400 and "ZEROLAG_SECRET_KEY" in r.json()["detail"]
        assert "api.example.com" not in r.text
        assert r.json()["detail"].count("k") >= 0 and "api.example.com" not in r.text
    finally:
        await c.aclose()


async def test_connect_is_committed_before_the_response(app, fake):
    probed = ProbeOnResponse(app)
    c = await _signed_up(probed)

    async def seen(body: bytes) -> list[str]:
        async with _as(app, c) as raw:
            return [x["id"] for x in (await raw.get("/api/connections")).json()["connections"]]

    try:
        probed.arm("POST", "/api/connections/composio", seen)
        cid = (await c.post("/api/connections/composio", json={"app": "gmail"})).json()["id"]
        assert probed.result == [cid]
        probed.arm("DELETE", f"/api/connections/{cid}", seen)
        assert (await c.delete(f"/api/connections/{cid}")).status_code == 204
        assert probed.result == []
        probed.arm("POST", "/api/connections/custom", seen)
        r = await c.post(
            "/api/connections/custom",
            json={"kind": "mcp", "label": "Docs", "url": "https://mcp.example.com/mcp"},
        )
        assert probed.result == [r.json()["id"]]
    finally:
        await c.aclose()


async def test_list_names_the_agents_that_use_each_app(app, fake):
    """`used_by` names the owner's own agents per app (an AI employee by its chat title), never
    another owner's agent or the built-in Delegate agent, and an unused app gets []."""
    a = await _user(app, "a@example.com")
    b = await _user(app, "b@example.com")
    try:
        await a.post("/api/connections/composio", json={"app": "gmail"})
        await a.post("/api/connections/composio", json={"app": "app01"})
        async with app.state.sessionmaker() as s:
            owner_a = await s.scalar(select(User.id).where(User.email == "a@example.com"))
            owner_b = await s.scalar(select(User.id).where(User.email == "b@example.com"))
            mine = Project(owner_id=owner_a, title="Project title", prompt="", status="ready")
            plain = Project(owner_id=owner_a, title="Another helper", prompt="", status="ready")
            builtin = Project(owner_id=owner_a, kind="assistant", title="Delegate", prompt="")
            theirs = Project(owner_id=owner_b, title="Not yours", prompt="", status="ready")
            s.add_all([mine, plain, builtin, theirs])
            await s.flush()
            thread = AssistantThread(owner_id=owner_a, title="Chat title", agent_id=mine.id)
            s.add(thread)
            await s.flush()
            s.add(
                Employee(
                    project_id=mine.id,
                    owner_id=owner_a,
                    prd_version=1,
                    chat_thread_id=thread.id,
                )
            )
            s.add_all(
                [
                    AgentAppPermission(agent_id=p.id, app="gmail")
                    for p in (mine, plain, builtin, theirs)
                ]
            )
            mine_id, plain_id = mine.id, plain.id
            await s.commit()
        rows = {c["app"]: c for c in (await a.get("/api/connections")).json()["connections"]}
        assert rows["gmail"]["used_by"] == [
            {"agent_id": plain_id, "name": "Another helper"},
            {"agent_id": mine_id, "name": "Chat title"},
        ]
        assert rows["app01"]["used_by"] == []
        assert rows["gmail"]["logo_url"] == "https://logos.example/gmail.svg"
        assert rows["app01"]["logo_url"] is None
        assert (await b.get("/api/connections")).json()["connections"] == []
    finally:
        await a.aclose()
        await b.aclose()


async def test_list_still_answers_when_the_catalogue_fails(app, fake, monkeypatch):
    """Logos are cosmetic: a catalogue error leaves them out instead of failing the list."""
    a = await _user(app, "a@example.com")
    try:
        await a.post("/api/connections/composio", json={"app": "gmail"})

        async def broken(*_args, **_kw):
            raise ComposioError("down")

        monkeypatch.setattr(fake, "list_apps", broken)
        r = await a.get("/api/connections")
        assert r.status_code == 200
        assert r.json()["connections"][0]["logo_url"] is None
    finally:
        await a.aclose()
