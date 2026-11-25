"""A2A push notification configs (ADR 0016 §6, amended in #214).

Real Postgres, a real Temporal test server and worker, the gateway; raw JSON-RPC. The
end-to-end test sends to a receiver on 127.0.0.1, allowed by its policy alone.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent_gateway.a2a_push import MAX_CONFIGS, PushConfigs
from agent_worker.encryption import InMemoryKeyService
from agent_worker.webhooks import DestinationPolicy

from .test_a2a_tasks import TRIAGE, V1, message, rpc, send, token
from .test_runs import published, stack, temporal

__all__ = ["temporal"]

KEYS = InMemoryKeyService()
PUBLIC = "https://example.com/hooks/a2a"


async def public_only(host, port):  # resolves every name to a public address
    return ["93.184.215.14"]


def served(gateway, policy=None):
    from .conftest import serve_a2a

    pushes = PushConfigs(gateway["db"], KEYS, policy or DestinationPolicy(resolver=public_only))
    return serve_a2a(gateway, pushes=pushes)


async def completed(gw, agent="support-triage", credential=None):
    answer = await send(gw, agent, message(TRIAGE), credential)
    task = answer["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    return task["id"]


def create(task_id, **config):
    return {"taskId": task_id, "id": "cfg-1", "url": PUBLIC, **config}


async def call(gw, method, params, credential=None, agent="support-triage"):
    return (await rpc(gw, agent, method, params, credential)).json()


async def test_cards_say_push_notifications_are_offered(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway)
        headers = {"Authorization": f"Bearer {token(gw)}", **V1}
        card = await gw["client"].get(
            "/a2a/agents/support-triage/.well-known/agent-card.json", headers=headers
        )
    assert card.json()["capabilities"]["pushNotifications"] is True


async def test_a_config_is_kept_shown_without_its_secrets_listed_and_deleted(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway)
        task = await completed(gw)  # A2A lets a client register on a task that ended
        made = await call(gw, "CreateTaskPushNotificationConfig", create(
            task, token="client-token", authentication={"scheme": "Bearer",
                                                        "credentials": "client-cred"}))  # fmt: skip
        got = await call(gw, "GetTaskPushNotificationConfig", {"taskId": task, "id": "cfg-1"})
        listed = await call(gw, "ListTaskPushNotificationConfigs", {"taskId": task})
        async with gateway["db"].tenant(gateway["acme"]) as conn:
            sealed = bytes(await conn.fetchval("SELECT sealed FROM a2a_push_configs"))
        gone = await call(gw, "DeleteTaskPushNotificationConfig", {"taskId": task, "id": "cfg-1"})
        again = await call(gw, "DeleteTaskPushNotificationConfig", {"taskId": task, "id": "cfg-1"})
        after = await call(gw, "GetTaskPushNotificationConfig", {"taskId": task, "id": "cfg-1"})
    shown = {"taskId": task, "id": "cfg-1", "url": PUBLIC, "authentication": {"scheme": "Bearer"}}
    assert made["result"] == shown and got["result"] == shown
    assert listed["result"]["configs"] == [shown]
    assert "client-token" not in json.dumps(made) + json.dumps(got) + json.dumps(listed)
    assert b"client-token" not in sealed and b"client-cred" not in sealed  # encrypted
    assert "error" not in gone and "error" not in again  # deleting twice is no error
    assert after["error"]["code"] == -32001  # TaskNotFoundError, as the SDK's handler says


async def test_a_config_is_its_callers_own(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway)
        task = await completed(gw)
        await call(gw, "CreateTaskPushNotificationConfig", create(task))
        bob = token(gw, sub="bob")
        theirs = await call(gw, "CreateTaskPushNotificationConfig", create(task), bob)
        peek = await call(gw, "GetTaskPushNotificationConfig", {"taskId": task, "id": "cfg-1"},
                          bob)  # fmt: skip
        listing = await call(gw, "ListTaskPushNotificationConfigs", {"taskId": task}, bob)
        await call(gw, "DeleteTaskPushNotificationConfig", {"taskId": task, "id": "cfg-1"}, bob)
        still = await call(gw, "GetTaskPushNotificationConfig", {"taskId": task, "id": "cfg-1"})
        operator = await call(gw, "CreateTaskPushNotificationConfig", create(task),
                              token(gw, "operator", sub="op"))  # fmt: skip
        nothing = await call(gw, "GetTaskPushNotificationConfig", {"taskId": task, "id": "no"})
    for answer in (theirs, peek, listing, operator, nothing):
        assert answer["error"]["code"] == -32001  # someone else's task isn't found
    assert still["result"]["id"] == "cfg-1"  # bob's delete changed nothing


@pytest.mark.parametrize(
    ("config", "says"),
    [
        ({"url": "https://127.0.0.1/hook"}, "may not reach"),
        ({"url": "http://example.com/hook"}, "https"),
        ({"url": "https://user:pw@example.com/hook"}, "credentials"),
        ({"authentication": {"credentials": "x"}}, "need a scheme"),
        ({"id": "x" * 201}, "at most 200"),
    ],
)
async def test_a_config_that_cant_be_kept_is_refused(gateway, temporal, config, says):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway, DestinationPolicy())  # the real resolver: 127.0.0.1 is refused
        task = await completed(gw)
        answer = await call(gw, "CreateTaskPushNotificationConfig", create(task, **config))
    assert answer["error"]["code"] == -32602 and says in answer["error"]["message"]


async def test_a_task_takes_a_few_configs_and_the_same_id_replaces_one(gateway, temporal):
    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = served(gateway)
        task = await completed(gw)
        for n in range(MAX_CONFIGS):
            await call(gw, "CreateTaskPushNotificationConfig", create(task, id=f"c{n}"))
        again = await call(gw, "CreateTaskPushNotificationConfig",
                           create(task, id="c0", url=PUBLIC + "/v2"))  # fmt: skip
        more = await call(gw, "CreateTaskPushNotificationConfig", create(task, id="one-more"))
        listed = await call(gw, "ListTaskPushNotificationConfigs", {"taskId": task})
    assert again["result"]["url"] == PUBLIC + "/v2"
    assert more["error"]["code"] == -32602 and f"at most {MAX_CONFIGS}" in more["error"]["message"]
    assert len(listed["result"]["configs"]) == MAX_CONFIGS


async def test_without_push_configs_the_operations_say_not_supported(gateway, temporal):
    from .conftest import serve_a2a

    await published(gateway, "support-triage")
    async with stack(gateway, temporal):
        gw = serve_a2a(gateway)
        task = await completed(gw)
        answer = await call(gw, "CreateTaskPushNotificationConfig", create(task))
    assert answer["error"]["code"] == -32003  # PushNotificationNotSupportedError


@pytest.fixture
def receiver():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append({"headers": dict(self.headers), "body": body})
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"url": f"http://127.0.0.1:{server.server_address[1]}/a2a", "received": received}
    server.shutdown()


async def test_a_config_sent_with_the_message_gets_the_tasks_end(gateway, temporal, receiver):
    """End to end: kept before the run can start, so even a run that ends at once is
    pushed; with the client's token and credentials, and no output."""
    from agent_worker.a2a_push import PushDeliveries, delivery_id
    from agent_worker.ids import scoped_id

    local = DestinationPolicy(allow_http=True, allowed_networks=["127.0.0.0/8"])
    await published(gateway, "support-triage")
    pushes = PushDeliveries(gateway["db"], KEYS, local, backoff_seconds=0.01)
    async with stack(gateway, temporal, pushes=pushes):
        gw = served(gateway, local)
        config = {"id": "inline", "url": receiver["url"], "token": "tok-9",
                  "authentication": {"scheme": "Bearer", "credentials": "cred-9"}}  # fmt: skip
        answer = await send(gw, "support-triage", message(TRIAGE, context_id="ctx-push"),
                            taskPushNotificationConfig=config)  # fmt: skip
        task = answer["result"]["task"]["id"]
        await temporal.client.get_workflow_handle(task).result()
        did = delivery_id(task, "inline", f"{task}:run.finished")
        handle = temporal.client.get_workflow_handle(scoped_id("whd", gateway["acme"], did))
        result = await handle.result()
    assert result["delivered"]
    [request] = receiver["received"]
    assert request["headers"]["X-A2A-Notification-Token"] == "tok-9"
    assert request["headers"]["Authorization"] == "Bearer cred-9"
    update = json.loads(request["body"])["statusUpdate"]
    assert (update["taskId"], update["contextId"]) == (task, "ctx-push")
    assert update["status"]["state"] == "TASK_STATE_COMPLETED"
    assert "ticket_filed" not in request["body"].decode()  # the output is GetTask's
