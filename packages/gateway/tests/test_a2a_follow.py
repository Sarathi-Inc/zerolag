"""A2A cancelling, listing and streaming (ADR 0016 §6, #207).

Real Postgres, a real Temporal test server and worker, the gateway; raw JSON-RPC and SSE
for every field, and the SDK's own client for a stream. Only model and connector calls
are fakes.
"""

import json
import time
import uuid

import pytest

from agent_gateway import a2a_tasks

from .test_a2a_tasks import TRIAGE, message, rpc, send, served, token
from .test_runs import published, reminder_executors, stack, temporal, triage_models

__all__ = ["temporal"]


@pytest.fixture(autouse=True)
def quick_streams(monkeypatch):
    monkeypatch.setattr(a2a_tasks, "STREAM_POLL_SECONDS", 0.1)


def slow_models(seconds=1.0):
    def slow(call):
        time.sleep(seconds)
        return {"category": "billing", "urgent": True}

    return triage_models(slow)


async def sse(gw, agent, method, params, credential=None):
    """A streaming call's events, as the client reads them."""
    from .test_a2a_tasks import V1, bearer

    events = []
    async with gw["client"].stream(
        "POST",
        f"/a2a/agents/{agent}",
        json={"jsonrpc": "2.0", "id": 3, "method": method, "params": params},
        headers={**bearer(credential or token(gw)), **V1, "Accept": "text/event-stream"},
    ) as answered:
        assert answered.status_code == 200
        if not answered.headers["content-type"].startswith("text/event-stream"):
            # Refused before streaming began: a plain JSON-RPC error, not an event.
            return [json.loads(await answered.aread())]
        async for line in answered.aiter_lines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:]))
    return events


# --- CancelTask --------------------------------------------------------------------------


async def test_a_waiting_task_is_cancelled_and_its_action_never_happens(gateway, temporal):
    await published(gateway, "invoice-reminders")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex):
        gw = served(gateway)
        task = (await send(gw, "invoice-reminders", message({"customer_id": "c_1"})))["result"][
            "task"
        ]
        assert task["status"]["state"] == "TASK_STATE_WORKING"
        done = (await rpc(gw, "invoice-reminders", "CancelTask", {"id": task["id"]})).json()
        assert done["result"]["status"]["state"] == "TASK_STATE_CANCELED", done
        again = (await rpc(gw, "invoice-reminders", "CancelTask", {"id": task["id"]})).json()
        assert again["error"]["code"] == -32002  # TaskNotCancelable: it ended
        assert ex["connectors"].calls_for("send") == []


async def test_someone_elses_task_cant_be_cancelled_or_seen(gateway, temporal):
    await published(gateway, "invoice-reminders")
    async with stack(gateway, temporal, **reminder_executors()):
        gw = served(gateway)
        task = (await send(gw, "invoice-reminders", message({"customer_id": "c_1"})))["result"][
            "task"
        ]
        bob = (await rpc(gw, "invoice-reminders", "CancelTask", {"id": task["id"]},
                         token(gw, sub="bob"))).json()  # fmt: skip
        assert bob["error"]["code"] == -32001  # TaskNotFound, not "not yours"
        still = (await rpc(gw, "invoice-reminders", "GetTask", {"id": task["id"]})).json()
        assert still["result"]["status"]["state"] == "TASK_STATE_WORKING"
        op = (await rpc(gw, "invoice-reminders", "CancelTask", {"id": task["id"]},
                        token(gw, "operator", sub="op"))).json()  # fmt: skip
        assert op["result"]["status"]["state"] == "TASK_STATE_CANCELED"


# --- ListTasks ---------------------------------------------------------------------------


async def test_list_tasks_is_this_agents_callers_tasks_newest_first_by_page(gateway, temporal):
    await published(gateway, "support-triage")
    await published(gateway, "reply-approval")
    async with stack(gateway, temporal):
        gw = served(gateway)
        mine = []
        for i in range(3):
            answer = await send(gw, "support-triage", message(TRIAGE, context_id=f"c{i}"))
            mine.append(answer["result"]["task"]["id"])
        await send(gw, "support-triage", message(TRIAGE), token(gw, sub="bob"))  # not mine
        await send(gw, "reply-approval", message(text="hi"))  # another agent's
        first = (await rpc(gw, "support-triage", "ListTasks", {"pageSize": 2})).json()["result"]
        assert [t["id"] for t in first["tasks"]] == mine[::-1][:2]
        assert first["nextPageToken"] and "artifacts" not in first["tasks"][0]
        page = {"pageSize": 2, "pageToken": first["nextPageToken"]}
        rest = (await rpc(gw, "support-triage", "ListTasks", page)).json()["result"]
        assert [t["id"] for t in rest["tasks"]] == [mine[0]]
        by_context = (await rpc(gw, "support-triage", "ListTasks", {"contextId": "c1"})).json()
        assert [t["id"] for t in by_context["result"]["tasks"]] == [mine[1]]
        with_results = (await rpc(gw, "support-triage", "ListTasks",
                                  {"pageSize": 1, "includeArtifacts": True})).json()  # fmt: skip
        assert with_results["result"]["tasks"][0]["artifacts"][0]["parts"][0]["data"]["category"]
        done = (await rpc(gw, "support-triage", "ListTasks",
                          {"status": "TASK_STATE_COMPLETED"})).json()["result"]  # fmt: skip
        assert len(done["tasks"]) == 3
        working = (await rpc(gw, "support-triage", "ListTasks",
                             {"status": "TASK_STATE_WORKING"})).json()["result"]  # fmt: skip
        assert working.get("tasks", []) == []
        bad = (await rpc(gw, "support-triage", "ListTasks", {"pageSize": 101})).json()
        assert bad["error"]["code"] == -32602


# --- streaming ---------------------------------------------------------------------------


async def test_a_streamed_message_gives_the_task_then_its_changes_then_its_result(
    gateway, temporal
):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=slow_models()):
        gw = served(gateway)
        events = await sse(
            gw, "support-triage", "SendStreamingMessage", {"message": message(TRIAGE)}
        )
    results = [e["result"] for e in events]
    assert "task" in results[0]  # the task first, as A2A says
    assert results[0]["task"]["status"]["state"] == "TASK_STATE_WORKING"
    [artifact] = [r["artifactUpdate"] for r in results if "artifactUpdate" in r]
    assert artifact["artifact"]["parts"][0]["data"]["category"] == "billing"
    assert results[-1]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"


async def test_subscribing_follows_a_task_still_going_and_refuses_one_that_ended(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=slow_models()):
        gw = served(gateway)
        task = (await send(gw, "support-triage", message(TRIAGE), returnImmediately=True))[
            "result"
        ]["task"]
        events = await sse(gw, "support-triage", "SubscribeToTask", {"id": task["id"]})
        assert events[0]["result"]["task"]["id"] == task["id"]
        assert events[-1]["result"]["statusUpdate"]["status"]["state"] == "TASK_STATE_COMPLETED"
        ended = await sse(gw, "support-triage", "SubscribeToTask", {"id": task["id"]})
        assert ended[0]["error"]["code"] == -32004  # UnsupportedOperation: nothing more
        bob = await sse(gw, "support-triage", "SubscribeToTask", {"id": "exec_nope"},
                        token(gw, sub="bob"))  # fmt: skip
        assert bob[0]["error"]["code"] == -32001


async def test_the_sdks_client_streams_a_message(gateway, temporal):
    import httpx
    from a2a.client.client import ClientConfig
    from a2a.client.client_factory import ClientFactory
    from a2a.types import Message, Part, Role, SendMessageRequest, TaskState
    from google.protobuf import json_format, struct_pb2

    from .test_a2a_tasks import bearer

    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=slow_models(0.5)):
        gw = served(gateway)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=gw["app"]),
                                 headers=bearer(token(gw)), timeout=30)  # fmt: skip
        client = await ClientFactory(
            ClientConfig(httpx_client=http, streaming=True)
        ).create_from_url("http://gw/a2a/agents/support-triage")
        data = json_format.ParseDict(TRIAGE, struct_pb2.Value())
        request = SendMessageRequest(message=Message(
            message_id=uuid.uuid4().hex, role=Role.ROLE_USER, parts=[Part(data=data)]))  # fmt: skip
        kinds, last = [], None
        async for event in client.send_message(request):
            kinds.append(event.WhichOneof("payload"))
            last = event
        await http.aclose()
    assert kinds[0] == "task" and "artifact_update" in kinds
    assert last.status_update.status.state == TaskState.TASK_STATE_COMPLETED


# --- no push, no extended card --------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "params", "code"),
    [
        ("CreateTaskPushNotificationConfig", {"taskId": "x", "url": "https://h.example/p"}, -32003),
        ("ListTaskPushNotificationConfigs", {"taskId": "x"}, -32003),
        ("GetExtendedAgentCard", {}, -32004),  # not declared: UnsupportedOperation
    ],
)
async def test_what_isnt_offered_says_so(gateway, temporal, method, params, code):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway)
        answered = (await rpc(gw, "support-triage", method, params)).json()
    assert answered["error"]["code"] == code, answered
