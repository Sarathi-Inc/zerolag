"""The Test tab chats as user "preview" when the plan has memory, and can clear that memory."""

import httpx
import pytest
from agents.native_helpers import _close_native, settings  # noqa: F401  (fixtures)
from sqlalchemy import select
from test_runtime_preview import _login, _ready_project, agents  # noqa: F401

from zerolag.builder.models import PrdVersion
from zerolag.runtime import preview


async def _with_memory(app, pid: str) -> None:
    async with app.state.sessionmaker() as s:
        row = await s.scalar(select(PrdVersion).where(PrdVersion.project_id == pid))
        row.data = {**row.data, "memory": {"remember": ["preferences"], "retentionDays": None}}
        await s.commit()


@pytest.fixture
def calls(monkeypatch):
    seen: list[dict] = []

    async def fake(app, name, key, method, path, body=None, headers=None):
        seen.append({"method": method, "path": path, "headers": headers})
        if method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(201, json={"conversation_id": "c1", "output": "hi"})

    monkeypatch.setattr(preview.agents, "call_agent", fake)
    return seen


async def _start(app, upstream_mock, memory: bool):
    from test_generate_runner import Upstream

    Upstream(upstream_mock)
    c, owner = await _login(app)
    pid, _ = await _ready_project(app, owner)
    if memory:
        await _with_memory(app, pid)
    assert (await c.post(f"/api/projects/{pid}/preview", json={})).status_code == 200
    return c, pid


@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("memory", [True, False])
async def test_messages_carry_the_preview_user_only_with_memory(
    app,
    upstream_mock,
    calls,
    memory,
):
    c, pid = await _start(app, upstream_mock, memory)
    await c.post(f"/api/projects/{pid}/preview/conversations", json={})
    await c.post(f"/api/projects/{pid}/preview/conversations/c1/messages", json={"message": "hi"})
    expected = {"X-User-Id": "preview"} if memory else None
    assert [x["headers"] for x in calls] == [expected, expected]
    await c.aclose()


@pytest.mark.usefixtures("agents")
async def test_clear_memory_deletes_the_preview_user(app, upstream_mock, calls):
    c, pid = await _start(app, upstream_mock, True)
    r = await c.delete(f"/api/projects/{pid}/preview/memory")
    assert r.status_code == 204
    assert [(x["method"], x["path"]) for x in calls] == [("DELETE", "/v1/users/preview")]
    other, _ = await _login(app)
    assert (await other.delete(f"/api/projects/{pid}/preview/memory")).status_code == 404
    await c.aclose()
    await other.aclose()


@pytest.mark.usefixtures("agents")
@pytest.mark.parametrize("memory", [True, False])
async def test_run_details_carry_the_preview_user_only_with_memory(
    app, upstream_mock, calls, memory
):
    c, pid = await _start(app, upstream_mock, memory)
    await c.get(f"/api/projects/{pid}/preview/runs/run_1")
    expected = {"X-User-Id": "preview"} if memory else None
    assert [(x["method"], x["path"], x["headers"]) for x in calls] == [
        ("GET", "/v1/runs/run_1", expected)
    ]
    await c.aclose()
