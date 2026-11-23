"""Registering webhooks (ADR 0012 §7, #142, acceptance #27)."""

import json
import os

import pytest

DATABASE_URL = os.environ.get("AGENT_BUILDER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="set AGENT_BUILDER_DATABASE_URL")


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def as_role(gateway, *roles, **claims):
    return bearer(gateway["issuer"].token(realm_access={"roles": list(roles)}, **claims))


@pytest.fixture
def hooks(gateway):
    """The gateway's webhooks, with a resolver we control and an in-memory secret store."""
    from agent_connections.secrets import InMemorySecretStore
    from agent_gateway.hooks import Webhooks
    from agent_worker.webhooks import DestinationPolicy

    answers = {"hooks.example.com": ["93.184.216.34"], "inside.example.com": ["10.0.0.4"],
               "metadata.example.com": ["169.254.169.254"]}  # fmt: skip

    async def resolver(host, port):
        return answers.get(host, [])

    store = InMemorySecretStore()
    gateway["app"].state.webhooks = Webhooks(
        gateway["db"], store, DestinationPolicy(resolver=resolver)
    )
    return store


async def register(gateway, url="https://hooks.example.com/in", events=("run.finished",), **kw):
    headers = kw.pop("headers", None) or as_role(gateway, "admin")
    return await gateway["client"].post(
        "/v1/webhooks", headers=headers, json={"url": url, "events": list(events), **kw}
    )


async def test_a_webhook_gets_a_secret_shown_once_and_kept_only_in_the_secret_store(gateway, hooks):
    made = await register(gateway, events=["run.finished", "run.waiting_for_approval"])
    assert made.status_code == 201, made.text
    body = made.json()
    stored = await hooks.read(f"{gateway['acme']}/{body['id']}")
    assert stored == {"secret": body["secret"]} and len(body["secret"]) >= 40
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        row = await conn.fetchrow("SELECT * FROM webhooks")
    assert body["secret"] not in json.dumps(dict(row), default=str)  # not in the database
    listed = (await gateway["client"].get("/v1/webhooks", headers=as_role(gateway, "admin"))).json()
    assert [w["events"] for w in listed["webhooks"]] == [
        ["run.finished", "run.waiting_for_approval"]
    ]
    assert "secret" not in json.dumps(listed)


@pytest.mark.parametrize(
    "url, message",
    [
        ("https://inside.example.com/in", "may not reach"),  # private, after resolution
        ("https://metadata.example.com/in", "may not reach"),
        ("https://127.0.0.1/in", "may not reach"),  # a literal: resolved, then refused
        ("http://hooks.example.com/in", "https"),
        ("https://user:pw@hooks.example.com/in", "credentials"),
        ("https://nowhere.example.com/in", "doesn't resolve"),
    ],
)
async def test_a_destination_that_may_not_receive_webhooks_is_refused(gateway, hooks, url, message):
    if url.startswith("https://127.0.0.1"):
        from agent_worker.webhooks import DestinationPolicy

        gateway["app"].state.webhooks.policy = DestinationPolicy()  # the real resolver
    refused = await register(gateway, url=url)
    assert refused.status_code == 422 and message in refused.json()["error"]["message"]
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        assert await conn.fetchval("SELECT count(*) FROM webhooks") == 0


async def test_only_owners_and_admins_manage_webhooks_and_only_known_events(gateway, hooks):
    assert (await register(gateway, headers=as_role(gateway, "member"))).status_code == 403
    assert (await register(gateway, headers=as_role(gateway, "operator"))).status_code == 403
    assert (await register(gateway, events=["run.started"])).status_code == 422
    assert (await register(gateway, headers=as_role(gateway, "owner"))).status_code == 201


async def test_the_delivery_log_redacts_output_and_a_deleted_webhook_is_gone(gateway, hooks):
    made = (await register(gateway, include_output=True)).json()
    async with gateway["db"].tenant(gateway["acme"]) as conn:
        await conn.execute(
            """INSERT INTO webhook_deliveries (tenant_id, id, webhook_id, event_id, event_type,
                   execution_id, payload, status, attempts, last_status)
               VALUES (app_tenant(), 'whd_1', $1::uuid, 'exec_1:run.finished', 'run.finished',
                       'exec_1', $2::jsonb, 'delivered', 1, 200)""",
            made["id"],
            json.dumps(
                {
                    "id": "exec_1:run.finished",
                    "data": {
                        "status": "succeeded",
                        "output": {"card": "card-canary-7d3f"},
                        "error": None,
                    },
                }
            ),
        )
    admin = as_role(gateway, "admin")
    log = (
        await gateway["client"].get(f"/v1/webhooks/{made['id']}/deliveries", headers=admin)
    ).json()
    [entry] = log["deliveries"]
    assert (entry["status"], entry["attempts"], entry["last_status"]) == ("delivered", 1, 200)
    assert entry["payload"]["data"] == {
        "status": "succeeded",
        "output": "[redacted]",
        "error": None,
    }
    assert "card-canary-7d3f" not in json.dumps(log)

    globex = as_role(gateway, "admin", organization=["globex"], sub="gina")
    assert (
        await gateway["client"].delete(f"/v1/webhooks/{made['id']}", headers=globex)
    ).status_code == 404
    gone = await gateway["client"].delete(f"/v1/webhooks/{made['id']}", headers=admin)
    assert gone.status_code == 200
    assert await hooks.read(f"{gateway['acme']}/{made['id']}") is None  # the secret too
    again = await gateway["client"].get(f"/v1/webhooks/{made['id']}/deliveries", headers=admin)
    assert again.status_code == 404


async def test_a_webhook_can_take_agents_emits(gateway, hooks):
    """#200: an agent's emit step is an agent.emit event."""
    made = await register(gateway, events=["agent.emit", "run.finished"])
    assert made.status_code == 201, made.text
    listed = (await gateway["client"].get("/v1/webhooks", headers=as_role(gateway, "admin"))).json()
    assert [w["events"] for w in listed["webhooks"]] == [["agent.emit", "run.finished"]]
