"""/api/assistant: threads, messages, events, stop, and the hand-off to the builder.

The job runtime itself is covered in test_assistant_jobs; here `start_job` is replaced by a
fake that records its call and writes the job row, so the routes are tested on their own.
"""

from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select
from test_builder_loop import PW
from test_commit_before_response import ProbeOnResponse

from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import AssistantJob, AssistantMessage, AssistantThread
from zerolag.builder.models import Project
from zerolag.config import Settings


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={"zerolag_secret_key": SecretStr(Fernet.generate_key().decode())}
    )


class FakeRuntime:
    def __init__(self, app, monkeypatch) -> None:
        self.app = app
        self.calls: list[dict] = []
        self.refuse: str | None = None
        monkeypatch.setattr(jobs, "start_job", self.start_job)

    async def start_job(self, app, *, owner_id, thread_id, kind, messages, **kw) -> str:
        if self.refuse:
            raise jobs.JobRefused(self.refuse)
        self.calls.append(
            {"owner_id": owner_id, "thread_id": thread_id, "kind": kind, "messages": messages}
        )
        async with app.state.sessionmaker() as db:
            job = AssistantJob(
                thread_id=thread_id,
                owner_id=owner_id,
                agent_id="agt",
                kind=kind,
                model="m",
                max_steps=1,
                max_usd=Decimal(1),
                max_seconds=1,
                input_json="x",
            )
            db.add(job)
            await db.commit()
            return job.id

    async def finish(self, job_id: str, status: str = "done") -> None:
        async with self.app.state.sessionmaker() as db:
            job = await db.get(AssistantJob, job_id)
            job.status = status
            await db.commit()


@pytest.fixture
def rt(app, monkeypatch) -> FakeRuntime:
    return FakeRuntime(app, monkeypatch)


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _user(app, email: str = "a@example.com") -> httpx.AsyncClient:
    c = _client(app)
    assert (
        await c.post("/api/auth/signup", json={"email": email, "password": PW})
    ).status_code == 201
    return c


async def _post(app, thread_id: str, kind: str, body: dict, role: str = "assistant") -> str:
    async with app.state.sessionmaker() as db:
        mid = await jobs.post_message(db, app.state.settings, thread_id, kind, body, role=role)
        await db.commit()
        return mid


async def test_start_a_thread_then_read_it(app, rt):
    c = await _user(app)
    try:
        r = await c.post("/api/assistant/threads", json={"message": "Summarise my inbox"})
        assert r.status_code == 201
        tid, jid = r.json()["thread_id"], r.json()["job_id"]
        assert rt.calls[0]["kind"] == "assistant"
        assert rt.calls[0]["messages"] == [{"role": "user", "content": "Summarise my inbox"}]
        d = (await c.get(f"/api/assistant/threads/{tid}")).json()
        assert d["title"] == "Summarise my inbox"
        assert [(m["role"], m["kind"], m["body"]) for m in d["messages"]] == [
            ("user", "text", {"text": "Summarise my inbox"})
        ]
        assert d["job"] == {"id": jid, "status": "running", "steps": 0}
        listed = (await c.get("/api/assistant/threads")).json()["threads"]
        assert [(t["id"], t["active"]) for t in listed] == [(tid, True)]
        # bodies are encrypted at rest
        async with app.state.sessionmaker() as db:
            raw = await db.scalar(select(AssistantMessage.body_json))
        assert "Summarise" not in raw
    finally:
        await c.aclose()


async def test_a_running_job_refuses_a_new_message_until_it_ends(app, rt):
    c = await _user(app)
    try:
        r = (await c.post("/api/assistant/threads", json={"message": "one"})).json()
        r2 = await c.post(
            f"/api/assistant/threads/{r['thread_id']}/messages", json={"message": "two"}
        )
        assert r2.status_code == 409
        assert r2.json()["detail"] == "Wait for this job to finish or stop it."
        assert len(rt.calls) == 1
        await rt.finish(r["job_id"])
        r3 = await c.post(
            f"/api/assistant/threads/{r['thread_id']}/messages", json={"message": "two"}
        )
        assert r3.status_code == 200 and r3.json()["job_id"] != r["job_id"]
        # the refused message was not kept
        d = (await c.get(f"/api/assistant/threads/{r['thread_id']}")).json()
        assert [m["body"]["text"] for m in d["messages"]] == ["one", "two"]
    finally:
        await c.aclose()


async def test_later_jobs_get_the_earlier_messages_capped(app, rt):
    c = await _user(app)
    try:
        r = (await c.post("/api/assistant/threads", json={"message": "first"})).json()
        tid = r["thread_id"]
        await rt.finish(r["job_id"])
        await _post(app, tid, "result", {"text": "answer one"})
        await _post(app, tid, "plan", {"text": "plan " + "p" * 30_000})
        await _post(app, tid, "progress", {"text": "SECRET-PROGRESS"})
        await c.post(f"/api/assistant/threads/{tid}/messages", json={"message": "second"})
        content = rt.calls[-1]["messages"][0]["content"]
        assert content.endswith("second")
        assert "ppppp" in content
        assert "SECRET-PROGRESS" not in content
        earlier = content.split("---\n")[0]
        assert len(earlier) <= 20_000 + 200
        assert "answer one" not in earlier  # the oldest was cut by the cap
        r = (await c.post("/api/assistant/threads", json={"message": "x"})).json()
        await rt.finish(r["job_id"])
        await _post(app, r["thread_id"], "result", {"text": "answer one"})
        await c.post(f"/api/assistant/threads/{r['thread_id']}/messages", json={"message": "y"})
        assert "answer one" in rt.calls[-1]["messages"][0]["content"]
    finally:
        await c.aclose()


async def test_three_jobs_running_is_a_429_with_the_sentence_and_leaves_nothing(app, rt):
    c = await _user(app)
    try:
        rt.refuse = jobs.TOO_MANY_JOBS
        r = await c.post("/api/assistant/threads", json={"message": "hi"})
        assert r.status_code == 429
        assert r.json()["detail"] == "You already have 3 jobs running. Wait for one to finish."
        assert (await c.get("/api/assistant/threads")).json()["threads"] == []
        async with app.state.sessionmaker() as db:
            assert await db.scalar(select(func.count()).select_from(AssistantMessage)) == 0
    finally:
        await c.aclose()


async def test_events_after_a_message(app, rt):
    c = await _user(app)
    try:
        r = (await c.post("/api/assistant/threads", json={"message": "go"})).json()
        tid = r["thread_id"]
        first = (await c.get(f"/api/assistant/threads/{tid}")).json()["messages"][0]["id"]
        m2 = await _post(app, tid, "progress", {"text": "working"})
        m3 = await _post(app, tid, "result", {"text": "done"})
        ev = (await c.get(f"/api/assistant/threads/{tid}/events", params={"after": first})).json()
        assert [m["id"] for m in ev["messages"]] == [m2, m3]
        assert ev["job"]["id"] == r["job_id"]
        ev = (await c.get(f"/api/assistant/threads/{tid}/events", params={"after": m3})).json()
        assert ev["messages"] == []
        ev = (await c.get(f"/api/assistant/threads/{tid}/events")).json()
        assert len(ev["messages"]) == 3
    finally:
        await c.aclose()


async def test_stop_asks_the_job_to_stop(app, rt):
    c = await _user(app)
    try:
        r = (await c.post("/api/assistant/threads", json={"message": "go"})).json()
        assert (await c.post(f"/api/assistant/jobs/{r['job_id']}/stop", json={})).status_code == 204
        async with app.state.sessionmaker() as db:
            assert (await db.get(AssistantJob, r["job_id"])).stop_requested is True
    finally:
        await c.aclose()


async def test_other_owners_get_404s_and_nothing_changes(app, rt):
    a, b = await _user(app), await _user(app, "b@example.com")
    try:
        r = (await a.post("/api/assistant/threads", json={"message": "mine"})).json()
        tid, jid = r["thread_id"], r["job_id"]
        mid = await _post(app, tid, "employee", {"name": "N", "why": "w", "request": "do x"})
        assert (await b.get("/api/assistant/threads")).json()["threads"] == []
        for method, url in [
            ("GET", f"/api/assistant/threads/{tid}"),
            ("GET", f"/api/assistant/threads/{tid}/events"),
            ("POST", f"/api/assistant/threads/{tid}/messages"),
            ("POST", f"/api/assistant/jobs/{jid}/stop"),
            ("POST", f"/api/assistant/messages/{mid}/create-employee"),
        ]:
            resp = await b.request(method, url, json={"message": "x"})
            assert resp.status_code == 404, url
        async with app.state.sessionmaker() as db:
            assert (await db.get(AssistantJob, jid)).stop_requested is False
            assert await db.scalar(select(func.count()).select_from(Project)) == 0
        assert len(rt.calls) == 1
    finally:
        await a.aclose()
        await b.aclose()


async def test_session_only_tokens_are_refused(app, rt):
    c = await _user(app)
    try:
        token = (await c.post("/api/model-tokens", json={"name": "t"})).json()["secret"]
    except KeyError:
        token = "zlm_x"
    try:
        for headers in ({"Authorization": f"Bearer {token}"}, {"X-Api-Key": "x"}):
            for method, url in [
                ("GET", "/api/assistant/threads"),
                ("POST", "/api/assistant/threads"),
                ("POST", "/api/assistant/jobs/x/stop"),
                ("POST", "/api/assistant/messages/x/create-employee"),
            ]:
                r = await c.request(method, url, json={"message": "x"}, headers=headers)
                assert r.status_code == 403, (method, url, headers)
    finally:
        await c.aclose()


async def test_thread_and_job_are_stored_before_the_reply(app, rt):
    probed = ProbeOnResponse(app)
    c = _client(probed)
    assert (
        await c.post("/api/auth/signup", json={"email": "a@example.com", "password": PW})
    ).status_code == 201

    async def counts(_: bytes):
        async with app.state.sessionmaker() as s:
            return (
                await s.scalar(select(func.count()).select_from(AssistantThread)),
                await s.scalar(select(func.count()).select_from(AssistantJob)),
            )

    try:
        probed.arm("POST", "/api/assistant/threads", counts)
        assert (await c.post("/api/assistant/threads", json={"message": "hi"})).status_code == 201
        assert probed.result == (1, 1)
    finally:
        await c.aclose()
