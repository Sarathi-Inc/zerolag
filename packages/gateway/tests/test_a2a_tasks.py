"""A2A messages and tasks (ADR 0016 §4-5, §7; #206).

Real Postgres, a real Temporal test server and worker, the gateway; raw 2026 JSON-RPC
for every field, and the SDK's own client once. Only model and connector calls are fakes.
"""

import time
import uuid

import pytest

from .conftest import A2A_AUDIENCE, bearer, serve_a2a
from .test_runs import (
    TRIAGE,
    example,
    published,
    reminder_executors,
    stack,
    temporal,
    triage_models,
)

__all__ = ["temporal"]

V1 = {"A2A-Version": "1.0"}
TRIAGE_OUT = {"category": "billing", "ticket_filed": True}


def token(gw, *roles, **claims):
    return gw["issuer"].token(
        aud=A2A_AUDIENCE, realm_access={"roles": list(roles or ("member",))}, **claims
    )


def message(data=None, text=None, *, message_id=None, context_id=None, task_id=None):
    part = {"data": data} if data is not None else {"text": text}
    msg = {"messageId": message_id or uuid.uuid4().hex, "role": "ROLE_USER", "parts": [part]}
    if context_id:
        msg["contextId"] = context_id
    if task_id:
        msg["taskId"] = task_id
    return msg


async def rpc(gw, agent, method, params, credential=None):
    answered = await gw["client"].post(
        f"/a2a/agents/{agent}",
        json={"jsonrpc": "2.0", "id": 9, "method": method, "params": params},
        headers={**bearer(credential or token(gw)), **V1},
    )
    return answered


async def send(gw, agent, msg, credential=None, **config):
    answered = await rpc(gw, agent, "SendMessage",
                         {"message": msg, **({"configuration": config} if config else {})},
                         credential)  # fmt: skip
    assert answered.status_code == 200, answered.text
    return answered.json()


def served(gateway, **kw):
    return serve_a2a(gateway, **kw)


async def test_a_message_runs_the_agent_and_the_task_carries_its_result(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex:
        gw = served(gateway)
        answer = await send(gw, "support-triage", message(TRIAGE, context_id="conv-7"))
        task = answer["result"]["task"]
        assert task["status"]["state"] == "TASK_STATE_COMPLETED"
        assert task["contextId"] == "conv-7"
        [artifact] = task["artifacts"]
        assert artifact["parts"][0]["data"] == TRIAGE_OUT
        assert artifact["parts"][0]["mediaType"] == "application/json"
        assert task["status"]["message"]["role"] == "ROLE_AGENT"
        # The task is the run: REST sees it, as an A2A run, with its context.
        rest = await gw["client"].get(
            f"/v1/runs/{task['id']}", headers=bearer(gw["issuer"].token())
        )
        assert (rest.json()["status"], rest.json()["channel"]) == ("succeeded", "a2a")
        got = (await rpc(gw, "support-triage", "GetTask", {"id": task["id"]})).json()
        assert got["result"]["contextId"] == "conv-7"
        assert got["result"]["artifacts"][0]["parts"][0]["data"] == TRIAGE_OUT
        assert len(ex["models"].calls) == 1


async def test_plain_text_fills_an_input_of_one_string(gateway, temporal):
    """reply-approval's input is one string, `message`: a text part fills it."""
    await published(gateway, "reply-approval")
    executors = {"models": __import__("agent_engine").FakeModels(
        {"draft": {"reply": "Thanks, sorted."}})}  # fmt: skip
    async with stack(gateway, temporal, **executors) as ex:
        gw = served(gateway)
        answer = await send(gw, "reply-approval", message(text="My parcel is late"))
        task = answer["result"]["task"]
        assert task["status"]["state"] == "TASK_STATE_WORKING", answer  # waits for a person
        [call] = ex["models"].calls
        assert "My parcel is late" in str(call.input)  # the text became `message`


async def test_a_retried_message_joins_its_run_and_a_new_one_doesnt(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex:
        gw = served(gateway)
        first = await send(gw, "support-triage", message(TRIAGE, message_id="m-1"))
        again = await send(gw, "support-triage", message(TRIAGE, message_id="m-1"))
        other = await send(gw, "support-triage", message(TRIAGE, message_id="m-2"))
        bob = await send(gw, "support-triage", message(TRIAGE, message_id="m-1"),
                         token(gw, sub="bob"))  # fmt: skip
    ids = [a["result"]["task"]["id"] for a in (first, again, other, bob)]
    assert ids[0] == ids[1] and len(set(ids)) == 3
    assert len(ex["models"].calls) == 3


async def test_a_run_waiting_for_approval_is_working_never_input_required(gateway, temporal):
    await published(gateway, "invoice-reminders")
    ex = reminder_executors()
    async with stack(gateway, temporal, **ex):
        gw = served(gateway)
        task = (await send(gw, "invoice-reminders", message({"customer_id": "c_1"})))["result"][
            "task"
        ]
        assert task["status"]["state"] == "TASK_STATE_WORKING"
        said = task["status"]["message"]["parts"][0]["text"]
        assert said == "waiting on a finance_manager to approve it in the approvals inbox"
        assert "artifacts" not in task or task["artifacts"] == []
        assert ex["connectors"].calls_for("send") == []


async def test_a_slow_run_answers_working_and_get_task_follows_it(gateway, temporal):
    def slow(call):
        time.sleep(1.2)
        return {"category": "billing", "urgent": True}

    await published(gateway, "support-triage")
    async with stack(gateway, temporal, models=triage_models(slow)):
        gw = served(gateway, sync_seconds=0.2)
        started = time.monotonic()
        task = (await send(gw, "support-triage", message(TRIAGE)))["result"]["task"]
        assert time.monotonic() - started < 1.1
        assert task["status"]["state"] == "TASK_STATE_WORKING"
        for _ in range(60):
            got = (await rpc(gw, "support-triage", "GetTask", {"id": task["id"]})).json()["result"]
            if got["status"]["state"] != "TASK_STATE_WORKING":
                break
            time.sleep(0.1)
        assert got["status"]["state"] == "TASK_STATE_COMPLETED"
        # returnImmediately: at once, whatever the budget.
        gw["adapter"].sync_seconds = 30
        started = time.monotonic()
        quick = await send(gw, "support-triage", message(TRIAGE), returnImmediately=True)
        assert time.monotonic() - started < 1.0
        assert quick["result"]["task"]["status"]["state"] == "TASK_STATE_WORKING"


async def test_a_failed_run_is_a_failed_task_with_its_error(gateway, temporal):
    spec = example("support-triage")
    next(n for n in spec["workflow"]["nodes"] if n["id"] == "classify")["timeout_seconds"] = 1

    def slow(call):
        time.sleep(3)
        return {"category": "billing", "urgent": False}

    await published(gateway, "support-triage", spec=spec)
    async with stack(gateway, temporal, models=triage_models(slow)):
        gw = served(gateway)
        task = (await send(gw, "support-triage", message(TRIAGE)))["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_FAILED"
    assert task["metadata"]["error"]["code"] in ("timeout", "execution_timed_out")


@pytest.mark.parametrize(
    ("msg", "code"),
    [
        (
            message(text="hello"),
            -32005,
        ),  # text, but the input is two fields: ContentTypeNotSupported
        ({**message(TRIAGE), "parts": [{"data": TRIAGE}, {"text": "x"}]}, -32005),
        ({**message(TRIAGE), "parts": [{"url": "https://example.com/a.pdf"}]}, -32005),
        (message(TRIAGE, task_id="exec_x"), -32001),  # a task that isn't there: TaskNotFound
        (message({"message": "hi"}), -32602),  # the schema refuses it: InvalidParams
        (message(TRIAGE, message_id="x" * 151), -32602),
    ],
)
async def test_a_message_the_agent_cant_take_is_refused_and_starts_nothing(
    gateway, temporal, msg, code
):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex:
        gw = served(gateway)
        answer = await send(gw, "support-triage", msg)
    assert answer["error"]["code"] == code, answer
    assert ex["models"].calls == []


async def test_bad_input_says_which_field(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway)
        answer = await send(gw, "support-triage", message({"message": "hi"}))
    error = answer["error"]
    [info] = [d for d in error["data"] if d["@type"].endswith("google.rpc.ErrorInfo")]
    assert info["metadata"]["code"] == "invalid_input" and "customer_email" in error["message"]


async def test_admission_refusals_carry_the_canonical_error(gateway, temporal):
    await published(gateway, "support-triage", bind=False)
    async with stack(gateway, temporal) as ex:
        gw = served(gateway)
        answer = await send(gw, "support-triage", message(TRIAGE))
    assert answer["error"]["code"] == -32600
    info = answer["error"]["data"][0]  # A2A 1.0: a google.rpc.ErrorInfo first
    assert info["@type"].endswith("google.rpc.ErrorInfo")
    assert info["metadata"] == {
        "code": "connection_required",
        "message": answer["error"]["message"],
        "retryable": "false",  # ErrorInfo's metadata is strings
    }
    assert ex["models"].calls == []


async def test_a_task_is_only_its_callers_and_only_through_its_agent(gateway, temporal):
    await published(gateway, "support-triage")
    await published(gateway, "notes-search", bind=False)
    async with stack(gateway, temporal):
        gw = served(gateway)
        task = (await send(gw, "support-triage", message(TRIAGE)))["result"]["task"]
        for credential in (token(gw, sub="bob"), token(gw, organization=["globex"], sub="eve")):
            answered = await rpc(gw, "support-triage", "GetTask", {"id": task["id"]}, credential)
            if answered.status_code == 404:  # another tenant: not even the agent
                continue
            assert answered.json()["error"]["code"] == -32001  # TaskNotFound
        # Through another of the caller's agents: not found either.
        other = (await rpc(gw, "notes-search", "GetTask", {"id": task["id"]})).json()
        assert other["error"]["code"] == -32001
        operator = (await rpc(gw, "support-triage", "GetTask", {"id": task["id"]},
                              token(gw, "operator", sub="op"))).json()  # fmt: skip
        assert operator["result"]["id"] == task["id"]


async def test_a_message_to_an_agent_the_caller_cant_run_is_not_found(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex:
        gw = served(gateway)
        globex = token(gw, organization=["globex"], sub="eve")
        assert (await rpc(gw, "support-triage", "SendMessage",
                          {"message": message(TRIAGE)}, globex)).status_code == 404  # fmt: skip
        assert (await rpc(gw, "no-such-agent", "SendMessage",
                          {"message": message(TRIAGE)})).status_code == 404  # fmt: skip
    assert ex["models"].calls == []


async def test_the_sdks_own_client_sends_a_message(gateway, temporal):
    """A2A interop: the official client, reading our card, calling our endpoint."""
    import httpx
    from a2a.client.client import ClientConfig
    from a2a.client.client_factory import ClientFactory
    from a2a.types import Message, Part, Role, SendMessageRequest
    from google.protobuf import json_format, struct_pb2

    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=gw["app"]),
                                 headers=bearer(token(gw)))  # fmt: skip
        factory = ClientFactory(ClientConfig(httpx_client=http, streaming=False))
        client = await factory.create_from_url("http://gw/a2a/agents/support-triage")
        data = json_format.ParseDict(TRIAGE, struct_pb2.Value())
        request = SendMessageRequest(
            message=Message(
                message_id=uuid.uuid4().hex, role=Role.ROLE_USER, parts=[Part(data=data)]
            )
        )
        answers = [a async for a in client.send_message(request)]
        task = answers[-1].task
        from a2a.types import TaskState

        assert task.status.state == TaskState.TASK_STATE_COMPLETED
        assert json_format.MessageToDict(task.artifacts[0].parts[0].data) == TRIAGE_OUT
        await http.aclose()


async def test_an_a2a_request_is_traced_with_what_it_asked(gateway, temporal):
    """#208: the request's span names the A2A method and the agent, and the run's channel;
    an unknown method is 'unknown', never a caller's own string."""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from agent_telemetry import setup

    exporter = InMemorySpanExporter()
    setup("agent-builder-tests", exporter=exporter)
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway)
        task = (await send(gw, "support-triage", message(TRIAGE)))["result"]["task"]
        await rpc(gw, "support-triage", "GetTask", {"id": task["id"]})
        await rpc(gw, "support-triage", "DropTables; --", {})
        await gw["client"].get("/a2a/agents/support-triage/.well-known/agent-card.json",
                               headers=bearer(token(gw)))  # fmt: skip
    finished = [s for s in exporter.get_finished_spans() if "a2a.method" in s.attributes]
    # Named by template, never by ID (#38); the agent is an attribute.
    assert {s.name for s in finished} == {
        "POST /a2a/agents/{agent_id}",
        "GET /a2a/agents/{agent_id}/.well-known/agent-card.json",
    }
    assert all(s.attributes["http.route"].startswith("/a2a/agents/{agent_id}") for s in finished)
    spans = [s.attributes for s in finished]
    by_method = {a["a2a.method"]: a for a in spans}
    sent = by_method["SendMessage"]
    assert sent["agent.id"] == "support-triage" and sent["a2a.version"] == "1.0"
    assert sent["run.channel"] == "a2a" and sent["execution.id"] == task["id"]
    assert "GetTask" in by_method and "GetAgentCard" in by_method
    assert "unknown" in by_method and "DropTables; --" not in str(spans)


async def test_a_message_to_an_existing_task_is_unsupported(gateway, temporal):
    """No multi-turn: a run takes one input. (A task that isn't there is TaskNotFound.)"""
    await published(gateway, "support-triage")
    async with stack(gateway, temporal) as ex:
        gw = served(gateway)
        task = (await send(gw, "support-triage", message(TRIAGE)))["result"]["task"]
        more = await send(gw, "support-triage", message(TRIAGE, task_id=task["id"]))
        bob = await send(gw, "support-triage", message(TRIAGE, task_id=task["id"]),
                         token(gw, sub="bob"))  # fmt: skip
    assert more["error"]["code"] == -32004
    assert bob["error"]["code"] == -32001  # someone else's task: not there, for bob
    assert len(ex["models"].calls) == 1
