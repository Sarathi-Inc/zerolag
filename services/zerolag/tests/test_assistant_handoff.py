"""Hand-off from the Assistant to the builder: create-employee is idempotent and starts
a builder project whose first message is the request."""

import asyncio

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select
from test_builder_loop import PW, Script, _msg, text

from zerolag.assistant import handoff
from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantMessage, AssistantThread
from zerolag.builder.models import Project
from zerolag.config import Settings

REQUEST = "Every morning, summarise my unread emails and send me the summary."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _user(app, email: str = "a@example.com") -> tuple[httpx.AsyncClient, str]:
    c = _client(app)
    r = await c.post("/api/auth/signup", json={"email": email, "password": PW})
    assert r.status_code == 201
    return c, r.json()["id"]


async def _proposal(app, owner_id: str, request: str = REQUEST) -> str:
    async with app.state.sessionmaker() as db:
        thread = AssistantThread(owner_id=owner_id, title="t")
        db.add(thread)
        await db.flush()
        ctx = jobs.JobContext(app, "asj_x", owner_id, thread.id, "agt", "assistant")

        async def post(kind, body):
            mid = await jobs.post_message(db, app.state.settings, thread.id, kind, body)
            await db.commit()
            return mid

        ctx.post = post  # type: ignore[method-assign]
        return await handoff.propose_employee(ctx, " Inbox digest ", "It recurs", f" {request} ")


async def test_propose_posts_an_employee_message(app):
    c, uid = await _user(app)
    try:
        mid = await _proposal(app, uid)
        async with app.state.sessionmaker() as db:
            row = await db.get(AssistantMessage, mid)
        assert row.kind == "employee"
        assert jobs.unseal(row.body_json, app.state.settings) == {
            "name": "Inbox digest",
            "why": "It recurs",
            "request": REQUEST,
        }
    finally:
        await c.aclose()


async def test_create_employee_starts_a_builder_project_with_the_request(app, upstream_mock):
    script = Script(upstream_mock, _msg([text("Which inbox?")], "end_turn"))
    c, uid = await _user(app)
    try:
        mid = await _proposal(app, uid)
        r = await c.post(f"/api/assistant/messages/{mid}/create-employee", json={})
        assert r.status_code == 200
        pid = r.json()["project_id"]
        p = (await c.get(f"/api/projects/{pid}")).json()
        assert p["prompt"] == REQUEST and p["title"].startswith("Every morning")
        assert p["messages"][0]["role"] == "user" and p["messages"][0]["text"] == REQUEST
        assert REQUEST in str(script.bodies[0]["messages"])
        # the id is stored on the message, as the Studio reads it
        d = None
        async with app.state.sessionmaker() as db:
            row = await db.get(AssistantMessage, mid)
            d = jobs.unseal(row.body_json, app.state.settings)
        assert d["project_id"] == pid
    finally:
        await c.aclose()


async def test_second_and_concurrent_clicks_make_one_project(app, upstream_mock):
    Script(upstream_mock, _msg([text("Which inbox?")], "end_turn"))
    c, uid = await _user(app)
    try:
        mid = await _proposal(app, uid)
        url = f"/api/assistant/messages/{mid}/create-employee"
        rs = await asyncio.gather(*[c.post(url, json={}) for _ in range(4)])
        ids = {r.json()["project_id"] for r in rs}
        assert all(r.status_code == 200 for r in rs) and len(ids) == 1
        again = await c.post(url, json={})
        assert again.json()["project_id"] in ids
        async with app.state.sessionmaker() as db:
            assert await db.scalar(select(func.count()).select_from(Project)) == 1
    finally:
        await c.aclose()


async def test_only_employee_messages_can_be_handed_off(app):
    c, uid = await _user(app)
    try:
        async with app.state.sessionmaker() as db:
            thread = AssistantThread(owner_id=uid)
            db.add(thread)
            await db.flush()
            mid = await jobs.post_message(
                db, app.state.settings, thread.id, "result", {"text": "x"}
            )
            await db.commit()
        r = await c.post(f"/api/assistant/messages/{mid}/create-employee", json={})
        assert r.status_code == 404
    finally:
        await c.aclose()
