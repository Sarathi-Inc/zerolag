"""Connections from the API (ADR 0009 §5 as amended, #216): connect, finish a sign-in,
list, reauthorise and revoke; who may see and manage which; and secrets never shown."""

import sys
from pathlib import Path

import pytest
import pytest_asyncio

from .conftest import ROOT
from .test_registry import as_role, example, publish

sys.path.insert(0, str(ROOT / "packages" / "connections" / "tests"))
from oauth_provider import CLIENT_ID, CLIENT_SECRET, Provider

REDIRECT = "http://localhost:3000/connections/callback"
API_KEY = "re_test_0123456789abcdefghijklmnop"


class WriteOnly:
    """The gateway's view of OpenBao under connections-gateway: create, nothing else."""

    def __init__(self, store):
        self.store, self.written = store, []

    async def write(self, path, data):
        assert await self.store.read(path) is None, "create-only: never an overwrite"
        self.written.append(path)
        await self.store.write(path, data)

    async def read(self, path):
        raise PermissionError("the gateway can't read connection secrets")

    delete = list = read


def mail_entry(url):
    from agent_spec.catalog import CatalogEntry

    return CatalogEntry.model_validate(
        {
            "connector_id": "mail",
            "version": "1.0.0",
            "kind": "fake",
            "title": "Mail",
            "auth": "oauth2",
            "scopes": ["mail.read", "mail.send"],
            "oauth2": {
                "authorization_url": f"{url}/authorize",
                "token_url": f"{url}/token",
                "revocation_url": f"{url}/revoke",
            },
            "actions": {"messages.send": {"description": "Send.", "writes": True}},
        }
    )


@pytest_asyncio.fixture
async def gw(gateway):
    """The gateway, with connections whose steps run as a worker would run them."""
    from agent_connections import (
        ConnectionService,
        InMemorySecretStore,
        OAuthApp,
        SecretOAuthApps,
        run_op,
    )
    from agent_gateway.connections import Connections
    from agent_spec.catalog import Catalog

    provider = Provider()
    registry = gateway["app"].state.registry
    catalog = Catalog([*registry.catalog, mail_entry(provider.url)])
    store = InMemorySecretStore()
    await SecretOAuthApps(store).put("mail", OAuthApp(CLIENT_ID, CLIENT_SECRET))
    worker_side = ConnectionService(gateway["db"], store, catalog)
    asked = []

    async def ops(op, args):
        asked.append((op, args))
        return await run_op(worker_side, op, args)

    keys = WriteOnly(store)
    gateway["app"].state.connections = Connections(
        gateway["db"], catalog, ops, redirect_uri=REDIRECT, key_secrets=keys
    )
    yield {**gateway, "provider": provider, "store": store, "asked": asked, "keys": keys}
    provider.close()


def who(gw, name, *roles):
    return as_role(gw, *(roles or ("member",)), sub=name, preferred_username=name)


async def connect(gw, name="alice", *roles, **body):
    body = {"connector": "mail", "display_name": f"{name}'s mail", **body}
    return await gw["client"].post("/v1/connections", headers=who(gw, name, *roles), json=body)


async def signed_in(gw, name="alice", *roles, **body):
    started = await connect(gw, name, *roles, **body)
    assert started.status_code == 201, started.text
    code, state = gw["provider"].authorize(started.json()["authorize_url"])
    done = await gw["client"].post(
        "/v1/connections/callback",
        headers=who(gw, name, *roles),
        json={"state": state, "code": code},
    )
    assert done.status_code == 200, done.text
    return done.json()["connection"]


def no_secrets(text):
    for leaked in ("access_token", "refresh_token", "verifier", API_KEY, "access-", "refresh-"):
        assert leaked not in text, leaked


async def test_what_can_be_connected(gw):
    found = await gw["client"].get("/v1/connectors", headers=who(gw, "alice"))
    assert found.status_code == 200
    by_id = {c["id"]: c for c in found.json()["connectors"]}
    assert by_id["gmail"]["auth"] == "oauth2" and by_id["resend"]["auth"] == "api_key"
    assert "platform" not in by_id
    assert "https://www.googleapis.com/auth/gmail.send" in by_id["gmail"]["scopes"]


async def test_a_person_signs_in_and_the_connection_becomes_active(gw):
    started = await connect(gw)
    assert started.status_code == 201, started.text
    body = started.json()
    assert body["connection"]["status"] == "pending"
    assert body["authorize_url"].startswith(gw["provider"].url + "/authorize?")
    assert (
        f"redirect_uri={REDIRECT.replace(':', '%3A').replace('/', '%2F')}"
        in (body["authorize_url"])
    )  # the deployment's callback: a request can't choose it
    # The step ran on the "worker", for the caller from their token only.
    op, args = gw["asked"][-1]
    assert op == "begin_oauth" and args["principal_id"] == "alice" and args["admin"] is False
    assert args["tenant_id"] == gw["acme"] and args["redirect_uri"] == REDIRECT

    code, state = gw["provider"].authorize(body["authorize_url"])
    done = await gw["client"].post(
        "/v1/connections/callback", headers=who(gw, "alice"), json={"state": state, "code": code}
    )
    assert done.status_code == 200, done.text
    connection = done.json()["connection"]
    assert connection["status"] == "active" and connection["scopes"] == ["mail.read", "mail.send"]
    assert connection["can_manage"] and connection["can_use"] and not connection["shared"]
    listed = await gw["client"].get("/v1/connections", headers=who(gw, "alice"))
    assert [c["id"] for c in listed.json()["connections"]] == [connection["id"]]
    one = await gw["client"].get(f"/v1/connections/{connection['id']}", headers=who(gw, "alice"))
    assert one.json()["status"] == "active" and "tenant_id" not in one.json()
    for answer in (started, done, listed, one):
        no_secrets(answer.text)
    # The tokens are in the secret store, where only workers reach them.
    secret = await gw["store"].read(f"{gw['acme']}/{connection['id']}")
    assert secret["access_token"].startswith("access-")


async def test_a_sign_in_is_finished_only_by_who_started_it_and_only_once(gw):
    started = (await connect(gw)).json()
    code, state = gw["provider"].authorize(started["authorize_url"])
    # A sign-in link sent to someone else can't connect their account to the sender's.
    stolen = await gw["client"].post(
        "/v1/connections/callback", headers=who(gw, "bob"), json={"state": state, "code": code}
    )
    assert stolen.status_code == 400 and stolen.json()["error"]["code"] == "invalid_input"
    globex = await gw["client"].post(
        "/v1/connections/callback",
        headers=as_role(gw, "member", sub="alice", organization=["globex"]),
        json={"state": state, "code": code},
    )
    assert globex.status_code == 400  # another tenant's alice
    ok = await gw["client"].post(
        "/v1/connections/callback", headers=who(gw, "alice"), json={"state": state, "code": code}
    )
    assert ok.status_code == 200
    again = await gw["client"].post(
        "/v1/connections/callback", headers=who(gw, "alice"), json={"state": state, "code": code}
    )
    assert again.status_code == 400


async def test_nobody_sees_another_persons_own_connection(gw):
    alice = await signed_in(gw, "alice")
    for name, roles in (("bob", ("member",)), ("carol", ("admin", "member"))):
        listed = await gw["client"].get("/v1/connections", headers=who(gw, name, *roles))
        assert listed.json()["connections"] == []
        one = await gw["client"].get(
            f"/v1/connections/{alice['id']}", headers=who(gw, name, *roles)
        )
        assert one.status_code == 404
        gone = await gw["client"].delete(
            f"/v1/connections/{alice['id']}", headers=who(gw, name, *roles)
        )
        assert gone.status_code == 404  # not even that it exists
    other_tenant = await gw["client"].get(
        f"/v1/connections/{alice['id']}",
        headers=as_role(gw, "admin", sub="alice", organization=["globex"]),
    )
    assert other_tenant.status_code == 404
    assert (
        await gw["client"].get("/v1/connections/not-a-uuid", headers=who(gw, "alice"))
    ).status_code == 404


async def test_admins_make_and_manage_shared_connections(gw):
    refused = await connect(gw, "bob", shared=True)
    assert refused.status_code == 403  # members connect only their own
    shared = await signed_in(gw, "carol", "admin", "member", shared=True)
    assert shared["shared"] and shared["can_manage"]
    for_some = await signed_in(gw, "carol", "admin", "member", shared=True, shared_with=["dave"])

    bob = await gw["client"].get("/v1/connections", headers=who(gw, "bob"))
    [seen] = bob.json()["connections"]  # the one for everyone, not dave's
    assert seen["id"] == shared["id"] and seen["can_use"] and not seen["can_manage"]
    assert (
        await gw["client"].delete(f"/v1/connections/{shared['id']}", headers=who(gw, "bob"))
    ).status_code == 403
    erin = await gw["client"].get("/v1/connections", headers=who(gw, "erin", "admin", "member"))
    by_id = {c["id"]: c for c in erin.json()["connections"]}
    assert set(by_id) == {shared["id"], for_some["id"]}  # admins see every shared one
    assert by_id[for_some["id"]]["can_manage"] and not by_id[for_some["id"]]["can_use"]
    gone = await gw["client"].delete(
        f"/v1/connections/{for_some['id']}", headers=who(gw, "erin", "admin", "member")
    )
    assert gone.status_code == 200 and gone.json()["connection"]["status"] == "revoked"


async def test_revoking_ends_it_at_the_provider_and_deletes_the_secret(gw):
    alice = await signed_in(gw, "alice")
    gone = await gw["client"].delete(f"/v1/connections/{alice['id']}", headers=who(gw, "alice"))
    assert gone.status_code == 200, gone.text
    assert gone.json()["connection"]["status"] == "revoked"
    assert gw["provider"].revoked  # at the provider
    assert await gw["store"].read(f"{gw['acme']}/{alice['id']}") is None
    listed = await gw["client"].get("/v1/connections", headers=who(gw, "alice"))
    assert listed.json()["connections"] == []
    again = await gw["client"].delete(f"/v1/connections/{alice['id']}", headers=who(gw, "alice"))
    assert again.status_code == 200  # already revoked: the same answer


async def test_signing_in_again_after_the_provider_refuses_the_token(gw):
    alice = await signed_in(gw, "alice")
    async with gw["db"].tenant(gw["acme"]) as conn:
        await conn.execute(
            "UPDATE connections SET status = 'needs_reauth' WHERE id = $1::uuid", alice["id"]
        )
    again = await gw["client"].post(
        f"/v1/connections/{alice['id']}/reauthorize", headers=who(gw, "alice")
    )
    assert again.status_code == 200, again.text
    code, state = gw["provider"].authorize(again.json()["authorize_url"])
    done = await gw["client"].post(
        "/v1/connections/callback", headers=who(gw, "alice"), json={"state": state, "code": code}
    )
    assert done.json()["connection"]["status"] == "active"


async def test_an_api_key_is_written_once_and_never_shown(gw):
    made = await gw["client"].post(
        "/v1/connections",
        headers=who(gw, "alice"),
        json={
            "connector": "resend",
            "display_name": "Mail sender",
            "credential": {"api_key": API_KEY},
        },
    )
    assert made.status_code == 201, made.text
    connection = made.json()["connection"]
    assert connection["status"] == "active" and "authorize_url" not in made.json()
    no_secrets(made.text)
    [path] = gw["keys"].written
    assert path == f"{gw['acme']}/{connection['id']}"
    assert (await gw["store"].read(path))["api_key"] == API_KEY
    async with gw["db"].tenant(gw["acme"]) as conn:
        audited = await conn.fetch("SELECT * FROM audit_events WHERE path = '/v1/connections'")
    assert audited and all(API_KEY not in str(dict(r)) for r in audited)

    no_key = await gw["client"].post(
        "/v1/connections",
        headers=who(gw, "alice"),
        json={"connector": "resend", "display_name": "Mail sender"},
    )
    assert no_key.status_code == 422
    key_for_oauth = await connect(gw, credential={"api_key": API_KEY})
    assert key_for_oauth.status_code == 422


@pytest.mark.parametrize("connector", ["platform", "no-such-connector"])
async def test_only_catalog_connectors_can_be_connected(gw, connector):
    made = await connect(gw, connector=connector)
    assert made.status_code == 422


async def test_connections_are_made_by_people_not_api_keys(gw):
    key = await gw["client"].post(
        "/v1/api-keys",
        headers=as_role(gw, "admin", "member"),
        json={"name": "automation", "roles": ["admin"]},
    )
    headers = {"Authorization": f"Bearer {key.json()['key']}"}
    made = await gw["client"].post(
        "/v1/connections", headers=headers, json={"connector": "mail", "display_name": "x"}
    )
    assert made.status_code == 403
    assert (await gw["client"].get("/v1/connections", headers=headers)).status_code == 200


async def test_an_admin_cant_bind_another_persons_own_connection(gw):
    from .test_registry import connection

    assert (await publish(gw, example("support-triage.yaml"))).status_code == 201
    async with gw["db"].tenant(gw["acme"]) as conn:
        bobs = str(
            await conn.fetchval(
                """INSERT INTO connections (tenant_id, connector_id, auth_type, display_name,
                       owner_principal_id, created_by, status)
                   VALUES (app_tenant(), 'helpdesk', 'api_key', 'Bob''s', 'bob', 'bob', 'active')
                   RETURNING id"""
            )
        )
    bind = await gw["client"].put(
        "/v1/agents/support-triage/bindings",
        headers=who(gw, "carol", "admin"),
        json={"bindings": {"helpdesk": bobs}},
    )
    assert bind.status_code == 422 and "no connection" in bind.json()["error"]["message"]
    shared = await connection(gw, "helpdesk")
    ok = await gw["client"].put(
        "/v1/agents/support-triage/bindings",
        headers=who(gw, "carol", "admin"),
        json={"bindings": {"helpdesk": shared}},
    )
    assert ok.status_code == 200


async def test_without_connections_set_up_the_routes_say_so(gateway):
    answered = await gateway["client"].get("/v1/connections", headers=as_role(gateway, "member"))
    assert answered.status_code == 503


def test_the_gateway_never_holds_a_readable_secret_store():
    """Its only stores: none (records), and the create-only one for typed-in keys."""
    source = (Path(__file__).parents[1] / "src" / "agent_gateway" / "connections.py").read_text()
    assert "_NoSecrets()" in source and "OpenBaoKV" not in source
