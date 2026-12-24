"""The MCP and A2A task surfaces of a task agent inside Zerolag: a port of
`templates/task/tests/test_mcp_a2a.py`, through the served app (as test_api); the A2A streams go through the public proxy and the
native router (`proxied`). They share the
REST layer's logic (`agents.task.service`), so these tests cover the mapping, not the rules
again."""

import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from agents.fakes import tool_use, wants
from agents.task.served import AUTH, BATCH, bare_task, proxied, served
from agents.task.test_research import finish, search

HOOK = "https://hooks.example.com/hook"
V1 = {"A2A-Version": "1.0"}
REPORT = "# Report\n\nShop 0 is fairest."


@asynccontextmanager
async def mcp_session(s):
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=s.app), base_url="http://agent.test", headers=AUTH
    )
    async with http, Client(streamable_http_client("http://agent.test/mcp", http_client=http)) as c:
        yield c


def rpc(method, params, id_=1):
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params}


def message(text=None, data=None):
    parts = []
    if text is not None:
        parts.append({"kind": "text", "text": text})
    if data is not None:
        parts.append({"kind": "data", "data": data})
    return {"role": "user", "messageId": "m-1", "parts": parts}


async def call(s, method, params, headers=None):
    r = await s.client.post("/a2a", json=rpc(method, params), headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


async def stream(s, method, params):
    out = []
    async with s.client.stream("POST", "/a2a", json=rpc(method, params)) as r:
        assert r.status_code == 200
        async for line in r.aiter_lines():
            if line.startswith("data:"):
                out.append(json.loads(line[5:])["result"])
    return out


async def _card(s):
    """The card, asked for without the key (it is public)."""
    async with httpx2.AsyncClient(base_url=str(s.client.base_url)) as bare:
        return await bare.get("/.well-known/agent-card.json")


# ---- MCP


async def test_mcp_start_get_cancel(running):
    async with (
        served(running, [search("shop 0"), finish(REPORT)]) as s,
        mcp_session(s) as mcp,
    ):
        tools = (await mcp.list_tools()).tools
        started = await mcp.call_tool("start_task", {"input": "Compare refund policies."})
        task_id = started.structured_content["task_id"]
        assert started.structured_content["status"] in ("queued", "running")
        await s.done(task_id)
        got = await mcp.call_tool("get_task", {"task_id": task_id})
        assert got.structured_content == await s.get(task_id)
        assert got.structured_content["result"] == REPORT
        # cancelling an ended task changes nothing
        again = await mcp.call_tool("cancel_task", {"task_id": task_id})
        assert again.structured_content["status"] == "succeeded"
        # errors are plain sentences, as REST
        missing = await mcp.call_tool("get_task", {"task_id": "task_nope"})
        assert missing.is_error and s.messages.TASK_NOT_FOUND in missing.content[0].text
        bad = await mcp.call_tool("start_task", {})
        assert bad.is_error and s.messages.NEEDS_INPUT in bad.content[0].text
        queued = await bare_task(s.store)
        cancelled = await mcp.call_tool("cancel_task", {"task_id": queued.id})
        assert cancelled.structured_content["status"] == "cancelled"
        assert cancelled.structured_content["error"] == s.messages.CANCELLED
    assert [t.name for t in tools] == ["start_task", "get_task", "cancel_task"]


async def test_mcp_batch_and_needs_key(running):
    async with served(running, [], task=BATCH) as s:
        r = await s.client.post("/mcp", json=rpc("ping", {}), headers={"Authorization": "x"})
        assert r.status_code == 401
        async with mcp_session(s) as mcp:
            bad = await mcp.call_tool("start_task", {"input": "x"})
            assert bad.is_error and s.messages.NEEDS_ITEMS in bad.content[0].text
            ok = await mcp.call_tool("start_task", {"items": ["a"], "instruction": "Find it."})
            assert not ok.is_error
            assert (await s.get(ok.structured_content["task_id"]))["shape"] == "batch"


# ---- A2A


async def test_a2a_card_capabilities(running):
    async with served(running) as s:
        r = await _card(s)
    card = r.json()
    assert r.status_code == 200
    assert card["capabilities"]["streaming"] is True
    assert card["capabilities"]["pushNotifications"] is True
    assert card["securitySchemes"]["bearer"]["scheme"] == "bearer"
    assert card["skills"][0]["id"] == "task"
    assert card["defaultInputModes"] == ["text/plain", "application/json"]
    assert card["supportedInterfaces"][0]["url"] == str(s.client.base_url).rstrip("/") + "/a2a"


async def test_a2a_card_names_the_public_url(running):
    async with served(running, public_url="https://api.zerolag.test/agents/shop") as s:
        card = (await _card(s)).json()
    assert card["supportedInterfaces"][0]["url"] == "https://api.zerolag.test/agents/shop/a2a"


async def test_a2a_json_output_card(running):
    async with served(running, output={"format": "json"}) as s:
        card = (await _card(s)).json()
    assert card["defaultOutputModes"] == ["application/json"]


async def test_a2a_needs_the_key(running):
    async with served(running) as s:
        r = await s.client.post(
            "/a2a",
            json=rpc("message/send", {"message": message("hi")}),
            headers={"Authorization": "x"},
        )
    assert r.status_code == 401


async def test_a2a_send_then_get_completed(running):
    async with served(running, [search("shop 0"), finish(REPORT)]) as s:
        sent = await call(s, "message/send", {"message": message("Compare refund policies.")})
        task = sent["result"]
        assert task["kind"] == "task"
        assert task["status"]["state"] in ("submitted", "working")  # returned at once
        assert "artifacts" not in task
        await s.done(task["id"])
        got = (await call(s, "tasks/get", {"id": task["id"]}))["result"]
        assert got["id"] == task["id"] and got["status"]["state"] == "completed"
        assert got["artifacts"][0]["parts"] == [{"kind": "text", "text": REPORT}]
        missing = await call(s, "tasks/get", {"id": "task_nope"})
        assert "error" in missing


async def test_a2a_json_and_batch_results_are_data_parts(running):
    results = [wants(tool_use("finish", {"result": f"r{i}"})) for i in range(2)]
    async with served(running, results, task=BATCH) as s:
        sent = await call(
            s, "message/send", {"message": message("Find it.", {"items": ["a", "b"]})}
        )
        tid = sent["result"]["id"]
        await s.done(tid)
        got = (await call(s, "tasks/get", {"id": tid}))["result"]
        assert got["status"]["state"] == "completed"
        part = got["artifacts"][0]["parts"][0]
        assert part["kind"] == "data" and part["data"]["items"] == 2
        assert (await s.get(tid))["shape"] == "batch"
        bad = await call(s, "message/send", {"message": message("just text")})
        assert s.messages.NEEDS_ITEMS in bad["error"]["message"]


async def test_a2a_stream_events(running):
    """Streamed through the public proxy and the native router."""
    async with proxied(running, [search("shop 0"), finish(REPORT)]) as s:
        events = await stream(s, "message/stream", {"message": message("Compare policies.")})
    kinds = [e["kind"] for e in events]
    assert kinds[0] == "task"
    statuses = [e for e in events if e["kind"] == "status-update"]
    artifacts = [e for e in events if e["kind"] == "artifact-update"]
    assert statuses[-1]["final"] is True and statuses[-1]["status"]["state"] == "completed"
    assert [e["final"] for e in statuses[:-1]] == [False] * (len(statuses) - 1)
    assert artifacts[-1]["artifact"]["parts"] == [{"kind": "text", "text": REPORT}]
    assert kinds.index("artifact-update") < len(kinds) - 1  # the artifact comes before the end
    assert events[-1] is statuses[-1]
    assert len({e.get("taskId", e.get("id")) for e in events}) == 1


async def test_a2a_subscribe_to_a_running_task(running):
    async with proxied(running, [search("shop 0"), {**finish(REPORT), "delay": 0.5}]) as s:
        task = await s.create({"input": "Compare policies."})
        events = await stream(s, "tasks/resubscribe", {"id": task["id"]})
    assert events[0]["kind"] == "task" and events[0]["id"] == task["id"]
    assert events[-1]["kind"] == "status-update" and events[-1]["final"] is True
    assert events[-1]["status"]["state"] == "completed"


async def test_a2a_status_mapping(running):
    expected = {
        "queued": "submitted",
        "running": "working",
        "succeeded": "completed",
        "failed": "failed",
        "stopped": "failed",
        "interrupted": "failed",
        "cancelled": "canceled",
    }
    async with served(running) as s:
        for ours, theirs in expected.items():
            task = await bare_task(s.store)
            if ours != "queued":
                await s.store.set_status(task.id, ours, error="It went wrong.", result="out")
            got = (await call(s, "tasks/get", {"id": task.id}))["result"]
            assert got["status"]["state"] == theirs, ours
            if ours in ("failed", "stopped", "interrupted", "cancelled"):
                text = got["status"]["message"]["parts"][0]["text"]
                assert text == "It went wrong."
            if ours in ("succeeded", "failed", "stopped", "cancelled", "interrupted"):
                assert got["artifacts"][0]["parts"][0]["text"] == "out" or ours == "cancelled"
            else:
                assert "artifacts" not in got


async def test_a2a_cancel(running):
    async with served(running) as s:
        task = await bare_task(s.store)
        got = (await call(s, "tasks/cancel", {"id": task.id}))["result"]
        assert got["status"]["state"] == "canceled"
        assert (await s.get(task.id))["status"] == "cancelled"
        assert "error" in await call(s, "tasks/cancel", {"id": "task_nope"})


async def test_a2a_push_config_validates_url(running):
    async with served(running, [search("x"), finish(REPORT)]) as s:
        task = await bare_task(s.store)

        def set_(url, **kw):
            return call(
                s,
                "tasks/pushNotificationConfig/set",
                {"taskId": task.id, "pushNotificationConfig": {"url": url, **kw}},
            )

        bad = await set_("http://hooks.example.com/hook")
        assert s.messages.BAD_WEBHOOK_URL in bad["error"]["message"]
        assert (await s.store.get(task.id)).webhook_url is None
        ok = await set_(HOOK, token="t-1")
        assert ok["result"]["pushNotificationConfig"]["url"] == HOOK
        assert "t-1" not in json.dumps(ok)  # the token isn't stored or echoed
        assert (await s.store.get(task.id)).webhook_url == HOOK
        got = await call(s, "tasks/pushNotificationConfig/get", {"id": task.id})
        assert got["result"]["pushNotificationConfig"]["url"] == HOOK
        # in message/send's configuration the same check applies, before any task exists
        before = await s.store.count()
        refused = await call(
            s,
            "message/send",
            {
                "message": message("Compare."),
                "configuration": {"pushNotificationConfig": {"url": "http://x.example/h"}},
            },
        )
        assert s.messages.BAD_WEBHOOK_URL in refused["error"]["message"]
        assert await s.store.count() == before
        sent = await call(
            s,
            "message/send",
            {
                "message": message("Compare."),
                "configuration": {"pushNotificationConfig": {"url": HOOK}},
            },
        )
        assert (await s.store.get(sent["result"]["id"])).webhook_url == HOOK


async def test_a2a_push_config_on_an_ended_task_is_refused(running):
    async with served(running) as s:
        task = await bare_task(s.store)
        await s.store.set_status(task.id, "succeeded", result="r")
        r = await call(
            s,
            "tasks/pushNotificationConfig/set",
            {"taskId": task.id, "pushNotificationConfig": {"url": HOOK}},
        )
        assert s.messages.TASK_ENDED in r["error"]["message"]


async def test_a2a_push_config_needs_a_secret(running):
    async with served(running, webhook_secret=None) as s:
        task = await bare_task(s.store)
        r = await call(
            s,
            "tasks/pushNotificationConfig/set",
            {"taskId": task.id, "pushNotificationConfig": {"url": HOOK}},
        )
        assert s.messages.NO_WEBHOOK_SECRET in r["error"]["message"]


def test_no_dbos_import():
    app = Path(__file__).resolve().parents[3] / "zerolag" / "agents" / "task"
    for name in ("mcp_server.py", "a2a.py", "service.py", "api.py", "events_api.py"):
        assert "dbos" not in (app / name).read_text()


# ---- bounds and plain errors


async def test_text_is_bounded_on_every_surface(running):
    big = "x" * (2 * 1024 * 1024 + 10)  # under REST's body cap, over the text bound
    async with served(running) as s:
        m = s.messages
        r = await s.client.post("/v1/tasks", json={"input": big})
        assert (r.status_code, r.json()["detail"]) == (400, m.TEXT_TOO_LARGE)
        r = await s.client.post("/v1/tasks", json={"input": "q", "instruction": big})
        assert (r.status_code, r.json()["detail"]) == (400, m.TEXT_TOO_LARGE)
        async with mcp_session(s) as mcp:
            bad = await mcp.call_tool("start_task", {"input": big})
            assert bad.is_error and m.TEXT_TOO_LARGE in bad.content[0].text
        sent = await call(s, "message/send", {"message": message(big)})
        assert m.TEXT_TOO_LARGE in sent["error"]["message"]
        assert await s.store.count() == 0


async def test_a2a_errors_are_plain_sentences(running):
    async with served(running) as s:
        task = await bare_task(s.store)
        store = s.state.store
        real = store.get

        async def broken(*args, **kwargs):
            raise RuntimeError("secret-db-detail")

        store.get = broken
        try:
            got = await call(s, "tasks/get", {"id": task.id})
            sub = await _raw_stream(s, "tasks/resubscribe", {"id": task.id})
            listed = await call(s, "tasks/list", {})
        finally:
            store.get = real
        assert got["error"]["message"] == s.messages.UNEXPECTED
        assert "secret-db-detail" not in json.dumps([got, sub, listed])
        # a store failure after the first event of a stream
        store.events_after = broken
        events = await _raw_stream(s, "tasks/resubscribe", {"id": task.id})
        assert "secret-db-detail" not in events
        assert s.messages.UNEXPECTED in events


async def _raw_stream(s, method, params):
    out = ""
    async with s.client.stream("POST", "/a2a", json=rpc(method, params)) as r:
        async for line in r.aiter_lines():
            out += line
    return out


async def test_a2a_unknown_task_says_so(running):
    async with served(running) as s:
        for method in ("tasks/get", "tasks/cancel"):
            r = await call(s, method, {"id": "task_nope"})
            assert r["error"]["message"] == s.messages.TASK_NOT_FOUND


async def test_a2a_v1_binding_round_trip(running):
    async with served(running, [search("shop 0"), finish(REPORT)]) as s:
        msg = {"messageId": "m-1", "role": "ROLE_USER", "parts": [{"text": "Compare."}]}
        sent = await call(s, "SendMessage", {"message": msg}, V1)
        assert "result" in sent, sent
        task = sent["result"]["task"]
        assert task["status"]["state"] in ("TASK_STATE_SUBMITTED", "TASK_STATE_WORKING")
        await s.done(task["id"])
        got = (await call(s, "GetTask", {"id": task["id"]}, V1))["result"]
        assert got["status"]["state"] == "TASK_STATE_COMPLETED"
        assert got["artifacts"][0]["parts"][0]["text"] == REPORT


async def test_a2a_list_failed_includes_stopped_and_interrupted(running):
    async with served(running) as s:
        ids = {}
        for status in ("succeeded", "failed", "stopped", "interrupted", "cancelled"):
            task = await bare_task(s.store)
            await s.store.set_status(task.id, status, error="It went wrong.")
            ids[status] = task.id
        listed = await call(s, "ListTasks", {"status": "TASK_STATE_FAILED"}, V1)
        got = {t["id"] for t in listed["result"]["tasks"]}
        assert got == {ids["failed"], ids["stopped"], ids["interrupted"]}
