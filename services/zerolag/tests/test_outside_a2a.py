"""Outside access, plan 2: an AI employee as an A2A agent at `/employees/<slug>/a2a`, and its
public card at `/employees/<slug>/.well-known/agent-card.json`.

The real app over an httpx ASGI transport; JSON-RPC posts as the task template's tests send
them (1.0 with the `A2A-Version` header, 0.3 without).
"""

# ruff: noqa: F401, F811

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from conftest import TEST_DB_URL
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_assistant_brain import PLAN, Script
from test_employees import _employee
from test_memory_jobs import FINAL, _owner
from test_outside_routes import (
    BAD_KEY,
    FAST,
    NO_TASK,
    NOT_FOUND,
    _assert_public_headers,
    _auth,
    _base,
    _new_key,
    outside_employee_key,
)
from test_outside_trust import KB_PLAN, _write

from zerolag.assistant import runtime as jobs
from zerolag.config import Settings
from zerolag.outside import keys
from zerolag.outside.a2a import a2a_task
from zerolag.outside.intake import BAD_INPUT
from zerolag.outside.models import EmployeeTask
from zerolag.outside.routes import BAD_IDEMPOTENCY_KEY

DBOS_DB = "zerolag_dbos_test_outside_a2a"
DBOS_URL = make_url(TEST_DB_URL).set(database=DBOS_DB, drivername="postgresql")
V1 = {"A2A-Version": "1.0"}
HOOK = "https://hooks.example.com/zerolag"
DATA = {"n": 1, "nested": {"xs": [2, 2.5]}}
MORE_INPUT = "A task from outside can't take more input. Start a new task."
NO_LIVE = "Live updates aren't available; use tasks/get or a webhook."
WEBHOOKS_AT_SEND = "Webhooks are set when the task is sent."
UNEXPECTED = "Something went wrong. Try again."
TASK_NOT_FOUND_CODE = -32001
INVALID_PARAMS_CODE = -32602
UNSUPPORTED_CODE = -32004
EXTENDED_CARD_CODE = -32007
EXTENDED_CARD_MESSAGE = "This AI employee has no extended card."


@pytest.fixture(scope="module", autouse=True)
def _fresh_dbos_database():
    async def drop() -> None:
        admin = make_url(TEST_DB_URL).set(database="postgres")
        engine = create_async_engine(admin, isolation_level="AUTOCOMMIT")
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{DBOS_DB}" WITH (FORCE)'))
        await engine.dispose()

    asyncio.run(drop())


@pytest.fixture
def settings(settings: Settings, tmp_path) -> Settings:
    return settings.model_copy(
        update={
            "zerolag_secret_key": SecretStr(Fernet.generate_key().decode()),
            "dbos_database_url": DBOS_URL.render_as_string(hide_password=False),
            "knowledge_dir": tmp_path / "k",
            "public_base_url": "https://api.zerolag.example",
        }
    )


@pytest_asyncio.fixture
async def running(app) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.ingest.embed import FakeEmbedder

    ingest.runtime(app).embedder = FakeEmbedder()
    await jobs.launch(app, **FAST)
    yield app
    await jobs.shutdown()


@pytest_asyncio.fixture
async def krunning(running, kdb) -> AsyncIterator:
    from zerolag.knowledge import jobs as ingest
    from zerolag_knowledge.retrieve.rerank import PassThroughReranker

    ingest.runtime(running).reranker = PassThroughReranker()
    yield running
    await ingest.stop_jobs(running)


@pytest_asyncio.fixture
async def two_keys_one_employee(app, outside_employee_key):
    """(employee, (key, plaintext), (another key, its plaintext))."""
    employee, key, plaintext = outside_employee_key
    other, other_plain = await _new_key(app, employee, "Make")
    return employee, (key, plaintext), (other, other_plain)


async def _outside_with_key(app, plan: dict):
    owner, _ = await _owner(app)
    employee = await _employee(app, owner, plan)
    async with app.state.sessionmaker() as db:
        await keys.enable(db, owner, employee.project_id, app.state.settings)
        await db.commit()
        employee = await keys.owned_employee(db, owner, employee.project_id)
    _key, plaintext = await _new_key(app, employee)
    return employee, plaintext


def _rpc(method: str, params: dict, id_: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params}


def _message(text_: str | None = "Sort the new leads.", data=None, message_id="m-1", **kw):
    parts: list[dict] = []
    if text_ is not None:
        parts.append({"text": text_})
    if data is not None:
        parts.append({"data": data})
    return {"messageId": message_id, "role": "ROLE_USER", "parts": parts, **kw}


async def _call(client, employee, plaintext, method, params, version=V1) -> dict:
    r = await client.post(
        f"{_base(employee)}/a2a",
        json=_rpc(method, params),
        headers=_auth(plaintext) | version,
    )
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    return r.json()


def _err(answer: dict) -> tuple[int, str]:
    return answer["error"]["code"], answer["error"]["message"]


async def _until_state(client, employee, plaintext, task_id, *states, timeout=15.0) -> dict:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        got = (await _call(client, employee, plaintext, "GetTask", {"id": task_id}))["result"]
        if got["status"]["state"] in states:
            return got
        assert loop.time() < end, got["status"]["state"]
        await asyncio.sleep(0.05)


async def _row(app, task_id: str) -> EmployeeTask:
    async with app.state.sessionmaker() as db:
        row = await db.get(EmployeeTask, task_id)
    assert row is not None
    return row


async def _count(app) -> int:
    async with app.state.sessionmaker() as db:
        return await db.scalar(select(func.count()).select_from(EmployeeTask)) or 0


# ---- the card


async def test_the_card_is_public_and_shows_only_name_role_and_one_skill(
    client, outside_employee_key
):
    employee, _key, _plaintext = outside_employee_key
    r = await client.get(f"{_base(employee)}/.well-known/agent-card.json")
    assert r.status_code == 200, r.text
    _assert_public_headers(r)
    card = r.json()
    url = f"https://api.zerolag.example/employees/{employee.slug}/a2a"
    assert card["name"] == "Inbox helper"
    assert card["description"] == "Keep the inbox short"
    assert card["version"] == str(employee.prd_version)
    assert [
        (i["url"], i["protocolBinding"], i["protocolVersion"]) for i in card["supportedInterfaces"]
    ] == [(url, "JSONRPC", "1.0"), (url, "JSONRPC", "0.3")]
    assert card["capabilities"] == {"streaming": False, "pushNotifications": False}
    assert [(s["id"], s["name"]) for s in card["skills"]] == [("task", "Hand it a task")]
    assert card["securitySchemes"]["bearer"]["httpAuthSecurityScheme"]["scheme"] == "bearer"
    body = r.text.lower()
    for hidden in ("gmail", "weekly", "new_mail", "summarise", "owner@example.com", "routine"):
        assert hidden not in body, hidden
    # only GET
    r = await client.post(f"{_base(employee)}/.well-known/agent-card.json")
    assert r.status_code == 405


async def test_the_card_is_404_when_outside_access_is_off(client, outside_employee_key):
    app = client._transport.app
    employee, _key, _plaintext = outside_employee_key
    r = await client.get("/employees/nobody-here/.well-known/agent-card.json")
    assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND})
    async with app.state.sessionmaker() as db:
        await keys.disable(db, employee.owner_id, employee.project_id, app.state.settings)
        await db.commit()
    r = await client.get(f"{_base(employee)}/.well-known/agent-card.json")
    assert (r.status_code, r.json()) == (404, {"detail": NOT_FOUND})
    _assert_public_headers(r)


# ---- the guard


async def test_rpc_needs_the_key_and_answers_only_post(client, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    url = f"{_base(employee)}/a2a"
    body = _rpc("SendMessage", {"message": _message()})
    for bearer in (None, "Bearer zle_wrong"):
        headers = V1 | ({"Authorization": bearer} if bearer else {})
        r = await client.post(url, json=body, headers=headers)
        assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY})
        _assert_public_headers(r)
    r = await client.put(url, json=body)
    assert (r.status_code, r.json()) == (401, {"detail": BAD_KEY})  # the guard first
    r = await client.get(url, headers=_auth(plaintext))
    assert r.status_code == 405 and r.headers["allow"] == "POST"
    _assert_public_headers(r)
    assert await _count(client._transport.app) == 0


# ---- tasks


async def test_message_send_starts_a_task_and_returns_it(client, outside_employee_key):
    """The job runtime isn't running: the task is returned queued (submitted), at once."""
    app = client._transport.app
    employee, key, plaintext = outside_employee_key
    params = {
        "message": _message("Sort the new leads.", DATA, message_id="order-42"),
        "configuration": {"taskPushNotificationConfig": {"url": HOOK, "token": "t-1"}},
    }
    sent = await _call(client, employee, plaintext, "SendMessage", params)
    task = sent["result"]["task"]
    assert task["id"].startswith("etk_") and task["contextId"] == task["id"]
    assert task["status"]["state"] == "TASK_STATE_SUBMITTED"
    assert "artifacts" not in task
    row = await _row(app, task["id"])
    assert row.key_id == key.id and row.idempotency_key == "order-42" and row.webhook_url == HOOK
    assert jobs.unseal(row.input_json, app.state.settings) == {
        "input": "Sort the new leads.",
        "data": DATA,
    }
    stored = jobs.unseal(row.input_json, app.state.settings)["data"]
    assert type(stored["n"]) is int and type(stored["nested"]["xs"][0]) is int
    assert type(stored["nested"]["xs"][1]) is float
    got = await _call(
        client,
        employee,
        plaintext,
        "GetTaskPushNotificationConfig",
        {"taskId": task["id"], "id": task["id"]},
    )
    assert got["result"]["url"] == HOOK and "token" not in got["result"]
    listed = await _call(
        client, employee, plaintext, "ListTaskPushNotificationConfigs", {"taskId": task["id"]}
    )
    assert [c["url"] for c in listed["result"]["configs"]] == [HOOK]
    for method, params in (
        ("CreateTaskPushNotificationConfig", {"taskId": task["id"], "url": HOOK}),
        ("DeleteTaskPushNotificationConfig", {"taskId": task["id"], "id": task["id"]}),
    ):
        r = await _call(client, employee, plaintext, method, params)
        assert r["error"]["message"] == WEBHOOKS_AT_SEND, method
    # bad input: REST's sentence as invalid params, and no task
    bad = await _call(
        client, employee, plaintext, "SendMessage", {"message": _message("  ", message_id="m-2")}
    )
    assert _err(bad) == (INVALID_PARAMS_CODE, BAD_INPUT)
    assert await _count(app) == 1


async def test_a_retried_message_id_returns_the_same_task(client, outside_employee_key):
    app = client._transport.app
    employee, _key, plaintext = outside_employee_key
    params = {"message": _message(message_id="m-retry")}
    first = (await _call(client, employee, plaintext, "SendMessage", params))["result"]["task"]
    again = (await _call(client, employee, plaintext, "SendMessage", params))["result"]["task"]
    assert again["id"] == first["id"]
    assert await _count(app) == 1
    long_id = {"message": _message(message_id="m" * 201)}
    r = await _call(client, employee, plaintext, "SendMessage", long_id)
    assert _err(r) == (INVALID_PARAMS_CODE, BAD_IDEMPOTENCY_KEY)
    assert await _count(app) == 1


async def test_waiting_for_approval_is_input_required_with_the_title(client, krunning):
    employee, plaintext = await _outside_with_key(krunning, KB_PLAN)
    Script(krunning, [PLAN], [_write()], [FINAL])
    sent = await _call(
        client, employee, plaintext, "SendMessage", {"message": _message("Save the Acme note.")}
    )
    task_id = sent["result"]["task"]["id"]
    got = await _until_state(client, employee, plaintext, task_id, "TASK_STATE_INPUT_REQUIRED")
    (part,) = got["status"]["message"]["parts"]
    assert part["text"] == 'Waiting for the owner\'s approval: Save "Acme" to Clients.'
    assert got["status"]["message"]["role"] == "ROLE_AGENT"


async def test_a_completed_task_carries_its_result_as_an_artifact(client, running):
    owner_employee = await _outside_with_key(running, None)
    employee, plaintext = owner_employee
    Script(running, [FINAL])
    sent = await _call(client, employee, plaintext, "SendMessage", {"message": _message()})
    task_id = sent["result"]["task"]["id"]
    got = await _until_state(client, employee, plaintext, task_id, "TASK_STATE_COMPLETED")
    (artifact,) = got["artifacts"]
    assert artifact["artifactId"] == f"{task_id}-result"
    assert artifact["parts"] == [{"text": "Done."}]
    again = await _call(client, employee, plaintext, "CancelTask", {"id": task_id})
    assert again["result"]["status"]["state"] == "TASK_STATE_COMPLETED"  # ended: unchanged
    another = {"message": _message("Another.", message_id="m-2")}
    other_id = (await _call(client, employee, plaintext, "SendMessage", another))["result"]["task"][
        "id"
    ]
    assert other_id != task_id
    (listed,) = (await _call(client, employee, plaintext, "ListTasks", {"contextId": task_id}))[
        "result"
    ]["tasks"]
    assert listed["id"] == task_id and "artifacts" not in listed  # not asked for
    with_artifacts = {"contextId": task_id, "includeArtifacts": True}
    (listed,) = (await _call(client, employee, plaintext, "ListTasks", with_artifacts))["result"][
        "tasks"
    ]
    (artifact,) = listed["artifacts"]
    assert artifact["artifactId"] == f"{task_id}-result"
    assert [p["text"] for p in artifact["parts"]] == ["Done."]
    everything = await _call(client, employee, plaintext, "ListTasks", {})
    assert {t["id"] for t in everything["result"]["tasks"]} == {task_id, other_id}
    assert all("artifacts" not in t for t in everything["result"]["tasks"])


async def test_cancel_and_list_this_keys_tasks(client, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    ids = []
    for i in range(3):
        params = {"message": _message(f"Task {i}.", message_id=f"m-{i}")}
        ids.append(
            (await _call(client, employee, plaintext, "SendMessage", params))["result"]["task"][
                "id"
            ]
        )
    cancelled = await _call(client, employee, plaintext, "CancelTask", {"id": ids[0]})
    assert cancelled["result"]["status"]["state"] == "TASK_STATE_CANCELED"
    page = (await _call(client, employee, plaintext, "ListTasks", {"pageSize": 2}))["result"]
    assert [t["id"] for t in page["tasks"]] == [ids[2], ids[1]]  # newest first
    rest = await _call(
        client,
        employee,
        plaintext,
        "ListTasks",
        {"pageSize": 2, "pageToken": page["nextPageToken"]},
    )
    assert [t["id"] for t in rest["result"]["tasks"]] == [ids[0]]
    assert not rest["result"].get("nextPageToken")
    canceled = await _call(
        client, employee, plaintext, "ListTasks", {"status": "TASK_STATE_CANCELED"}
    )
    assert [t["id"] for t in canceled["result"]["tasks"]] == [ids[0]]
    default = (await _call(client, employee, plaintext, "ListTasks", {}))["result"]
    assert len(default["tasks"]) == 3 and default["pageSize"] == 20
    for params in ({"pageSize": 101}, {"pageToken": "etk_nope"}):
        r = await _call(client, employee, plaintext, "ListTasks", params)
        assert r["error"]["code"] == INVALID_PARAMS_CODE, params


async def test_another_keys_task_is_task_not_found(client, two_keys_one_employee):
    employee, (_key, plaintext), (_other, other_plain) = two_keys_one_employee
    mine = await _call(
        client,
        employee,
        plaintext,
        "SendMessage",
        {"message": _message("Mine.", message_id="same")},
    )
    theirs = await _call(
        client,
        employee,
        other_plain,
        "SendMessage",
        {"message": _message("Theirs.", message_id="same")},
    )
    mine_id, theirs_id = mine["result"]["task"]["id"], theirs["result"]["task"]["id"]
    assert mine_id != theirs_id  # an idempotency key is per caller key
    for method in ("GetTask", "CancelTask"):
        r = await _call(client, employee, other_plain, method, {"id": mine_id})
        assert _err(r) == (TASK_NOT_FOUND_CODE, NO_TASK), method
    r = await _call(
        client,
        employee,
        other_plain,
        "GetTaskPushNotificationConfig",
        {"taskId": mine_id, "id": mine_id},
    )
    assert _err(r) == (TASK_NOT_FOUND_CODE, NO_TASK)
    own = await _call(client, employee, other_plain, "GetTask", {"id": theirs_id})
    assert own["result"]["id"] == theirs_id
    listed = await _call(client, employee, plaintext, "ListTasks", {})
    assert [t["id"] for t in listed["result"]["tasks"]] == [mine_id]
    by_context = await _call(client, employee, other_plain, "ListTasks", {"contextId": mine_id})
    assert by_context["result"].get("tasks", []) == []  # another key's task: not listed
    listed = await _call(client, employee, other_plain, "ListTasks", {})
    assert [t["id"] for t in listed["result"]["tasks"]] == [theirs_id]
    # the first key's task is untouched by the other key's cancel
    got = await _call(client, employee, plaintext, "GetTask", {"id": mine_id})
    assert got["result"]["status"]["state"] == "TASK_STATE_SUBMITTED"


async def test_more_input_to_a_task_is_refused(client, outside_employee_key):
    app = client._transport.app
    employee, _key, plaintext = outside_employee_key
    sent = await _call(client, employee, plaintext, "SendMessage", {"message": _message()})
    task_id = sent["result"]["task"]["id"]
    more = {"message": _message("And this too.", message_id="m-2", taskId=task_id)}
    r = await _call(client, employee, plaintext, "SendMessage", more)
    assert _err(r) == (INVALID_PARAMS_CODE, MORE_INPUT)
    assert await _count(app) == 1


async def test_streaming_is_unsupported_with_a_sentence(client, outside_employee_key):
    app = client._transport.app
    employee, _key, plaintext = outside_employee_key
    r = await _call(client, employee, plaintext, "SendStreamingMessage", {"message": _message()})
    assert _err(r) == (UNSUPPORTED_CODE, NO_LIVE)
    r = await _call(client, employee, plaintext, "SubscribeToTask", {"id": "etk_x"})
    assert _err(r) == (UNSUPPORTED_CODE, NO_LIVE)
    r = await _call(client, employee, plaintext, "GetExtendedAgentCard", {})
    assert _err(r) == (EXTENDED_CARD_CODE, EXTENDED_CARD_MESSAGE)
    assert await _count(app) == 0


async def test_an_unexpected_failure_is_a_plain_internal_error(
    client, outside_employee_key, monkeypatch, caplog
):
    from zerolag.outside import intake

    async def broken(*_args, **_kw):
        raise RuntimeError("secret detail zle_abc")

    monkeypatch.setattr(intake, "own_task", broken)
    employee, _key, plaintext = outside_employee_key
    r = await _call(client, employee, plaintext, "GetTask", {"id": "etk_x"})
    assert r["error"]["message"] == UNEXPECTED
    assert "secret detail" not in json.dumps(r)
    assert "RuntimeError" in caplog.text and "secret detail" not in caplog.text


async def test_v03_clients_get_the_same_answers(client, outside_employee_key):
    employee, _key, plaintext = outside_employee_key
    message = {"role": "user", "messageId": "m-03", "parts": [{"kind": "text", "text": "Hi."}]}
    sent = await _call(client, employee, plaintext, "message/send", {"message": message}, {})
    task = sent["result"]
    assert task["kind"] == "task" and task["status"]["state"] == "submitted"
    again = await _call(client, employee, plaintext, "message/send", {"message": message}, {})
    assert again["result"]["id"] == task["id"]
    got = await _call(client, employee, plaintext, "tasks/get", {"id": task["id"]}, {})
    assert got["result"]["id"] == task["id"]
    cancelled = await _call(client, employee, plaintext, "tasks/cancel", {"id": task["id"]}, {})
    assert cancelled["result"]["status"]["state"] == "canceled"
    missing = await _call(client, employee, plaintext, "tasks/get", {"id": "etk_nope"}, {})
    assert missing["error"]["message"] == NO_TASK
    blank = {"role": "user", "messageId": "m-04", "parts": [{"kind": "text", "text": " "}]}
    bad = await _call(client, employee, plaintext, "message/send", {"message": blank}, {})
    assert bad["error"]["message"] == BAD_INPUT
    stream = await client.post(
        f"{_base(employee)}/a2a",
        json=_rpc("message/stream", {"message": message}),
        headers=_auth(plaintext),
    )
    assert NO_LIVE in stream.text


async def test_listing_failed_tasks_takes_failed_stopped_and_expired(client, outside_employee_key):
    app = client._transport.app
    employee, _key, plaintext = outside_employee_key
    ids = {}
    for status in ("failed", "stopped", "expired", "cancelled", "succeeded", "queued"):
        sent = await _call(
            client, employee, plaintext, "SendMessage", {"message": _message(message_id=status)}
        )
        ids[status] = sent["result"]["task"]["id"]
        async with app.state.sessionmaker() as db:
            await db.execute(
                update(EmployeeTask).where(EmployeeTask.id == ids[status]).values(status=status)
            )
            await db.commit()
    r = await _call(client, employee, plaintext, "ListTasks", {"status": "TASK_STATE_FAILED"})
    got = {t["id"] for t in r["result"]["tasks"]}
    assert got == {ids["failed"], ids["stopped"], ids["expired"]}


def test_the_call_context_never_holds_the_key():
    from starlette.requests import Request

    from zerolag.outside.a2a import _ContextBuilder
    from zerolag.outside.guard import STATE_KEY

    who = object()
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/employees/x/a2a",
        "headers": [
            (b"authorization", b"Bearer zle_secret"),
            (b"a2a-version", b"1.0"),
        ],
        "state": {STATE_KEY: who},
    }
    context = _ContextBuilder().build(Request(scope))
    assert context.state[STATE_KEY] is who
    assert {name.lower() for name in context.state["headers"]} == {"a2a-version"}
    assert "zle_secret" not in repr(context.state)


# ---- the mapping


def _view(status: str, **kw) -> dict:
    return {
        "id": "etk_1",
        "status": status,
        "result": None,
        "approvals": [],
        "waiting_for": "approval" if status == "waiting" else None,
        "error": None,
    } | kw


def test_a2a_task_maps_every_status():
    from a2a.types.a2a_pb2 import TaskState as S

    expected = {
        "queued": S.TASK_STATE_SUBMITTED,
        "running": S.TASK_STATE_WORKING,
        "waiting": S.TASK_STATE_INPUT_REQUIRED,
        "succeeded": S.TASK_STATE_COMPLETED,
        "failed": S.TASK_STATE_FAILED,
        "stopped": S.TASK_STATE_FAILED,
        "expired": S.TASK_STATE_FAILED,
        "cancelled": S.TASK_STATE_CANCELED,
    }
    for ours, theirs in expected.items():
        task = a2a_task(_view(ours))
        assert task.status.state == theirs, ours
        assert task.id == task.context_id == "etk_1"
    failed = a2a_task(_view("expired", error="This task waited 24 hours without starting."))
    assert failed.status.message.parts[0].text == "This task waited 24 hours without starting."
    approvals = [
        {"title": "Send the email", "decision": "approved"},
        {"title": "Save the note", "decision": "pending"},
    ]
    waiting = a2a_task(_view("waiting", approvals=approvals))
    assert waiting.status.message.parts[0].text == (
        "Waiting for the owner's approval: Save the note."
    )
    bare = a2a_task(_view("waiting"))
    assert bare.status.message.parts[0].text == "Waiting for the owner's approval."
    done = a2a_task(_view("succeeded", result={"text": "All sorted.", "data": None}))
    assert [p.text for p in done.artifacts[0].parts] == ["All sorted."]
    assert not a2a_task(_view("running")).artifacts


async def test_listing_without_a_status_does_not_filter_and_unproduced_states_are_empty(
    client, outside_employee_key
):
    employee, _key, plaintext = outside_employee_key
    sent = await _call(client, employee, plaintext, "SendMessage", {"message": _message()})
    tid = sent["result"]["task"]["id"]
    for params in ({}, {"status": "TASK_STATE_UNSPECIFIED"}):
        r = await _call(client, employee, plaintext, "ListTasks", params)
        assert [t["id"] for t in r["result"]["tasks"]] == [tid]
    for state in ("TASK_STATE_REJECTED", "TASK_STATE_AUTH_REQUIRED"):
        r = await _call(client, employee, plaintext, "ListTasks", {"status": state})
        assert r["result"].get("tasks", []) == []
